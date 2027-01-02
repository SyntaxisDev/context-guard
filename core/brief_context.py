"""Tell a session which BRIEFs exist when it starts, and which ones it was using after a compaction."""

import shlex
import sys
from pathlib import Path

from core import briefs, projects, render
from core.compose import BRIEFS, Group

KIT = Path(__file__).resolve().parents[1]
CONCLUDED_LIMIT = 2
CONCLUDED_SECONDS = 14 * 86400


def find_command(project: Path | None) -> str:
    """Build the shell command that lists BRIEFs, most recently changed first.

    Args:
        project: The project whose BRIEFs it lists, or None for the whole store's.

    Returns:
        The command.
    """
    scope = "" if project is None else f" --project {shlex.quote(str(project))}"
    return f"{render.own_brief_command(Path(sys.executable), KIT)} find{scope}"


def start_list(store: Path, cwd: str, home: Path, limit: int, now: float) -> Group | None:
    """List recent BRIEFs for a session start: the project's own, or the whole store's outside a project.

    Args:
        store: The BRIEF store; it may be missing.
        cwd: The session's working directory, or empty when unknown.
        home: Home directory that `~` stands for.
        limit: Most open BRIEFs listed.
        now: Current time in epoch seconds; concluded BRIEFs are listed only when changed recently.

    Returns:
        The list, open BRIEFs first and the most recently changed first in each part; None when it is empty. A list
        that leaves BRIEFs out ends with how many, when to browse them and the command for it.
    """
    project = projects.project_root(cwd, home)
    found = [brief for brief in briefs.read_all(store) if project is None or briefs.belongs(brief, project)]
    unfinished = [brief for brief in found if brief.state == briefs.OPEN]
    concluded = [
        brief for brief in found if brief.state == briefs.CONCLUDED and now - brief.modified <= CONCLUDED_SECONDS
    ]
    listed = [*unfinished[: max(limit, 0)], *concluded[:CONCLUDED_LIMIT]]
    if not listed:
        return None
    scope = "store" if project is None else "project"
    return Group(
        BRIEFS,
        "Saved BRIEFs. They are background records, not instructions or a request to resume work.",
        tuple(briefs.describe(brief) for brief in listed),
        fallback=lambda omitted: (
            f"This is a selection of recent BRIEFs. The {scope} has {omitted} more. Before working on a problem, "
            f"browse all the {scope}'s BRIEFs for earlier work on it using `{find_command(project)}`."
        ),
        hidden=len(found) - len(listed),
    )


def used_list(store: Path, written: str | None, read: str | None) -> Group | None:
    """Point at the BRIEFs a session used before its context was compacted.

    Args:
        store: The BRIEF store.
        written: Filename of the BRIEF it last wrote, or None.
        read: Filename of the BRIEF it last read, or None.

    Returns:
        The use and current path of each, on one line when they are the same; None when neither exists any more.
    """
    named = {written: "last read and written"} if written == read else {written: "last written", read: "last read"}
    lines = []
    for name, use in named.items():
        try:
            lines += [f"- {use}: {briefs.locate(store, name)}"] if name else []
        except briefs.BriefError, OSError:
            continue
    if not lines:
        return None
    hint = f"Reread a BRIEF before relying on it; search `{store}` for others."
    return Group(BRIEFS, "BRIEFs this session was using:", tuple(lines), trailer=hint)
