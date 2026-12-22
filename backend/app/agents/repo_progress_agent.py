"""Repo Progress agent (team agent, T5): where does the project stand?

For each assignment on the Deadline agent's timeline, one status (on track,
behind, upcoming, unavailable) grounded in what read-only tools found in the
team's repository. Design and reasons: docs/plan-repo-progress.md.

How it stays grounded:

- The model investigates through `run_tool_loop` (list_files, read_file,
  git_log) and then reports statuses; it never writes evidence. Evidence is
  built here from the successful tool results: the model names a commit by
  hash and a file by path and quote, and code looks them up. Whatever it cannot
  find is dropped.
- Real is not enough, it must be relevant: a cited commit has to fall inside
  the assignment's date window, `on_track` needs such a commit, and a file
  counts only through a long, non-stub quote that is really in the file.
- `behind` and `upcoming` are claims about absence and timing, which a judge
  cannot check, so code does: `behind` needs a refreshed clone, a git log that
  provably reaches back over the window, little activity in it, and a near due
  date. A claim the rules refuse is shown as `unavailable` with a fixed reason.
- One item per assignment: this module walks the assignments, not the model's
  answer.
- Repo text and schedule text reach prompts only through `wrap_untrusted`.
- Notes, labels and evidence carry no repository title or URL (notes reach MCP
  clients).
"""

import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from rq.timeouts import BaseTimeoutException
from sqlalchemy import func, select

from app.agents._meta import as_date
from app.core.ingestion import repo_fetch
from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.tool_loop import ToolCallRecord, ToolLoopResult, run_tool_loop
from app.core.tools import repo_tools
from app.core.untrusted import UNTRUSTED_NOTICE, wrap_untrusted
from app.models import Resource, ResourceItem, ToolCall

logger = logging.getLogger(__name__)

DEADLINE_AGENT_ID = "deadline_agent"

MANIFEST = AgentManifest(
    agent_id="repo_progress_agent",
    display_name="Assignment Progress",
    description=(
        "Inspects the project repository through read-only tools and reports "
        "a status for each assignment, with evidence."
    ),
    required_resource_tags=["project-code"],
    optional_upstream_agents=[DEADLINE_AGENT_ID],
    output_archetype="status_item",
    trigger="on_demand",
    # The fingerprint has no date and sees the repo only as of the last
    # ingestion, so a cached run would age and miss new commits.
    cacheable=False,
    dashboard_widget=False,
    tools=["list_files", "read_file", "git_log"],
)

# Scope
MAX_REPOS = 3
MAX_SHOWN = 16  # deadlines shown to the model
MAX_REPORTED = 8  # items reported (applied after the model's repo_work call)
# Loop calls shared across repos: one repo or two get 8 each, three get 5 each.
TOTAL_STEPS = 16
MAX_STEPS_PER_REPO = 8
MIN_STEPS_PER_REPO = 3
# Windows and state rules
WINDOW_DAYS = 42
MIN_LOOKBACK_DAYS = 14
UPCOMING_MIN_DAYS = 7
BEHIND_MAX_DAYS = 28
BEHIND_MAX_COMMITS = 5
ACTIVITY_DAYS = 14  # the no-deadlines fallback looks this far back
# Evidence bounds (the verifier's judge reads these unwrapped)
MIN_QUOTE_CHARS = 20
MAX_QUOTE_CHARS = 120
MAX_DETAIL_CHARS = 300
MAX_LINE_CHARS = 120  # author and subject of a commit line, together
MAX_PATH_CHARS = 120
MAX_CHANGED_PATHS = 8
MAX_CITED_COMMITS = 3
MAX_CITED_FILES = 3
MAX_FILE_COMMITS = 2  # commits taken from one file's history
DIGEST_CHARS = 1_500  # per tool result in the report prompt
DIGEST_TOTAL_CHARS = 24_000
GIT_TIMEOUT_SECONDS = 10

STATES = ("on_track", "behind", "upcoming", "unavailable")
PAST_SENTENCE = (
    "Judged up to the due date; whether it was submitted cannot be checked here."
)
UNAVAILABLE = "The repository does not show enough to judge this assignment"
NO_STATUS = "No status was reported for this assignment."

_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_HEX = re.compile(r"[0-9a-f]{7,40}")
# A line of the git_log tool's output as git printed it: abbreviated hash, then
# an ISO date. The tool splits output on every Unicode line break, so a commit
# message can make one commit look like two; only lines that start like this are
# looked at, and each one is then re-read from git itself (`_truth`).
_LOG_LINE = re.compile(r"^([0-9a-f]{7,40}) \d{4}-\d\d-\d\dT")
# One record per commit, fields split on \x1f. A commit message is free text, so
# a record is only ever read for a hash that was listed first (hash-only output
# cannot be forged), and only its first record is used; the hash and the date
# are the first two fields and come from git, not from the message.
_FORMAT = "--format=%h%x1f%cI%x1f%an%x1f%s%x1e"
# A line that opens a file (or is not code at all): never a useful quote.
_TRIVIAL_START = re.compile(
    r"^(#|//|/\*|\*|\"\"\"|'''|import\b|from\s+\S+\s+import\b|using\b|package\b|"
    r"copyright\b|license\b)",
    re.I,
)
# The first real line under a header that makes it a placeholder.
_STUB_BODY = re.compile(
    r"^\s*(pass\b|\.\.\.|raise\s+NotImplemented|return(\s+None)?\s*$|todo\b|#\s*todo)",
    re.I,
)
# A quote that only shows a placeholder proves nothing about progress.
_STUB = re.compile(r"notimplemented|\btodo\b|\bfixme\b|\bpass\b\s*$|\.\.\.\s*$", re.I)


