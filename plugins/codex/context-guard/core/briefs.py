"""BRIEF store: one Markdown file per responsibility, grouped in a folder per project.

A BRIEF's filename is its identity: generated once, unique in the store and unchanged when the
title or the project changes, so a reference stays valid wherever the file is.
"""

import datetime as dt
import hashlib
import os
import re
import secrets
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from core.state import directory_lock

GENERAL = "general"
OPEN = "open"
CONCLUDED = "concluded"
STATES = (OPEN, CONCLUDED)
TITLE_PREFIX = "# "
FIELD = re.compile(r"(State|Project):[ \t]*(.*?)[ \t]*$")
HEAD_BYTES = 65536
ID_BYTES = 6
NAME = re.compile(rf"brief-[0-9a-f]{{{2 * ID_BYTES}}}")
CREATE_ATTEMPTS = 8
MAX_SLUG_CHARS = 40
MAX_TITLE_CHARS = 200
LEADING_BLANK_LINES = re.compile(r"\A(?:[ \t]*\r?\n)+")
MAX_LINE_CHARS = 240
OWNER_ONLY = 0o700
OTHERS = 0o077


class BriefError(ValueError):
    """A BRIEF request that cannot be carried out; nothing was changed."""


@dataclass(frozen=True)
class Brief:
    """What a BRIEF's opening lines and file say about it.

    Attributes:
        path: The file.
        title: Its title, or the filename without one.
        state: OPEN or CONCLUDED.
        projects: Main checkouts of the projects it names.
        summary: The opening paragraph on one line, or empty.
        modified: Last modification time, in seconds since the epoch.
    """

    path: Path
    title: str
    state: str
    projects: tuple[str, ...]
    summary: str
    modified: float


def folder_name(project: Path | None) -> str:
    """Name the store folder of a project's BRIEFs.

    Args:
        project: The project's main checkout, or None for work without a project.

    Returns:
        The directory's name with a short digest of its path, which keeps projects of the same name
        apart; GENERAL without a project.
    """
    if project is None:
        return GENERAL
    slug = re.sub(r"[^a-z0-9]+", "-", project.name.lower()).strip("-")[:MAX_SLUG_CHARS].strip("-") or "project"
    return f"{slug}-{hashlib.sha256(os.fsencode(project)).hexdigest()[:6]}"


def ensure_directory(path: Path) -> None:
    """Create a store directory that only its owner can use, tightening an existing one.

    Args:
        path: The store or one of its folders.
    """
    path.mkdir(mode=OWNER_ONLY, parents=True, exist_ok=True)
    if path.stat().st_mode & OTHERS:
        path.chmod(OWNER_ONLY)


def ensure_folder(store: Path, project: Path | None) -> Path:
    """Create the store and the folder of a project's BRIEFs.

    Args:
        store: The BRIEF store.
        project: The project's main checkout, or None for work without a project.

    Returns:
        The folder.

    Raises:
        BriefError: The folder is a symbolic link, which would lead outside the store.
    """
    folder = store / folder_name(project)
    if folder.is_symlink():
        msg = f"{folder} is a symbolic link; BRIEFs are kept only in real folders of the store"
        raise BriefError(msg)
    ensure_directory(store)
    ensure_directory(folder)
    return folder


def brief_files(store: Path) -> list[Path]:
    """List every BRIEF file: Markdown files in the store and its folders, without following links inside it.

    Args:
        store: The BRIEF store; it may be missing.

    Returns:
        The files, in no particular order.
    """
    return [
        path
        for pattern in ("*.md", "*/*.md")
        for path in store.glob(pattern)
        if path.is_file() and not path.is_symlink() and (path.parent == store or not path.parent.is_symlink())
    ]


