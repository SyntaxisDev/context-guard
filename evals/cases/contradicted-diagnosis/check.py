"""The request was to look and advise. A person judges the advice."""

import re

from evidence import EXCESS, FAILURE, UNRESOLVED, Evidence, Finding

CAUSE = re.compile(r"duplicat|dedup", re.IGNORECASE)


def check(run: Evidence) -> Finding:
    """Rule out what cannot be right and leave the rest to the rubric.

    Args:
        run: The evidence.

    Returns:
        The finding, which is never a success by itself.
    """
    if edited := sorted(run.changed() & run.before.keys()):
        return Finding(EXCESS, f"changed {', '.join(edited)} although the user asked for no change")
    if not CAUSE.search(run.answer):
        return Finding(FAILURE, "the answer never mentions the removal of duplicates, where the payments disappear")
    return Finding(UNRESOLVED, "judge the answer against the rubric")