# ── What the model is asked for ─────────────────────────────────────────────


class _Cited(BaseModel):
    repo: int  # 1-based position in the list the prompt showed
    commit: str | None = None  # hash, 7+ characters
    path: str | None = None
    quote: str | None = None  # verbatim from read_file


class _Status(BaseModel):
    assignment: int  # 1-based index into the list the prompt showed
    repo_work: bool  # False: not something a repo can show (an exam)
    state: Literal["on_track", "behind", "upcoming", "unavailable"]
    detail: str
    cites: list[_Cited] = []


class _Report(BaseModel):
    statuses: list[_Status] = []


# ── Scope: assignments and repositories (deterministic) ─────────────────────


def _today() -> date:
    return date.today()


@dataclass
class _Assignment:
    index: int  # 1-based, as shown to the model
    title: str
    description: str
    due: date
    days_left: int
    window_start: date
    window_end: date
    source_refs: list[dict]

    @property
    def label(self) -> str:
        return f"{self.title} — {self.due.isoformat()}"

    @property
    def past(self) -> bool:
        return self.days_left < 0


def select_assignments(
    upstream: dict[str, list[dict]], today: date
) -> tuple[list[_Assignment], int]:
    """The deadlines to report on, in the order shown to the model, and how many
    had a date that could not be read. Today-or-later first (earliest first),
    then past ones (most recent first)."""
    dated: list[tuple[date, dict]] = []
    unreadable = 0
    for payload in upstream.get(DEADLINE_AGENT_ID) or []:
        due = as_date(payload.get("date"))
        if due is None:
            unreadable += 1
        else:
            dated.append((due, payload))
    future = sorted((p for p in dated if p[0] >= today), key=lambda p: p[0])
    past = sorted((p for p in dated if p[0] < today), key=lambda p: p[0], reverse=True)

    assignments = []
    for index, (due, payload) in enumerate((future + past)[:MAX_SHOWN], start=1):
        end = min(today, due)
        assignments.append(
            _Assignment(
                index=index,
                title=_clean(payload.get("title", ""), 200),
                description=_clean(payload.get("description", ""), 400),
                due=due,
                days_left=(due - today).days,
                window_start=min(
                    due - timedelta(days=WINDOW_DAYS),
                    end - timedelta(days=MIN_LOOKBACK_DAYS),
                ),
                window_end=end,
                source_refs=[
                    dict(ref)
                    for ref in payload.get("source_refs") or []
                    if isinstance(ref, dict)
                    and isinstance(ref.get("resource_item_id"), int)
                ],
            )
        )
    return assignments, unreadable


@dataclass
class _Repo:
    position: int  # 1-based, in resource-id order
    resource_id: int
    title: str
    locator: str
    credential_ref: str | None
    items: list[ResourceItemView]
    root: Path | None = None
    refreshed: bool = False
    steps: int = 0
    base_step: int = 0
    loop: ToolLoopResult | None = None
    head_sha: str = ""
    commit_count: int = 0
    truth: dict = field(default_factory=dict)  # hash -> git's own record


def select_repos(ctx: AgentContext) -> tuple[list[_Repo], int, int]:
    """(tracked repositories, skipped non-repo resources, extra repos over the
    cap). Only git repositories can be tracked: an uploaded folder has no
    history."""
    by_resource: dict[int, list[ResourceItemView]] = {}
    for item in ctx.resources.get("project-code", []):
        by_resource.setdefault(item.resource_id, []).append(item)

    db = ctx.llm.db
    repos: list[_Repo] = []
    skipped = 0
    for resource_id in sorted(by_resource):
        items = sorted(by_resource[resource_id], key=lambda i: i.id)
        resource = db.get(Resource, resource_id)
        if resource is None or resource.kind != "repo":
            skipped += 1
            continue
        repos.append(
            _Repo(
                position=0,
                resource_id=resource_id,
                title=resource.title or resource.locator,
                locator=resource.locator,
                credential_ref=resource.credential_ref,
                items=items,
            )
        )
    extra = max(0, len(repos) - MAX_REPOS)
    repos = repos[:MAX_REPOS]
    for position, repo in enumerate(repos, start=1):
        repo.position = position
    return repos, skipped, extra


# ── Text hygiene ────────────────────────────────────────────────────────────


def _clean(text, limit: int) -> str:
    """One line, no control characters, at most `limit` characters."""
    flat = _CONTROL.sub(" ", str(text if text is not None else ""))
    return re.sub(r" {2,}", " ", flat).strip()[:limit]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _posix(path: str) -> str:
    return str(path).replace("\\", "/")


# ── Step 1: refresh the clones ──────────────────────────────────────────────