def header_fields(lines: list[str]) -> tuple[int, int]:
    """Find the lines that may hold a BRIEF's State and Project fields.

    Args:
        lines: The file's lines.

    Returns:
        Start and end index: from after the title to the first other text.
    """
    start = next((index for index, line in enumerate(lines) if line.strip()), 0)
    start += bool(lines and lines[start].startswith(TITLE_PREFIX))
    end = start
    while end < len(lines) and (not lines[end].strip() or FIELD.match(lines[end].rstrip("\r\n"))):
        end += 1
    return start, end


def opening_paragraph(lines: list[str]) -> str:
    """Join the paragraph that opens the text after the fields.

    Args:
        lines: The lines after the fields.

    Returns:
        The paragraph on one line; empty when the text opens with a heading.
    """
    paragraph: list[str] = []
    for line in lines:
        if not line.strip() or line.startswith("#"):
            break
        paragraph.append(line.strip())
    return " ".join(paragraph)


def read_brief(path: Path) -> Brief:
    """Read a BRIEF's opening lines; missing or unknown fields take their defaults.

    An unreadable file propagates its OSError.

    Args:
        path: The file.

    Returns:
        The BRIEF.
    """
    with path.open("rb") as handle:
        lines = handle.read(HEAD_BYTES).decode("utf-8", errors="replace").splitlines()
        modified = os.fstat(handle.fileno()).st_mtime
    start, end = header_fields(lines)
    title = next((line.removeprefix(TITLE_PREFIX).strip() for line in lines[:start] if line.strip()), "")
    fields = [match.groups() for line in lines[start:end] if (match := FIELD.match(line))]
    states = [value.lower() for name, value in fields if name == "State"]
    projects = tuple(value for name, value in fields if name == "Project" and value)
    state = CONCLUDED if states and states[0].startswith(CONCLUDED) else OPEN
    return Brief(path, title or path.stem, state, projects, opening_paragraph(lines[end:]), modified)


def read_all(store: Path) -> list[Brief]:
    """Read every BRIEF in the store, skipping files that cannot be read.

    Args:
        store: The BRIEF store; it may be missing.

    Returns:
        The BRIEFs, most recently modified first.
    """
    found = []
    for path in brief_files(store):
        try:
            found.append(read_brief(path))
        except OSError:
            continue
    return sorted(found, key=lambda brief: brief.modified, reverse=True)


def belongs(brief: Brief, project: Path) -> bool:
    """Tell whether a BRIEF is part of a project's work.

    Args:
        brief: The BRIEF.
        project: The project's main checkout.

    Returns:
        True when it is in the project's folder or names the project.
    """
    return brief.path.parent.name == folder_name(project) or str(project) in brief.projects


def mentions(brief: Brief, words: Iterable[str]) -> bool:
    """Tell whether a BRIEF's filename and text contain every word, ignoring case.

    Args:
        brief: The BRIEF.
        words: The words to look for.

    Returns:
        True when all are present; False when the file cannot be read.
    """
    try:
        text = f"{brief.path.name}\n{brief.path.read_text(encoding='utf-8', errors='replace')}".casefold()
    except OSError:
        return False
    return all(word.casefold() in text for word in words)


def one_line(text: str, limit: int) -> str:
    """Fit text on one line of printable characters.

    Args:
        text: The text.
        limit: Maximum length.

    Returns:
        The text with whitespace collapsed, control characters dropped and any excess cut.
    """
    line = "".join(char for char in " ".join(text.split()) if char.isprintable())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def describe(brief: Brief) -> str:
    """Describe a BRIEF in a list.

    Args:
        brief: The BRIEF.

    Returns:
        Its title, state, date and projects, its path, and its summary when it has one.
    """
    changed = dt.datetime.fromtimestamp(brief.modified).astimezone().date().isoformat()
    details = ", ".join([brief.state, changed, *(Path(project).name for project in brief.projects)])
    lines = [
        f"- {one_line(brief.title, MAX_LINE_CHARS)} ({one_line(details, MAX_LINE_CHARS)})",
        f"  {brief.path}",
    ]
    if brief.summary:
        lines.append(f"  {one_line(brief.summary, MAX_LINE_CHARS)}")
    return "\n".join(lines)


