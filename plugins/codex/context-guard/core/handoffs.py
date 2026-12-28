"""Handoff store: naming, discovery and ranked listing."""

import hashlib
import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path

from core.compose import HANDOFF, Group
from core.config import expand_path
from core.observation import READ, WRITE

BOOKKEEPING_PREFIX = "[context-guard]"
# Prompts a host injects to hand a subagent's report back (T3 Code, Claude Code). Nobody resends
# them, so blocking one would drop the report.
SUBAGENT_RESULT = re.compile(
    r"^(?:\[Subagent hand-back\]|<task-notification>|"
    r"<agent-message(?=\s+from=[\"\'])(?:\s+[\w-]+=(?:\"[^\"<>]*\"|'[^'<>]*'))*\s*>\s*\[Subagent hand-back\])"
)
HANDOFF_REQUEST = re.compile(
    r"^\W*hand-?off\b"
    r"|\b(?:write|save|update|create|make|prepare|refresh|do)\s+(?:(?:a|an|the|my|our|this)\s+)?hand-?off\b"
    r"|\bwrap\s+(?:it\s+|this\s+)?up\b"
    r"|\b(?:start|open|move\s+to|switch\s+to|continue\s+in)\s+a\s+(?:new|fresh)\s+chat\b",
    re.IGNORECASE,
)
IDENTITY_SUFFIX = re.compile(r"-([0-9a-f]{16})\.md$")
NEUTRAL_STEM = "task"
WORKSPACE_FIELD = re.compile(r"(?:^|·)\s*(?:(?:[-*+]|\d+[.)])\s+)?[*_]*workspace:[*_]*\s*([^·]+)", re.IGNORECASE)
PROJECT_FIELD = re.compile(r"(?:^|·)\s*project:\s*([^·]+)", re.IGNORECASE)
SCRATCH_DIRS = ("", "Documents", "Desktop", "Downloads")
MAX_TITLE_CHARS = 80
SHELL_SEPARATORS = {"|", "||", "&&", ";", "&"}
SHELL_REDIRECTS = {">", ">>"}
COPY_COMMANDS = {"cp", "mv", "install"}
COMMAND_WRAPPERS = {"sudo", "env", "command", "nohup", "time"}
ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def task_filename(identity: str) -> str:
    """Render the neutral provisional file name for a chat identity.

    The name never depends on prompt text; the model replaces the neutral stem at first save.

    Args:
        identity: The chat's complete identity; its digest is the file's identity suffix.

    Returns:
        `task-<16 hex digits>.md`.
    """
    suffix = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return f"{NEUTRAL_STEM}-{suffix}.md"


def saved_task_path(path: str) -> str:
    """Find the first-save semantic name sharing this path's identity suffix.

    Existing paths always win; missing or ambiguous matches keep the requested path.

    Args:
        path: A handoff path, possibly provisional.

    Returns:
        The single saved file with the same identity suffix, else `path`; unreadable stores keep `path`.
    """
    if "\0" in path:
        return path
    original = Path(path)
    match = IDENTITY_SUFFIX.search(original.name)
    if match is None:
        return path
    ending = "-" + match[1] + ".md"
    try:
        if original.exists() or original.is_symlink():
            return path
        candidates = [
            candidate
            for candidate in original.parent.glob("*" + ending)
            if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*" + re.escape(ending), candidate.name)
            and not candidate.is_symlink()
            and candidate.is_file()
        ]
    except OSError, UnicodeError:
        return path
    return str(candidates[0]) if len(candidates) == 1 else path


def session_handoff_path(state: dict, identity: str, directory: Path) -> str:
    """Return the session's handoff path and remember it in the state.

    A remembered path (the last handoff written) is kept while it, or the single file adopting its
    identity suffix through `saved_task_path`, exists. Otherwise the session gets the neutral
    provisional path, resolved the same way, so a semantic first save carrying the suffix is adopted.

    Args:
        state: Session state; `handoff_path` is updated.
        identity: The chat's complete identity.
        directory: The handoff store.

    Returns:
        The saved or provisional handoff path.
    """
    remembered = saved_task_path(state.get("handoff_path") or "")
    path = remembered if remembered and Path(remembered).is_file() else ""
    path = path or saved_task_path(str(directory / task_filename(identity)))
    state["handoff_path"] = path
    return path