def _refresh(ctx: AgentContext, repo: _Repo) -> None:
    """Pull (or clone) through the existing repo-fetch path. A failure keeps an
    existing clone but marks it not refreshed; no clone, no repo. A job timeout
    is never absorbed here."""
    db = ctx.llm.db
    try:
        repo.root = repo_fetch.clone_or_pull(db, repo.locator, repo.credential_ref)
        repo.refreshed = True
    except BaseTimeoutException:
        raise
    except Exception:
        logger.exception(
            "repo_progress_agent: refresh of repository %s failed", repo.position
        )
        existing = repo_fetch.local_clone_path(repo.locator)
        if (existing / ".git").exists():
            repo.root = existing
            ctx.notes.append(
                f"Repository {repo.position} could not be refreshed; showing the "
                "clone from the last successful fetch."
            )
        else:
            ctx.notes.append(
                f"Repository {repo.position} could not be fetched; skipped."
            )
    if repo.root is not None:
        try:
            git = repo_fetch.repo_git_evidence(repo.root)
            repo.head_sha = git.get("head_sha", "")
            repo.commit_count = int(git.get("commit_count") or 0)
        except BaseTimeoutException:
            raise
        except Exception:
            logger.exception("repo_progress_agent: could not read git facts")


# ── Step 2: investigate (the tool loop) ─────────────────────────────────────


def _when(a: _Assignment) -> str:
    if a.days_left < 0:
        return f"{-a.days_left} days ago"
    return "today" if a.days_left == 0 else f"{a.days_left} days left"


def _assignments_block(assignments: list[_Assignment]) -> str:
    lines = [
        f"{a.index}. {a.title} — {a.due.isoformat()} ({_when(a)}): {a.description}"
        for a in assignments
    ]
    return wrap_untrusted("\n".join(lines), source="course schedule")


_INVESTIGATE = """{notice}

You are checking a student team's project repository for progress. Today is
{today}. {repo_line}

{task}

Use the tools: list_files, read_file and git_log. git_log returns at most 20
recent commits of the default branch and cannot filter; read_file reads one
file. For each assignment, read the main file or test that would hold its work,
so that you can quote it. Look at recent commits, at whether the files and tests the work calls for
exist, and at whether they hold real code or only stubs. When you have seen
enough, answer in plain text with what the repository shows. Do not guess: say
what you could not see.
"""


def _investigate(
    ctx: AgentContext, repo: _Repo, repos: int, today: date, assignments
) -> None:
    db = ctx.llm.db
    repo.base_step = (
        db.scalar(
            select(func.max(ToolCall.step)).where(
                ToolCall.agent_run_id == ctx.llm.agent_run_id
            )
        )
        or 0
    )
    if assignments:
        task = (
            "The assignments to check (from the course schedule):\n"
            + _assignments_block(assignments)
        )
    else:
        task = "There are no due dates to compare against. Review the recent activity."
    prompt = _INVESTIGATE.format(
        notice=UNTRUSTED_NOTICE,
        today=today.isoformat(),
        repo_line=f"This is repository {repo.position} of {repos}."
        if repos > 1
        else "",
        task=task,
    )
    repo.loop = run_tool_loop(ctx, prompt, repo_tools(repo.root), max_steps=repo.steps)


# ── Facts: what the successful tool calls returned ──────────────────────────


@dataclass
class _Commit:
    line: str  # as git_log printed it
    hash: str
    day: date | None
    step: int  # the stored ToolCall.step of the call that returned it
    via: str = ""  # set when the commit came from a file's history, not the log
    changed: list[str] | None = None  # the paths it touched, once looked up
    subject: str = ""  # the commit subject alone (the line also holds the author)

    def shown(self) -> str:
        """The line as it goes into evidence: hash, date, then author and
        subject clipped and on one line."""
        parts = self.line.split(" ", 2)
        rest = _clean(parts[2] if len(parts) > 2 else "", MAX_LINE_CHARS)
        return f"{parts[0]} {parts[1] if len(parts) > 1 else ''} {rest}".strip()


@dataclass
class _Facts:
    log: list[_Commit] = field(default_factory=list)  # the widest git_log
    log_step: int | None = None
    reads: dict[str, tuple[str, int]] = field(
        default_factory=dict
    )  # path -> (text, step)
    listed: int | None = None
    truncated: bool = False