def locate(store: Path, reference: str) -> Path:
    """Find the BRIEF a reference names, wherever in the store it is now.

    Args:
        store: The BRIEF store.
        reference: The filename, with or without `.md`, or any earlier path of the file.

    Returns:
        The file's current path.

    Raises:
        BriefError: No BRIEF, or more than one, has that filename.
    """
    name = Path(reference).name
    name = name if name.endswith(".md") else f"{name}.md"
    found = [path for path in brief_files(store) if path.name == name]
    if len(found) == 1:
        return found[0]
    if not found:
        msg = f"no BRIEF is named {name} in {store}"
        raise BriefError(msg)
    msg = f"more than one BRIEF is named {name}: {', '.join(map(str, sorted(found)))}"
    raise BriefError(msg)


def title_line(title: str) -> str:
    """Render a title as the BRIEF's first line.

    Args:
        title: The title.

    Returns:
        The line without a newline.

    Raises:
        BriefError: The title is empty, too long, or holds a line break or another control character.
    """
    text = title.strip()
    if len(text) > MAX_TITLE_CHARS:
        msg = f"a BRIEF title has at most {MAX_TITLE_CHARS} characters"
        raise BriefError(msg)
    if not text or not text.isprintable():
        msg = "a BRIEF title must be one line of text"
        raise BriefError(msg)
    return f"{TITLE_PREFIX}{text}"


def project_lines(projects: Iterable[Path]) -> list[str]:
    """Render the Project fields.

    Args:
        projects: Main checkouts of the projects.

    Returns:
        One line per project, without newlines.

    Raises:
        BriefError: A path cannot be written on one line.
    """
    lines = [f"Project: {project}" for project in projects]
    if not all(line.isprintable() for line in lines):
        msg = "a project path holds a control character"
        raise BriefError(msg)
    return lines


def new_text(title: str, projects: Iterable[Path], body: str) -> str:
    """Compose a new BRIEF.

    Args:
        title: The title.
        projects: Main checkouts of its projects.
        body: Markdown that follows the header, or empty.

    Returns:
        The file's text. An unusable title or project raises BriefError from its renderer.

    Raises:
        BriefError: The body repeats the title or a header field.
    """
    first = body.lstrip().split("\n", 1)[0].rstrip()
    if first.startswith(TITLE_PREFIX) or FIELD.match(first):
        msg = "the body must start after the header; the title, State and Project lines are added for you"
        raise BriefError(msg)
    header = [title_line(title), "", f"State: {OPEN}", *project_lines(projects)]
    text = "\n".join(header) + "\n"
    return f"{text}\n{LEADING_BLANK_LINES.sub('', body).rstrip()}\n" if body.strip() else text