def awaiting_first_save(path: str, identity: str, directory: Path) -> bool:
    """Tell whether a session's handoff path is still the unsaved neutral provisional path.

    Args:
        path: The session's handoff path from `session_handoff_path`.
        identity: The chat's complete identity.
        directory: The handoff store.

    Returns:
        True when `path` is the identity's provisional path and no file exists there.
    """
    return path == str(directory / task_filename(identity)) and not Path(path).is_file()


def in_store(path: str | None, directory: Path, home: Path) -> bool:
    """Tell whether a path is a Markdown file directly inside the handoff store.

    Args:
        path: Candidate path; `~` expands against `home`.
        directory: The handoff store.
        home: Home directory that `~` stands for.

    Returns:
        True when the resolved path's parent is the resolved store; unresolvable paths give False.
    """
    if not path or not path.endswith(".md"):
        return False
    try:
        resolved, store = expand_path(path, home).resolve(), directory.resolve()
    except OSError, RuntimeError, ValueError:
        return False
    return resolved.parent == store


def resolve(path: str, cwd: str, home: Path) -> str:
    """Make a command's path absolute against its working directory.

    Args:
        path: Path as written; `~` expands against `home`.
        cwd: The command's working directory, or empty when unknown.
        home: Home directory that `~` stands for.

    Returns:
        The expanded path, joined to `cwd` when relative and `cwd` is known.
    """
    candidate = expand_path(path, home)
    return str(candidate if candidate.is_absolute() or not cwd else Path(cwd) / candidate)


def store_path(paths: list[str], cwd: str, home: Path, store: Path) -> str | None:
    """Return the first path that names a handoff in the store.

    Args:
        paths: Paths as written.
        cwd: The command's working directory, or empty when unknown.
        home: Home directory that `~` stands for.
        store: The handoff store.

    Returns:
        The first resolved path inside the store, or None.
    """
    resolved = [resolve(path, cwd, home) for path in paths]
    return next((path for path in resolved if in_store(path, store, home)), None)


def command_segments(words: list[str]) -> list[list[str]]:
    """Split shell words into simple commands at pipes, lists and background separators.

    Args:
        words: Shell words of one command line.

    Returns:
        The non-empty simple commands.
    """
    segments: list[list[str]] = [[]]
    for word in words:
        if word in SHELL_SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(word)
    return [segment for segment in segments if segment]


def split_redirects(words: list[str]) -> tuple[list[str], list[str]]:
    """One simple command's arguments and its output redirect targets.

    Args:
        words: Shell words of one simple command.

    Returns:
        The words that are not redirects, and the targets of `>` and `>>`.
    """
    arguments, targets, previous = [], [], ""
    for word in words:
        if previous in SHELL_REDIRECTS:
            targets.append(word)
        elif word.startswith(">"):
            targets += [word.lstrip(">")] if word.lstrip(">") else []
        else:
            arguments.append(word)
        previous = word
    return arguments, targets


def command_words(arguments: list[str]) -> list[str]:
    """The command and its operands, past leading NAME=value assignments, wrappers and their options.

    Args:
        arguments: One simple command's arguments without redirects.

    Returns:
        The arguments from the wrapped command's name on.
    """
    index = 0
    while index < len(arguments) and (
        ENV_ASSIGNMENT.match(arguments[index])
        or Path(arguments[index]).name in COMMAND_WRAPPERS
        or arguments[index].startswith("-")
    ):
        index += 1
    return arguments[index:]


def segment_accesses(words: list[str]) -> list[tuple[str, str]]:
    """Redirect and tee targets and cp/mv/install destinations are writes; other operands are reads.

    Args:
        words: Shell words of one simple command.

    Returns:
        (READ or WRITE, word) for every redirect target and non-option operand.
    """
    arguments, targets = split_redirects(words)
    arguments = command_words(arguments)
    name = Path(arguments[0]).name if arguments else ""
    operands = [word for word in arguments[1:] if not word.startswith("-")]
    split = 0 if name == "tee" else len(operands) - 1 if name in COPY_COMMANDS else len(operands)
    return (
        [(WRITE, word) for word in targets]
        + [(READ, word) for word in operands[:split]]
        + [(WRITE, word) for word in operands[split:]]
    )