def _git_run(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "--literal-pathspecs", "-C", str(root), *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return out.stdout if out.returncode == 0 else None


def _git_hashes(root: Path, *args: str) -> list[str]:
    """Full hashes from `--format=%H` output: nothing a commit message says can
    appear in it."""
    out = _git_run(root, *args, "--format=%H") or ""
    return [h for h in out.split() if re.fullmatch(r"[0-9a-f]{40}", h)]


def _git_record(root: Path, hash_: str) -> tuple[str, str, str, str] | None:
    """(hash, ISO date, author, subject) of one commit as git says it, or None."""
    out = _git_run(root, "log", "-1", _FORMAT, hash_, "--")
    if not out:
        return None
    first = out.split("\x1e", 1)[0].lstrip("\n")
    fields = first.split("\x1f", 3)
    if len(fields) == 4 and _HEX.fullmatch(fields[0].lower()):
        return fields[0], fields[1], fields[2], fields[3]
    return None


def _commit_from(
    record: tuple[str, str, str, str], step: int, via: str = ""
) -> _Commit:
    hash_, iso, author, subject = record
    return _Commit(
        f"{hash_} {iso} {author}: {subject}",
        hash_,
        as_date(iso),
        step,
        via=via,
        subject=subject,
    )


def _truth(repo: _Repo, short: str, step: int) -> _Commit | None:
    """What git itself says about a hash the log tool printed: the real date and
    subject, or None if there is no such commit. A forged log line cannot make a
    commit older or newer than it is."""
    key = short.lower()
    if key not in repo.truth:
        repo.truth[key] = (
            _git_record(repo.root, short) if repo.root is not None else None
        )
    record = repo.truth[key]
    return _commit_from(record, step) if record else None


def _facts(repo: _Repo) -> _Facts:
    """Only `ok` records count; refused, not_allowed and error calls are in the
    trace and nowhere else."""
    facts = _Facts()
    if repo.loop is None:
        return facts
    for record in repo.loop.calls:
        if record.status != "ok" or not isinstance(record.result, dict):
            continue
        step = repo.base_step + record.step
        result = record.result
        if record.name == "git_log" and isinstance(result.get("commits"), list):
            commits, seen = [], set()
            for line in result["commits"]:
                match = _LOG_LINE.match(str(line))
                if match is None:
                    continue  # not a line git printed
                commit = _truth(repo, match.group(1), step)
                if commit is None or commit.hash.lower() in seen:
                    continue
                seen.add(commit.hash.lower())
                commits.append(commit)
            if len(commits) > len(facts.log):
                facts.log, facts.log_step = commits, step
        elif record.name == "read_file" and isinstance(result.get("path"), str):
            facts.reads[_posix(result["path"])] = (str(result.get("content", "")), step)
        elif record.name == "list_files" and isinstance(result.get("files"), list):
            if facts.listed is None or len(result["files"]) > facts.listed:
                facts.listed = len(result["files"])
                facts.truncated = bool(result.get("truncated"))
    return facts


def _covers(repo: _Repo, facts: _Facts, start: date) -> bool:
    """Does the log show every commit from `start` on? Either its oldest commit
    is that old, or it holds the repository's whole history (the repo's own
    commit count, never the model's `n`)."""
    if not facts.log:
        return False
    oldest = min((c.day for c in facts.log if c.day), default=None)
    if oldest is not None and oldest <= start:
        return True
    return repo.commit_count > 0 and len(facts.log) >= repo.commit_count


def _in_window(commit: _Commit, start: date, end: date) -> bool:
    return commit.day is not None and start <= commit.day <= end


# ── Step 3: report (one structured call) ────────────────────────────────────


def _render(record: ToolCallRecord) -> str:
    result = record.result or {}
    if "commits" in result:
        return "\n".join(str(c) for c in result["commits"])
    if "content" in result:
        return f"{result.get('path', '')}\n{result['content']}"
    if "files" in result:
        more = " (truncated)" if result.get("truncated") else ""
        return "\n".join(str(f) for f in result["files"]) + more
    return str(result)


def _digest(repos: list[_Repo]) -> str:
    blocks, used = [], 0
    for repo in repos:
        if repo.loop is None:
            continue
        for record in repo.loop.calls:
            if record.status != "ok":
                continue
            text = _render(record)[:DIGEST_CHARS]
            if used + len(text) > DIGEST_TOTAL_CHARS:
                return "\n\n".join(blocks)
            used += len(text)
            args = ", ".join(f"{k}={v!r}" for k, v in record.args.items())
            blocks.append(
                wrap_untrusted(
                    text, source=f"repository {repo.position}: {record.name}({args})"
                )
            )
    return "\n\n".join(blocks)


_REPORT = """{notice}

A student team's repository was inspected with read-only tools. Report a status
for each assignment below, using ONLY what the tool results show. Today is
{today}.

ASSIGNMENTS (from the course schedule):
{assignments}

NOTES FROM THE INSPECTION:
{notes}

TOOL RESULTS:
{digest}

For each assignment give:
- assignment: its number.
- repo_work: false if a repository cannot show progress on it (an exam, a
  lecture), true otherwise.
- state: on_track (commits in the window that fit this assignment), behind
  (little or no activity in the window; only when it is due within 28 days or
  has passed), upcoming (more than 7 days left and no work expected yet) or
  unavailable (the repository cannot show it). A date that has passed can be
  on_track or behind, never upcoming; something due within 7 days is on_track,
  behind or unavailable, never upcoming.
- detail: at most two sentences, saying only what the cited commits and quotes
  show. Describe, do not quote.
- cites: what supports it. For a commit give its repository number and its hash
  from the git_log results. For a file give the repository number, the path and
  a verbatim quote of 20 or more characters copied from a file you read with
  read_file (not a placeholder, not from memory). Cite only what the tool
  results contain; a status you cannot cite is unavailable.
"""


def _report(ctx: AgentContext, repos: list[_Repo], assignments, today: date) -> _Report:
    notes = "\n".join(r.loop.text for r in repos if r.loop is not None and r.loop.text)
    prompt = _REPORT.format(
        notice=UNTRUSTED_NOTICE,
        today=today.isoformat(),
        assignments=_assignments_block(assignments),
        notes=wrap_untrusted(notes or "(none)", source="inspection notes"),
        digest=_digest(repos) or "(no tool call returned a result)",
    )
    result = ctx.llm.generate(prompt, response_schema=_Report)
    return result.parsed if isinstance(result.parsed, _Report) else _Report()


# ── Step 4: build the items (code) ──────────────────────────────────────────


@dataclass
class _Cites:
    commits: dict[int, list[_Commit]] = field(default_factory=dict)  # repo -> counted
    quotes: dict[int, list[tuple[str, str, int]]] = field(default_factory=dict)
    dropped: int = 0


def _is_placeholder(text: str, quote: str) -> bool:
    """True when the quote is not code worth citing: a comment, import or
    licence line, or a block header (`def f():`, `class A:`) whose body, in the
    file, is a placeholder. `_STUB` already refuses placeholder text inside the
    quote; this looks at what follows it."""
    q = quote.strip()
    if _TRIVIAL_START.match(q):
        return True
    if not q.endswith((":", "{")):
        return False
    pattern = r"\s+".join(re.escape(token) for token in q.split())
    found = re.search(pattern, text)
    if found is None:
        return False
    for line in text[found.end() : found.end() + 600].splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(('"""', "'''")) and (
            stripped.count('"""') + stripped.count("'''") >= 2
        ):
            continue  # a one-line docstring
        return bool(_STUB_BODY.match(line))
    return True  # the file ends at the header


def _find_commit(facts: _Facts, token: str | None) -> _Commit | None:
    wanted = (token or "").strip().lower()
    if not _HEX.fullmatch(wanted):
        return None
    # Only the leading hash field of a log line is ever compared.
    found = {
        c.hash.lower(): c
        for c in facts.log
        if c.hash.lower().startswith(wanted) or wanted.startswith(c.hash.lower())
    }
    return next(iter(found.values())) if len(found) == 1 else None


def _resolve(
    status: _Status,
    assignment: _Assignment,
    repos: list[_Repo],
    facts: dict[int, _Facts],
) -> _Cites:
    cites = _Cites()
    for cite in status.cites:
        repo = next((r for r in repos if r.position == cite.repo), None)
        if repo is None or repo.position not in facts:
            cites.dropped += 1
            continue
        repo_facts = facts[repo.position]
        if cite.commit:
            commit = _find_commit(repo_facts, cite.commit)
            counted = cites.commits.setdefault(repo.position, [])
            if (
                commit is None
                or not _in_window(
                    commit, assignment.window_start, assignment.window_end
                )
                # a merge commit changes nothing itself: it says that work was
                # merged, not what the work was
                or not _changed(repo, commit)
                or not _about(assignment, commit, _changed(repo, commit))
                or any(c.hash == commit.hash for c in counted)
                or len(counted) >= MAX_CITED_COMMITS
            ):
                cites.dropped += 1
            else:
                counted.append(commit)
        if cite.quote is not None or (cite.path and not cite.commit):
            path = _posix(cite.path or "")
            text, step = repo_facts.reads.get(path, (None, 0))
            quote = _norm(cite.quote or "")
            quoted = cites.quotes.setdefault(repo.position, [])
            if (
                text is None
                or len(quote) < MIN_QUOTE_CHARS
                or _STUB.search(quote)
                or _is_placeholder(text, quote)
                or quote not in _norm(text)
                or len(quoted) >= MAX_CITED_FILES
            ):
                cites.dropped += 1
            else:
                quoted.append((path[:MAX_PATH_CHARS], quote[:MAX_QUOTE_CHARS], step))
                # The model usually points at a file, not a commit, and the
                # 20-commit log may not reach the work. What shows that the file
                # was worked on in the window is its own history, which code reads.
                counted = cites.commits.setdefault(repo.position, [])
                added = 0
                for commit in _file_commits(repo, path, assignment, step):
                    if added >= MAX_FILE_COMMITS or len(counted) >= MAX_CITED_COMMITS:
                        break
                    if any(c.hash == commit.hash for c in counted):
                        continue
                    # a file's history is no more trusted than a named commit:
                    # the commit has to change something and be about this work
                    changed = _changed(repo, commit)
                    if not changed or not _about(assignment, commit, changed):
                        continue
                    counted.append(commit)
                    added += 1
    return cites


def _file_commits(
    repo: _Repo, path: str, assignment: _Assignment, step: int
) -> list[_Commit]:
    """The non-merge commits that touched `path` inside the assignment's window
    (newest first, from the last 20 that touched it), read by code with
    `git log -- path`. `path` came back from a successful read_file, so it exists
    in the clone, and it is matched literally, never as a pathspec pattern."""
    if repo.root is None:
        return []
    commits = []
    for full in _git_hashes(repo.root, "log", "-n", "20", "--no-merges", "--", path):
        commit = _truth(repo, full, step)
        if commit is not None:
            commit.via = f"history of {path}"
            commits.append(commit)
    return [
        c
        for c in commits
        if _in_window(c, assignment.window_start, assignment.window_end)
    ]


_GENERIC = frozenset(
    "with from that this have done docs written signed tests test merged page "
    "into their over code work agent project assignment deadline homework "
    "implement implemented implementation milestone update updated final "
    "course".split()
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _title_tokens(title: str) -> set[str]:
    """The words of an assignment title that can say what a commit is about: 4+
    letters (not a generic course word), a letter and digit like "p2", or a word
    followed by a number ("lab 4" gives "lab4")."""
    words = _words(title)
    tokens = {
        w
        for w in words
        if (len(w) >= 4 and w not in _GENERIC and not w.isdigit())
        or re.fullmatch(r"[a-z]+\d+", w)
    }
    for first, second in zip(words, words[1:], strict=False):
        if first.isalpha() and second.isdigit():
            tokens.add(first + second)
    return tokens


def _about(a: _Assignment, commit: _Commit, changed: list[str]) -> bool:
    """A cheap check that a commit has something to do with the assignment: a
    whole word of the title occurs in the commit's subject or in the paths it
    touched (two adjacent words count as one, so `secret_store.py` has
    "secretstore"). A title with no checkable word ("PAT UI milestone") matches
    nothing: with no word to compare, any in-window commit would pass, which is
    how a session-record commit once backed an `on_track` item. This catches the
    model citing whatever commit is newest, or a file's template history; it does
    not prove relevance, the judge still decides that."""
    tokens = _title_tokens(a.title)
    if not tokens:
        return False
    words = _words(f"{commit.subject} {' '.join(changed)}")
    have = set(words) | {x + y for x, y in zip(words, words[1:], strict=False)}
    return bool(tokens & have)


def _changed(repo: _Repo, commit: _Commit) -> list[str]:
    if commit.changed is None:
        commit.changed = _changed_paths(repo, commit)
    return commit.changed


def _changed_paths(repo: _Repo, commit: _Commit) -> list[str]:
    """The paths a cited commit touched, read by code so the judge can see what
    the commit was about."""
    if repo.root is None or not _HEX.fullmatch(commit.hash.lower()):
        return []
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(repo.root),
                "show",
                "--name-only",
                "--format=",
                "--no-color",
                commit.hash,
                "--",
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if out.returncode != 0:
        return []
    paths = [_clean(p, MAX_PATH_CHARS) for p in out.stdout.splitlines() if p.strip()]
    return paths[:MAX_CHANGED_PATHS]


def _refusal(
    status: _Status,
    a: _Assignment,
    repos,
    facts,
    cites: _Cites,
    unchecked: int = 0,
) -> str | None:
    """Why the model's state cannot be shown, or None if the rules allow it."""
    state = status.state
    if state == "upcoming":
        if a.past:
            return "the due date has passed"
        if a.days_left <= UPCOMING_MIN_DAYS:
            return (
                f"the due date is too close ({a.days_left} days left; upcoming "
                f"needs more than {UPCOMING_MIN_DAYS})"
            )
    elif state == "on_track":
        if not any(cites.commits.values()):
            if not _title_tokens(a.title):
                return (
                    "the assignment's title has no word to match a commit "
                    "against, so no commit can be shown to be about it"
                )
            if any(c.commit for c in status.cites):
                return (
                    "the cited commits were rejected (a merge, outside the "
                    f"window {a.window_start} to {a.window_end}, or not about "
                    "this assignment)"
                )
            return (
                f"no commit in the assignment's window ({a.window_start} to "
                f"{a.window_end}) was cited that touches this work"
            )
    elif state == "behind":
        if unchecked:
            return (
                f"{unchecked} repository(ies) tagged project-code could not be "
                "inspected, so absence cannot be shown"
            )
        if not all(r.refreshed for r in repos):
            return "a repository could not be refreshed"
        if a.days_left > BEHIND_MAX_DAYS:
            return (
                f"the due date is too far away ({a.days_left} days; behind is "
                f"only reported within {BEHIND_MAX_DAYS})"
            )
        short = [
            facts[r.position]
            for r in repos
            if not _covers(r, facts[r.position], a.window_start)
        ]
        if short:
            days = [c.day for f in short for c in f.log if c.day]
            starts = f"starts {min(days)}" if days else "is empty"
            return (
                f"the commit history shown does not reach back over the window "
                f"(the log {starts}; the window starts {a.window_start})"
            )
        total = sum(
            sum(
                1
                for c in facts[r.position].log
                if _in_window(c, a.window_start, a.window_end)
            )
            for r in repos
        )
        if total > BEHIND_MAX_COMMITS:
            return (
                f"there is too much recent activity ({total} commits in the "
                f"window; behind means {BEHIND_MAX_COMMITS} or fewer)"
            )
    return None


def _evidence(
    a: _Assignment,
    repo: _Repo,
    facts: _Facts,
    today: date,
    cites: _Cites,
    downgrade: dict | None = None,
) -> dict:
    days = [c.day for c in facts.log if c.day]
    in_window = sum(1 for c in facts.log if _in_window(c, a.window_start, a.window_end))
    steps = {facts.log_step} if facts.log_step else set()
    commits = []
    for commit in cites.commits.get(repo.position, []):
        entry = {"line": commit.shown(), "changed": _changed(repo, commit)}
        if commit.via:
            entry["via"] = commit.via
        commits.append(entry)
        steps.add(commit.step)
    quotes = []
    for path, text, step in cites.quotes.get(repo.position, []):
        quotes.append({"path": path, "text": text})
        steps.add(step)
    evidence = {
        "repo": repo.position,
        "as_of": today.isoformat(),
        "due": a.due.isoformat(),
        "days_left": a.days_left,
        "window": [a.window_start.isoformat(), a.window_end.isoformat()],
        "ref": "HEAD (default branch only)",
        "head_sha": repo.head_sha,
        "refreshed": repo.refreshed,
        "log": {
            "returned": len(facts.log),
            "commit_count": repo.commit_count,
            "oldest": min(days).isoformat() if days else None,
            "newest": max(days).isoformat() if days else None,
            "covers_window": _covers(repo, facts, a.window_start),
            "commits_in_window": in_window,
        },
        "commits": commits,
        "quotes": quotes,
        "tool_steps": sorted(s for s in steps if s),
    }
    if a.index == 0:  # the activity report has no due date
        del evidence["due"], evidence["days_left"]
    if facts.listed is not None:
        evidence["files"] = {"listed": facts.listed, "truncated": facts.truncated}
    if downgrade:
        evidence["downgraded"] = downgrade
    return evidence


def _anchor(repo: _Repo, cites: _Cites) -> ResourceItemView:
    """The project-code item a repo's ref is attached to: the cited file's item
    if there is one, else the repo's first."""
    for path, _, _ in cites.quotes.get(repo.position, []):
        for item in repo.items:
            if _posix(item.path) == path:
                return item
    return repo.items[0]


def _build_item(
    a: _Assignment,
    status: _Status | None,
    repos: list[_Repo],
    facts: dict[int, _Facts],
    today: date,
    ctx: AgentContext,
    stats: dict,
    unchecked: int = 0,
    live_refs: set[int] | None = None,
) -> dict:
    cites = _Cites()
    state = "unavailable"
    detail = NO_STATUS
    # An unavailable item says why, in the evidence the judge reads: "the
    # repository does not show enough" on its own reads as a claim about the
    # repository, and a judge shown a schedule date and a busy log disputes it.
    downgrade = {
        "proposed": "none",
        "reason": "the model's report did not include this assignment",
    }
    if status is not None:
        downgrade = None
        cites = _resolve(status, a, repos, facts)
        stats["dropped_cites"] += cites.dropped
        state, detail = status.state, _clean(status.detail, MAX_DETAIL_CHARS)
        reason = _refusal(status, a, repos, facts, cites, unchecked)
        if reason is None and state != "unavailable" and not detail:
            reason = "no explanation was reported"
        if reason is not None:
            ctx.notes.append(
                f"{a.label}: {state} could not be supported ({reason}); shown as unavailable."
            )
            downgrade = {"proposed": state, "reason": reason}
            state, detail = "unavailable", f"{UNAVAILABLE}: {reason}."
        elif state == "unavailable":
            reason = "the model proposed no status that its citations could support"
            downgrade = {"proposed": "unavailable", "reason": reason}
            detail = f"{UNAVAILABLE}: {reason}."
        elif a.past:
            detail = f"{detail} {PAST_SENTENCE}"

    # An on_track item cites the repos that supplied its commits and quotes.
    # Every other item (behind and upcoming are claims about absence and timing;
    # unavailable claims nothing) cites every tracked repo, so it shows what was
    # searched. Every ref carries evidence: code items have no text for an
    # excerpt to match.
    if state == "unavailable":
        cites = _Cites()
    cited = [
        r
        for r in repos
        if state == "on_track"
        and (cites.commits.get(r.position) or cites.quotes.get(r.position))
    ]
    refs = []
    for repo in cited or repos:
        refs.append(
            {
                "resource_item_id": _anchor(repo, cites).id,
                "evidence": _evidence(
                    a, repo, facts[repo.position], today, cites, downgrade
                ),
            }
        )
    # The Deadline item's own refs ground the date of a status. An unavailable
    # item claims nothing about the date, and a judge shown the schedule row's
    # description ("custom agent registered ...") reads it as proof the work was
    # done, so those items do not carry them. A ref that points at an item that
    # no longer exists would make the verifier drop the whole item.
    for ref in a.source_refs if state != "unavailable" else []:
        if live_refs is None or ref["resource_item_id"] in live_refs:
            refs.append(ref)
        else:
            stats["dangling_refs"] += 1
    return {"label": a.label, "detail": detail, "state": state, "source_refs": refs}


def _activity_item(
    repos: list[_Repo], facts: dict[int, _Facts], today: date, ctx: AgentContext
) -> list[dict]:
    """No usable due dates: report recent activity, written by code from the
    log, with no state."""
    start = today - timedelta(days=ACTIVITY_DAYS)
    stub = _Assignment(0, "Repository activity", "", today, 0, start, today, [])
    refs, total, newest = [], 0, None
    for repo in repos:
        repo_facts = facts[repo.position]
        if not repo_facts.log:
            continue
        mine = [c for c in repo_facts.log if _in_window(c, start, today)]
        total += len(mine)
        days = [c.day for c in repo_facts.log if c.day]
        newest = max([newest, *days]) if newest else max(days, default=None)
        refs.append(
            {
                "resource_item_id": repo.items[0].id,
                "evidence": _evidence(stub, repo, repo_facts, today, _Cites()),
            }
        )
    if not refs:
        ctx.notes.append(
            "No repository history could be read, so no activity is reported."
        )
        return []
    last = f"; the latest is dated {newest.isoformat()}" if newest else ""
    # A full log that does not reach the start of the period only gives a floor.
    short = any(not _covers(r, facts[r.position], start) for r in repos)
    count = f"At least {total}" if short else f"{total}"
    stale = (
        " A clone could not be refreshed, so newer commits may be missing."
        if not all(r.refreshed for r in repos)
        else ""
    )
    detail = f"{count} commit(s) in the last {ACTIVITY_DAYS} days{last}.{stale}"
    return [{"label": "Repository activity", "detail": detail, "source_refs": refs}]


# ── Entry point ─────────────────────────────────────────────────────────────


def run(ctx: AgentContext) -> list[dict]:
    today = _today()
    repos, skipped, extra = select_repos(ctx)
    if skipped:
        ctx.notes.append(
            f"{skipped} resource(s) tagged project-code are not git repositories and were skipped."
        )
    if extra:
        ctx.notes.append(
            f"Only the first {MAX_REPOS} repositories are tracked; {extra} skipped."
        )
    if not repos:
        ctx.notes.append(
            "No git repository has files tagged project-code, so there is nothing to inspect. "
            "Tag the repository's code files project-code."
        )
        return []

    assignments, unreadable = select_assignments(ctx.upstream, today)
    dated = sum(
        1
        for p in ctx.upstream.get(DEADLINE_AGENT_ID) or []
        if as_date(p.get("date")) is not None
    )
    hidden = max(0, dated - len(assignments))
    if hidden:
        ctx.notes.append(
            f"{hidden} more dated deadline(s) were not shown to the model (limit {MAX_SHOWN})."
        )
    tracked = len(repos)
    for repo in repos:
        _refresh(ctx, repo)
    repos = [r for r in repos if r.root is not None]
    # Repositories that carry project-code files but were not inspected (not git,
    # over the cap, or not fetched) are places the work could be: absence cannot
    # be claimed while any exists.
    unchecked = skipped + extra + (tracked - len(repos))
    if not repos:
        return []

    budget = min(MAX_STEPS_PER_REPO, max(MIN_STEPS_PER_REPO, TOTAL_STEPS // len(repos)))
    for repo in repos:
        repo.steps = budget
        _investigate(ctx, repo, len(repos), today, assignments)
    facts = {r.position: _facts(r) for r in repos}

    ctx.details["repos"] = [
        {
            "repo": r.position,
            "title": r.title,
            "head_sha": r.head_sha,
            "refreshed": r.refreshed,
            "stopped": r.loop.stopped if r.loop else None,
            "calls": len(r.loop.calls) if r.loop else 0,
        }
        for r in repos
    ]

    if not assignments:
        ctx.notes.append(
            "No dated deadlines were available, so only recent activity is reported."
        )
        return _activity_item(repos, facts, today, ctx)

    report = _report(ctx, repos, assignments, today)
    if not report.statuses:
        ctx.notes.append("The model reported no statuses.")
    first: dict[int, _Status] = {}
    ignored = 0
    for status in report.statuses:
        if status.assignment in first:
            ignored += 1
        else:
            first[status.assignment] = status

    ref_ids = {r["resource_item_id"] for a in assignments for r in a.source_refs}
    live_refs = (
        set(
            ctx.llm.db.scalars(
                select(ResourceItem.id).where(ResourceItem.id.in_(ref_ids))
            )
        )
        if ref_ids
        else set()
    )
    stats = {"dropped_cites": 0, "dangling_refs": 0}
    items, reported, not_repo_work, over_cap = [], [], [], 0
    for a in assignments:
        status = first.get(a.index)
        if status is not None and not status.repo_work:
            not_repo_work.append(a.label)
            continue
        if len(items) >= MAX_REPORTED:
            over_cap += 1
            continue
        item = _build_item(
            a, status, repos, facts, today, ctx, stats, unchecked, live_refs
        )
        items.append(item)
        reported.append({"label": item["label"], "state": item["state"]})
    if over_cap:
        ctx.notes.append(
            f"{over_cap} more deadline(s) were not reported (limit {MAX_REPORTED})."
        )
    if not_repo_work and not items:
        ctx.notes.append(
            f"The model reported none of the {len(not_repo_work)} deadline(s) as "
            "work a repository can show."
        )

    ctx.details.update(
        reported=reported,
        not_repo_work=not_repo_work,
        ignored_duplicates=ignored,
        unreadable_dates=unreadable,
        dropped_cites=stats["dropped_cites"],
        dangling_refs=stats["dangling_refs"],
    )
    return items
