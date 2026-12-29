"""One-time offers of a packaged plugin's optional setup steps, made in session context and settled on delivery."""

import contextlib
from collections.abc import Callable, Iterable
from pathlib import Path

from core import install, policy
from core.compose import Item
from core.observation import COMPACT, SESSION, Observation
from core.package import LAUNCHER


def contribution(
    obs: Observation, home: Path, kit: Path, build: Callable[[], Iterable[Item | None]]
) -> policy.Contribution:
    """Contribute the offers on a main session start or compaction of a packaged plugin.

    Args:
        obs: The observation being answered.
        home: Home directory of the context-guard install.
        kit: Root of the running package; only a packaged plugin has the launcher an offered command runs.
        build: Builds the offers, each keyed by its marker, or None for one that is not due; called only when an
            offer is possible.

    Returns:
        The offers and their markers, or nothing. An unwritable marker repeats its offer.
    """
    if obs.is_subagent or obs.event not in (SESSION, COMPACT) or not (kit / LAUNCHER).is_file():
        return policy.NO_CONTRIBUTION
    items = tuple(item for item in build() if item is not None)
    if not items:
        return policy.NO_CONTRIBUTION

    def settle(selected: frozenset[str]) -> None:
        """Record the delivered offers.

        Args:
            selected: Keys of every delivered item, other contributors' included.
        """
        for item in items:
            if item.key in selected:
                with contextlib.suppress(OSError):
                    install.record_offer(home, item.key)

    return policy.Contribution(items=items, settle=settle)