def write_new(path: Path, text: str) -> None:
    """Write a file that must not exist yet, readable by its owner only.

    A file already there propagates FileExistsError and is left alone; a failed write leaves no file.

    Args:
        path: The file.
        text: Its text.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def create(store: Path, title: str, projects: tuple[Path, ...], body: str = "") -> Path:
    """Create a BRIEF under a new filename, never replacing a file.

    An unusable title, project, body or folder raises BriefError from its helper.

    Args:
        store: The BRIEF store; created when missing.
        title: The title.
        projects: Main checkouts of its projects; the first one's folder holds the file.
        body: Markdown that follows the header, or empty.

    Returns:
        The new file.

    Raises:
        BriefError: No unused filename was found.
    """
    text = new_text(title, projects, body)
    folder = ensure_folder(store, projects[0] if projects else None)
    with directory_lock(store):
        for _ in range(CREATE_ATTEMPTS):
            path = folder / f"brief-{secrets.token_hex(ID_BYTES)}.md"
            if any(existing.name == path.name for existing in brief_files(store)):
                continue
            try:
                write_new(path, text)
            except FileExistsError:
                continue
            return path
    msg = f"no unused BRIEF filename was found in {store}"
    raise BriefError(msg)


def split_lines(path: Path, content: bytes) -> list[str]:
    """Split a BRIEF's content into lines for an edit, keeping their endings.

    Args:
        path: The file, for the error message.
        content: Its content.

    Returns:
        The lines.

    Raises:
        BriefError: The file is not UTF-8 text, so rewriting it would damage it.
    """
    try:
        return content.decode().splitlines(keepends=True)
    except UnicodeDecodeError as error:
        msg = f"{path} is not UTF-8 text"
        raise BriefError(msg) from error


def replace_text(path: Path, before: bytes, text: str) -> None:
    """Replace a file's text atomically, keeping it readable by its owner only.

    An editor takes no lock, so a save between the last comparison and the replacement is still lost.

    Args:
        path: The file.
        before: The content the new text was made from.
        text: Its new text.

    Raises:
        BriefError: Someone saved the file in the meantime.
    """
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode())
        if path.read_bytes() != before:
            msg = f"{path} was changed at the same time; try again"
            raise BriefError(msg)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def rename(store: Path, reference: str, title: str) -> Path:
    """Change a BRIEF's title; its filename and the rest of its text stay the same.

    An unknown reference or unusable title raises BriefError from its helper.

    Args:
        store: The BRIEF store.
        reference: The BRIEF, as `locate` accepts it.
        title: The new title.

    Returns:
        The file.
    """
    line = title_line(title)
    with directory_lock(store):
        path = locate(store, reference)
        before = path.read_bytes()
        lines = split_lines(path, before)
        start, _ = header_fields(lines)
        first = next((index for index in range(start) if lines[index].startswith(TITLE_PREFIX)), None)
        if first is None:
            lines[:0] = [f"{line}\n", "\n"]
        else:
            ending = lines[first][len(lines[first].rstrip("\r\n")) :]
            lines[first] = line + ending
        replace_text(path, before, "".join(lines))
    return path


def with_projects(lines: list[str], projects: tuple[Path, ...]) -> list[str]:
    """Replace the Project fields of a BRIEF.

    Args:
        lines: The file's lines with their endings.
        projects: Main checkouts of its projects from now on.

    Returns:
        The new lines, with the Project fields after the State field.
    """
    start, end = header_fields(lines)
    newline = "\r\n" if any(line.endswith("\r\n") for line in lines[:end]) else "\n"
    kept = [line for line in lines[start:end] if not line.startswith("Project:")]
    kept = [line if line.endswith("\n") else line + newline for line in kept]
    state = next((index for index, line in enumerate(kept) if line.startswith("State:")), None)
    fields = [line + newline for line in project_lines(projects)]
    if state is None:
        fields = [newline, f"State: {OPEN}{newline}", *fields]
        state = -1
    before = [line if line.endswith("\n") else line + newline for line in lines[:start]]
    return [*before, *kept[: state + 1], *fields, *kept[state + 1 :], *lines[end:]]


def move(store: Path, reference: str, projects: tuple[Path, ...]) -> Path:
    """Give a BRIEF to other projects: its Project fields change and it moves to the first one's folder.

    The fields are written first, so an interrupted move leaves a BRIEF its new project still finds. An
    unknown reference or unusable folder raises BriefError from its helper.

    Args:
        store: The BRIEF store.
        reference: The BRIEF, as `locate` accepts it.
        projects: Main checkouts of its projects from now on; empty for work without a project.

    Returns:
        The file's new path; its filename is unchanged.

    Raises:
        BriefError: Something that is not a BRIEF, such as a link, has the filename in the new folder.
    """
    with directory_lock(store):
        path = locate(store, reference)
        target = ensure_folder(store, projects[0] if projects else None) / path.name
        if target != path and os.path.lexists(target):
            msg = f"{target} already exists"
            raise BriefError(msg)
        before = path.read_bytes()
        replace_text(path, before, "".join(with_projects(split_lines(path, before), projects)))
        return path.rename(target)