def shell_access(command: str, cwd: str, home: Path, store: Path) -> tuple[str, str] | None:
    """Classify the handoff a shell command names, preferring the first write.

    Unbalanced quoting falls back to splitting on whitespace.

    Args:
        command: The shell command line.
        cwd: The command's working directory, or empty when unknown.
        home: Home directory that `~` stands for.
        store: The handoff store.

    Returns:
        (READ or WRITE, resolved path) for a Markdown file in the store, or None when it names none.
    """
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    found = [
        (kind, path)
        for segment in command_segments(words)
        for kind, word in segment_accesses(segment)
        if word.endswith(".md") and (path := store_path([word], cwd, home, store)) is not None
    ]
    return next((access for access in found if access[0] == WRITE), found[0] if found else None)


@dataclass(frozen=True)
class Entry:
    """One handoff file as listed for a session.

    Attributes:
        path: The handoff file.
        mtime: Its modification time in epoch seconds.
        title: Its first `# ` heading, else the file stem.
        status: Its `Status:` value, "open" when absent.
        workspace: Its `Workspace:` value without a trailing slash, or empty.
        project: Its optional `Project:` header value without a trailing slash, or empty.
        goal: The first line under `## Goal`, at most 160 characters, or empty.
    """

    path: Path
    mtime: float
    title: str
    status: str
    workspace: str
    project: str
    goal: str


def read_entry(path: Path) -> Entry:
    """Read a handoff's title, status, workspace, project and goal from its first 30 lines.

    `Workspace:` counts only at the start of a line (after an optional bullet or numbered list
    marker and emphasis) or of a `·`-separated header field; `Project:` counts only at the start of
    a line or of a `·` field, without a list marker. Template prose that mentions either is ignored.

    Args:
        path: The handoff file.

    Returns:
        The entry; undecodable bytes are ignored.
    """
    title, status, workspace, project, goal = path.stem, "open", "", "", ""
    lines = path.read_text(errors="ignore").splitlines()[:30]
    for index, line in enumerate(lines):
        if line.startswith("# ") and title == path.stem:
            title = line[2:].strip()
        if match := re.search(r"\bstatus:\s*([^·]+)", line, re.IGNORECASE):
            status = match[1].strip()
        if match := WORKSPACE_FIELD.search(line):
            workspace = match[1].strip().rstrip("/")
        if match := PROJECT_FIELD.search(line):
            project = match[1].strip().rstrip("/")
        if line.strip().lower() == "## goal" and index + 1 < len(lines):
            goal = lines[index + 1].strip()[:160]
    return Entry(path, path.stat().st_mtime, title, status, workspace, project, goal)


def open_entries(directory: Path) -> list[Entry]:
    """Open handoffs, newest first, with one entry per file identity.

    Args:
        directory: The handoff store.

    Returns:
        Entries whose status does not start with "done"; unreadable stores and files are skipped.
    """
    try:
        paths = list(directory.glob("*.md"))
    except OSError:
        return []
    entries = []
    for path in paths:
        try:
            entry = read_entry(path)
        except OSError:
            continue
        if not entry.status.lower().startswith("done"):
            entries.append(entry)
    entries.sort(key=lambda entry: -entry.mtime)
    return dedupe(entries)


def identity(entry: Entry) -> str:
    """Return the key that identifies a handoff across renames.

    Args:
        entry: The handoff entry.

    Returns:
        Its identity suffix, else its resolved path, else its path as given.
    """
    match = IDENTITY_SUFFIX.search(entry.path.name)
    if match:
        return match[1]
    try:
        return str(entry.path.resolve())
    except OSError, RuntimeError:
        return str(entry.path)


def dedupe(entries: list[Entry]) -> list[Entry]:
    """Keep the first entry of each identity.

    Args:
        entries: Entries in priority order.

    Returns:
        The entries without later duplicates, order preserved.
    """
    seen, kept = set(), []
    for entry in entries:
        key = identity(entry)
        if key not in seen:
            seen.add(key)
            kept.append(entry)
    return kept


def project_root(cwd: str, home: Path) -> Path | None:
    """The git root containing cwd, unless it is the home or a scratch directory.

    Args:
        cwd: The session's working directory, or empty when unknown.
        home: Home directory that `~` stands for and whose scratch directories are excluded.

    Returns:
        The resolved project root, or None outside a project or when the path cannot be resolved.
    """
    if not cwd:
        return None
    try:
        start = expand_path(cwd, home).resolve()
        root = next((parent for parent in (start, *start.parents) if (parent / ".git").exists()), None)
        scratch = {(home / name).resolve() for name in SCRATCH_DIRS}
    except OSError, RuntimeError:
        return None
    return None if root is None or root in scratch else root


