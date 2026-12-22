"""GitLab repo fetching — public repos work as-is; private repos use SecretStore.

A repo resource with no `credential_ref` is treated as public and cloned
anonymously. A private repo (the course's lecture and team-project repos)
carries a `credential_ref` and is fetched with the PAT from
`SecretStore.get`; with no token stored that raises NoTokenStored, whose
message tells the user what to do and is surfaced on the resource. The rest
of the pipeline (walking files, per-file classification) is shared by both
paths.

SECURITY: the token never goes in the clone URL. Git saves the remote URL
in the clone's .git/config, so a token there would sit on disk in plaintext.
It is passed to each git process as an HTTP header through environment
config instead (not argv, so it doesn't show in a process listing). Never
persist, print, or log the token.
"""

import base64
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.secret_store import SecretStore

# Files worth extracting text from when walking a repo.
DOC_SUFFIXES = {".md", ".txt", ".markdown", ".rst", ".pdf"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", ".venv", "venv"}


def _git_env(token: str | None) -> dict[str, str]:
    """Environment for a git process, carrying the PAT as an auth header.

    GitLab accepts HTTP Basic auth with user `oauth2` and the PAT as the
    password. GIT_CONFIG_* applies the header to this one process only;
    nothing is written to the clone's .git/config.
    """
    env = dict(os.environ)
    if token:
        basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
        env.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.extraHeader",
                "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            }
        )
    return env


def _scrub(text: str, token: str | None) -> str:
    """Remove the token (raw or as it appears in the Basic-auth header)."""
    if not token:
        return text
    basic = base64.b64encode(f"oauth2:{token}".encode()).decode()
    return text.replace(token, "***").replace(basic, "***")


def local_clone_path(repo_url: str) -> Path:
    """Where clone_or_pull() keeps the local clone of `repo_url`."""
    return Path(get_settings().repo_clone_dir) / _slug(repo_url)


def clone_or_pull(db: Session, repo_url: str, credential_ref: str | None) -> Path:
    """Clone the repo (or pull if already cloned); returns the local path.

    `credential_ref=None` means a public repo — cloned anonymously, no
    SecretStore involved. With a credential_ref the PAT comes from
    SecretStore; SecretStoreError (no token / unreadable token) propagates
    with a user-facing message.
    """
    token = SecretStore(db).get(credential_ref) if credential_ref else None
    dest = local_clone_path(repo_url)
    if (dest / ".git").exists():
        command = ["git", "-C", str(dest), "pull", "--ff-only"]
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        command = ["git", "clone", repo_url, str(dest)]
    result = subprocess.run(
        command, capture_output=True, text=True, env=_git_env(token)
    )
    if result.returncode != 0:
        # stderr may echo the remote URL — scrub before surfacing.
        message = _scrub(result.stderr, token)
        raise RuntimeError(f"git failed for {repo_url}: {message}")
    return dest


def _slug(repo_url: str) -> str:
    return urlparse(repo_url).path.strip("/").replace("/", "__").removesuffix(".git")


def walk_repo(repo_path: Path) -> list[dict]:
    """List the repo's taggable sub-items.

    Doc-like files get their text extracted for LLM classification; other
    files are listed with empty content and can be classified
    deterministically (in a project repo they default to `project-code`).
    """
    from app.core.ingestion.extract import MAX_CONTENT_CHARS, extract_file

    items: list[dict] = []
    for path in sorted(repo_path.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = str(path.relative_to(repo_path))
        entry = {"path": rel, "title": path.name, "content": ""}
        if path.suffix.lower() in DOC_SUFFIXES:
            try:
                entry["content"] = extract_file(str(path))[:MAX_CONTENT_CHARS]
            except Exception:
                pass
        items.append(entry)
    return items


def repo_git_evidence(repo_path: Path) -> dict:
    """Structured git metadata for `project-code` items (the evidence
    source_refs carry instead of a prose excerpt)."""

    def _git(*args: str) -> str:
        out = subprocess.run(
            ["git", "-C", str(repo_path), *args], capture_output=True, text=True
        )
        return out.stdout.strip()

    return {
        "head_sha": _git("rev-parse", "HEAD"),
        "head_date": _git("log", "-1", "--format=%cI"),
        "commit_count": _git("rev-list", "--count", "HEAD"),
        "recent_commits": _git("log", "-5", "--format=%h %cI %s").splitlines(),
    }
