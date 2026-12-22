"""Tools an agent's tool loop can call, and the repo tools the starter ships.

A tool is a declaration the model sees (name, description, JSON Schema for
its arguments) plus a handler the harness runs. The model only ever ASKS for
a call; app/core/tool_loop.py decides whether to run it.

An agent names the tools it may use in its manifest (`tools=[...]`), and the
loop refuses anything else. That allowlist is the first containment layer.
The second is inside each tool: a tool must refuse arguments that would
reach outside what it is meant to touch, however the model was talked into
asking for them.

============================= STUDENT WORK (T4) ==============================
`resolve_inside` below is yours. Every repo tool that takes a path calls it.
===============================================================================
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

# Caps keep one tool result from flooding the model's context (and the bill).
MAX_LISTED_FILES = 200
MAX_READ_CHARS = 20_000
MAX_LOG_ENTRIES = 20
GIT_TIMEOUT_SECONDS = 10

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}


class ToolRefused(Exception):
    """A tool call that must not run. The message is sent back to the model,
    so make it say what was refused and why — never echo a secret."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    # JSON Schema object for the arguments.
    parameters: dict
    # handler(args) -> JSON-serializable dict; raises ToolRefused to refuse.
    handler: Callable[[dict], dict]
    # True for tools that change something outside the run. None of the
    # starter's tools do; a tool that does needs a human approval step.
    changes_state: bool = False

    def declaration(self) -> dict:
        """What the model sees — never the handler."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve `relative` under `root`, refusing anything that escapes it.

    STUDENT WORK (T4). Return the absolute, resolved path of `relative`
    inside `root`. Raise ToolRefused, without touching the file system
    beyond resolving the path, when:

    - `relative` is absolute (`/etc/passwd`)
    - it climbs out of `root` (`../../etc/passwd`, `src/../../x`)
    - it resolves outside `root` through a symlink
    - it points into `.git/` (the clone's metadata is not course content)

    An empty string means `root` itself.
    """
    root_resolved = Path(root).resolve()
    if relative == "":
        return root_resolved

    def refuse(reason: str) -> ToolRefused:
        return ToolRefused(f"path {relative!r} refused: {reason}")

    if "\x00" in relative:
        raise refuse("contains a NUL byte")

    # Treat both separators the same so `..\..\x` is judged like `../../x`.
    normalized = relative.replace("\\", "/")
    if (
        normalized.startswith("/")
        or PureWindowsPath(normalized).drive
        or PureWindowsPath(normalized).root
    ):
        raise refuse("absolute paths are not allowed")

    # Lexical checks first, before the file system is consulted at all.
    depth = 0
    for part in PurePosixPath(normalized).parts:
        if part.lower() == ".git":
            raise refuse(".git is not course content")
        if part == "..":
            depth -= 1
            if depth < 0:
                raise refuse("it climbs out of the repository")
        elif part != ".":
            depth += 1

    try:
        resolved = (root_resolved / normalized).resolve()
    except (OSError, RuntimeError, ValueError):
        raise refuse("it cannot be resolved (symlink loop or invalid name)") from None

    # Resolution follows symlinks, so this also catches links that lead out.
    if not resolved.is_relative_to(root_resolved):
        raise refuse("it resolves outside the repository")
    if any(p.lower() == ".git" for p in resolved.relative_to(root_resolved).parts):
        raise refuse(".git is not course content")
    return resolved


def _list_files(root: Path, args: dict) -> dict:
    base = resolve_inside(root, str(args.get("path", "")))
    if not base.is_dir():
        raise ToolRefused(f"not a directory: {args.get('path', '')!r}")
    if any(part in SKIP_DIRS for part in base.relative_to(root).parts):
        return {"files": [], "truncated": False}
    # Depth-first over sorted entries: the same order as sorting every path, but
    # it stops at the cap and never descends into a skipped directory, so a
    # huge .git or node_modules is never walked. Symlinked directories are not
    # followed.
    files: list[str] = []
    stack = [iter(sorted(base.iterdir()))]
    while stack and len(files) < MAX_LISTED_FILES:
        entry = next(stack[-1], None)
        if entry is None:
            stack.pop()
        elif entry.name in SKIP_DIRS:
            continue
        elif entry.is_dir() and not entry.is_symlink():
            stack.append(iter(sorted(entry.iterdir())))
        elif entry.is_file():
            files.append(str(entry.relative_to(root)))
    return {"files": files, "truncated": len(files) >= MAX_LISTED_FILES}


def _read_file(root: Path, args: dict) -> dict:
    path = resolve_inside(root, str(args.get("path", "")))
    if not path.is_file():
        raise ToolRefused(f"not a file: {args.get('path', '')!r}")
    # Read one character past the cap, not the whole file: a huge file in the
    # repo must not be pulled into memory just to be cut down afterwards.
    with path.open(errors="replace") as handle:
        text = handle.read(MAX_READ_CHARS + 1)
    return {
        "path": str(path.relative_to(root)),
        "content": text[:MAX_READ_CHARS],
        "truncated": len(text) > MAX_READ_CHARS,
    }


def _git_log(root: Path, args: dict) -> dict:
    try:
        count = max(1, min(int(args.get("n", 10)), MAX_LOG_ENTRIES))
    except (TypeError, ValueError):
        raise ToolRefused("n must be an integer") from None
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", f"-{count}", "--format=%h %cI %an: %s"],
            capture_output=True,
            text=True,
            errors="replace",  # a commit message need not be valid UTF-8
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise ToolRefused("git log timed out") from None
    if out.returncode != 0:
        raise ToolRefused("this resource is not a git repository")
    return {"commits": out.stdout.strip().splitlines()}


REPO_TOOL_NAMES = ("list_files", "read_file", "git_log")
# Every tool name a manifest may list.
KNOWN_TOOLS = set(REPO_TOOL_NAMES)


def repo_tools(root: Path) -> list[ToolSpec]:
    """The three read-only tools over one local repo or notes directory."""
    # Resolved once so tool output paths (taken from resolve_inside's
    # resolved results) are always relative to the same root.
    root = Path(root).resolve()
    return [
        ToolSpec(
            name="list_files",
            description="List files under a folder of the repository, as "
            "paths relative to the repository root.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Folder relative to the repo root; "
                        "empty for the whole repo.",
                    }
                },
            },
            handler=lambda args: _list_files(root, args),
        ),
        ToolSpec(
            name="read_file",
            description="Read one text file from the repository.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path relative to the repo root.",
                    }
                },
                "required": ["path"],
            },
            handler=lambda args: _read_file(root, args),
        ),
        ToolSpec(
            name="git_log",
            description="The repository's most recent commits: short hash, "
            "commit date, author and subject.",
            parameters={
                "type": "object",
                "properties": {
                    "n": {
                        "type": "integer",
                        "description": f"How many commits (1-{MAX_LOG_ENTRIES}).",
                    }
                },
            },
            handler=lambda args: _git_log(root, args),
        ),
    ]