def workspace_rank(entry: Entry, roots: tuple[str, ...]) -> int:
    """Rank how closely a handoff's workspace or project matches the session's.

    Args:
        entry: The handoff entry.
        roots: The session's project root first, then its working directory.

    Returns:
        0 for the same workspace or a matching project, 1 for a parent or child workspace, 2 for
        another existing or unnamed workspace, 3 for a missing one.
    """
    workspace = entry.workspace
    if (workspace and workspace in roots) or project_matches(entry.project, roots):
        return 0
    if workspace and any(workspace.startswith(root + "/") or root.startswith(workspace + "/") for root in roots):
        return 1
    if not workspace or Path(workspace).exists():
        return 2
    return 3


def project_matches(project: str, roots: tuple[str, ...]) -> bool:
    """Tell whether a handoff's `Project:` value names the session's project.

    An absolute path matches a session root equal to it or inside it. A bare name (no `/`) matches
    only the final component of the session's project root, never its working directory or a part
    of a name. Other values, including relative paths and `~` paths, match nothing.

    Args:
        project: The handoff's project value, or empty.
        roots: The session's project root first, then its working directory.

    Returns:
        True when the project matches.
    """
    if project.startswith("/"):
        return any(root == project or root.startswith(project + "/") for root in roots)
    return bool(project) and "/" not in project and bool(roots) and Path(roots[0]).name == project


def ranked(entries: list[Entry], roots: tuple[str, ...]) -> list[tuple[int, Entry]]:
    """Same workspace or project first, then related, other, and missing workspaces; newest first within each.

    Args:
        entries: Open handoff entries.
        roots: The session's project root first, then its working directory.

    Returns:
        (rank, entry) pairs in listing order.
    """
    return sorted(
        ((workspace_rank(entry, roots), entry) for entry in entries), key=lambda pair: (pair[0], -pair[1].mtime)
    )


def entry_line(rank: int, entry: Entry, *, likely: bool) -> str:
    """Render one listing line.

    Args:
        rank: The entry's workspace rank.
        entry: The handoff entry.
        likely: Mark the entry as the likely match.

    Returns:
        A Markdown list item with title, path, local update time, workspace relation and goal.
    """
    updated = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.mtime))
    where = {0: ", this workspace", 1: ", related workspace", 3: ", workspace missing"}.get(rank, "")
    marker = " (likely match)" if likely else ""
    goal = f": {entry.goal}" if entry.goal else ""
    return f"- {display_title(entry.title)} — {entry.path} (updated {updated}{where}){marker}{goal}"


def display_title(title: str) -> str:
    """Bound a handoff title for display; the file itself is unchanged.

    Args:
        title: The handoff's title.

    Returns:
        The title, or its first MAX_TITLE_CHARS - 1 characters marked with "…" when longer.
    """
    return title if len(title) <= MAX_TITLE_CHARS else title[: MAX_TITLE_CHARS - 1].rstrip() + "…"


def listing_group(directory: Path, cwd: str, home: Path, limit: int) -> Group | None:
    """Rank open handoffs for a session; outside a project, point at the store instead.

    Entries keep complete paths and are ranked most relevant first; `limit` bounds the candidates,
    and the composer may keep fewer. The fallback names the store and how many were left out.

    Args:
        directory: The handoff store.
        cwd: The session's working directory, or empty when unknown.
        home: Home directory that `~` stands for.
        limit: Most entries offered; a negative limit offers none.

    Returns:
        The listing group, or None when no handoff is open.
    """
    entries = open_entries(directory)
    if not entries:
        return None
    root = project_root(cwd, home)
    if root is None:
        return Group(
            HANDOFF,
            f"Open handoffs from earlier chats are in {directory}; "
            "if this request continues one, search it by keyword.",
        )
    roots = tuple(dict.fromkeys((str(root), str(expand_path(cwd, home).resolve()))))
    order = ranked(entries, roots)
    offered = order[: max(limit, 0)]
    return Group(
        HANDOFF,
        f"Open handoffs in {directory} (most relevant first):",
        tuple(entry_line(rank, entry, likely=index == 0 and rank == 0) for index, (rank, entry) in enumerate(offered)),
        lambda omitted: f"{omitted} more in {directory}; search by keyword.",
        "If the request continues one of these, read it before anything else and confirm the match in "
        "one line; if two could match, ask which. Ignore the list for unrelated requests.",
        hidden=len(order) - len(offered),
    )
