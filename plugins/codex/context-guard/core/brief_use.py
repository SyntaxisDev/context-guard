"""Recognize which BRIEF a tool call used, from a file path or from the names in its text."""

import re
import time
from pathlib import Path

from core import briefs
from core.config import expand_path
from core.observation import READ, WRITE
from core.render import BRIEF_MODULE, BRIEF_SCRIPT

BRIEF_COMMANDS = (f"/{BRIEF_MODULE}", f"/{BRIEF_SCRIPT}")
PRINTED = re.compile(rf"^/.*/({briefs.NAME.pattern})\.md$", re.MULTILINE)
WRITE_SECONDS = 10


def stored_file(path: str | None, directory: Path, home: Path) -> Path | None:
    """Resolve a path that names a Markdown file in the BRIEF store or one of its folders.

    Args:
        path: Candidate path; `~` expands against `home`.
        directory: The BRIEF store.
        home: Home directory that `~` stands for.

    Returns:
        The resolved path when it is directly in the resolved store or one folder below, else None, also when it
        cannot be resolved.
    """
    if not path or not path.endswith(".md"):
        return None
    try:
        resolved, store = expand_path(path, home).resolve(), directory.resolve()
    except OSError, RuntimeError, ValueError:
        return None
    return resolved if store in (resolved.parent, resolved.parent.parent) else None


def text_access(text: str, output: str, store: Path) -> tuple[str, str] | None:
    """Find the BRIEF a finished shell command, patch or script used, by the generated names in its text.

    How the text uses a name is not analysed: a BRIEF changed in the last seconds counts as written, any other as
    read. A wrong guess only changes the label on a pointer.

    Args:
        text: The command, patch or script, in any quoting or encoding that leaves the names readable.
        output: What it printed; the `brief` command prints the path of a BRIEF it creates or shows on its own line.
        store: The BRIEF store.

    Returns:
        (write, path) for the last BRIEF just changed, else (read, path) for the last one named, else None.
    """
    names = briefs.NAME.findall(text)
    if any(command in text for command in BRIEF_COMMANDS):
        names += PRINTED.findall(output)
    read = None
    for name in dict.fromkeys(reversed(names)):
        try:
            path = briefs.locate(store, name)
            age = time.time() - path.stat().st_mtime
        except briefs.BriefError, OSError:
            continue
        if age < WRITE_SECONDS:
            return WRITE, str(path)
        read = read or (READ, str(path))
    return read
