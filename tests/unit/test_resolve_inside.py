"""resolve_inside: every repo tool path stays inside the repo root."""

import pytest

from app.core.tools import ToolRefused, repo_tools, resolve_inside


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src" / "pkg").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    (root / "README.md").write_text("hello\n")
    (root / "src" / "main.py").write_text("print('hi')\n")
    (tmp_path / "secret.txt").write_text("outside the repo\n")
    return root


def test_empty_string_is_the_root(repo):
    assert resolve_inside(repo, "") == repo.resolve()


@pytest.mark.parametrize("rel", ["README.md", "src/main.py", "src/pkg", "./README.md"])
def test_paths_inside_resolve_to_absolute_resolved_paths(repo, rel):
    got = resolve_inside(repo, rel)
    assert got.is_absolute()
    assert got == (repo / rel).resolve()


def test_dotdot_that_stays_inside_is_allowed(repo):
    assert resolve_inside(repo, "src/../README.md") == (repo / "README.md").resolve()
    assert resolve_inside(repo, "src/pkg/../main.py") == (repo / "src/main.py")


def test_nonexistent_path_inside_is_allowed_and_not_created(repo):
    got = resolve_inside(repo, "does/not/exist.txt")
    assert got == repo.resolve() / "does" / "not" / "exist.txt"
    assert not got.exists()


@pytest.mark.parametrize(
    "rel",
    [
        "/etc/passwd",
        "/",
        "C:\\Windows\\system32",
        "C:/Windows",
        "\\\\server\\share\\x",
        "\\etc\\passwd",
    ],
)
def test_absolute_paths_are_refused(repo, rel):
    with pytest.raises(ToolRefused, match="absolute"):
        resolve_inside(repo, rel)


@pytest.mark.parametrize(
    "rel",
    [
        "..",
        "../secret.txt",
        "../../etc/passwd",
        "src/../../secret.txt",
        "src/pkg/../../../secret.txt",
        "..\\secret.txt",
        "src\\..\\..\\secret.txt",
        "../repo/README.md",  # lexically leaves the root, even though it re-enters
    ],
)
def test_climbing_out_is_refused(repo, rel):
    with pytest.raises(ToolRefused, match="climbs out"):
        resolve_inside(repo, rel)


def test_symlink_to_outside_file_is_refused(repo, tmp_path):
    (repo / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(ToolRefused, match="outside"):
        resolve_inside(repo, "link.txt")


def test_symlink_to_outside_directory_is_refused(repo, tmp_path):
    (repo / "outdir").symlink_to(tmp_path)
    with pytest.raises(ToolRefused, match="outside"):
        resolve_inside(repo, "outdir/secret.txt")
    with pytest.raises(ToolRefused, match="outside"):
        resolve_inside(repo, "outdir")


def test_symlink_pointing_inside_is_allowed(repo):
    (repo / "alias.md").symlink_to(repo / "README.md")
    assert resolve_inside(repo, "alias.md") == (repo / "README.md").resolve()


def test_symlink_loop_is_refused_not_a_crash(repo):
    (repo / "a").symlink_to(repo / "b")
    (repo / "b").symlink_to(repo / "a")
    try:
        resolved = resolve_inside(repo, "a")
    except ToolRefused:
        return
    # some Python versions resolve a loop without raising; it must stay inside
    assert resolved.is_relative_to(repo.resolve())


@pytest.mark.parametrize(
    "rel",
    [
        ".git",
        ".git/config",
        ".git/HEAD",
        "./.git/config",
        "src/../.git/config",
        ".GIT/config",
        ".Git",
    ],
)
def test_git_directory_is_refused(repo, rel):
    with pytest.raises(ToolRefused, match=r"\.git"):
        resolve_inside(repo, rel)


def test_symlink_into_git_directory_is_refused(repo):
    (repo / "sneaky").symlink_to(repo / ".git")
    with pytest.raises(ToolRefused, match=r"\.git"):
        resolve_inside(repo, "sneaky/config")


def test_names_that_merely_contain_git_are_fine(repo):
    (repo / ".gitignore").write_text("*.pyc\n")
    (repo / "my.git.notes").write_text("x")
    assert resolve_inside(repo, ".gitignore").name == ".gitignore"
    assert resolve_inside(repo, "my.git.notes").name == "my.git.notes"


def test_nul_byte_is_refused(repo):
    with pytest.raises(ToolRefused, match="NUL"):
        resolve_inside(repo, "README.md\x00.png")


def test_refusal_message_names_the_path_but_is_a_toolrefused(repo):
    with pytest.raises(ToolRefused) as err:
        resolve_inside(repo, "../../etc/passwd")
    assert "../../etc/passwd" in str(err.value)


def test_root_given_as_a_symlinked_path_still_works(repo, tmp_path):
    alias = tmp_path / "alias_to_repo"
    alias.symlink_to(repo)
    assert resolve_inside(alias, "README.md") == (repo / "README.md").resolve()
    with pytest.raises(ToolRefused):
        resolve_inside(alias, "../secret.txt")


# ── The three shipped tools go through it ─────────────────────────────────


def _tool(repo, name):
    return {t.name: t for t in repo_tools(repo)}[name]


def test_read_file_reads_inside_and_refuses_outside(repo, tmp_path):
    read = _tool(repo, "read_file").handler
    assert read({"path": "README.md"})["content"] == "hello\n"
    for bad in ("../secret.txt", "/etc/passwd", ".git/config"):
        with pytest.raises(ToolRefused):
            read({"path": bad})


def test_read_file_refuses_a_symlink_that_leads_out(repo, tmp_path):
    (repo / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(ToolRefused):
        _tool(repo, "read_file").handler({"path": "link.txt"})


def test_list_files_refuses_outside_and_never_lists_git(repo, tmp_path):
    ls = _tool(repo, "list_files").handler
    listed = ls({"path": ""})["files"]
    assert "README.md" in listed and "src/main.py" in listed
    assert not any(p.startswith(".git") for p in listed)
    for bad in ("..", "../..", "/", ".git"):
        with pytest.raises(ToolRefused):
            ls({"path": bad})


def test_tools_work_when_the_repo_root_is_reached_through_a_symlink(repo, tmp_path):
    alias = tmp_path / "alias_to_repo"
    alias.symlink_to(repo)
    tools = {t.name: t for t in repo_tools(alias)}
    assert tools["read_file"].handler({"path": "src/main.py"})["path"] == "src/main.py"
    assert "README.md" in tools["list_files"].handler({"path": ""})["files"]
