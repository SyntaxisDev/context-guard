"""Budgeted composition of one hook response's model context.

Pure and runtime-neutral. Mandatory text (an adapter prefix, policy text, required notes) and
each group's header, trailer and worst-case fallback are reserved; optional items and group
entries then fill the remaining capacity by priority, always whole. UTF-8 bytes are the only
budgeting unit: their count is at least the UTF-16 code units and Python characters every
runtime measures. Nothing is ever shortened, and nothing may be appended after composition.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

PENDING = 0
RECOVERY = 1
HANDOFF = 2
NOTICE = 3
POLICY_CEILING = 5000
RESERVE_BYTES = 1500
MIN_SESSION_BYTES = POLICY_CEILING + RESERVE_BYTES
MIN_NOTE_BYTES = 1000
SECTION_SEPARATOR = "\n\n"
LINE_SEPARATOR = "\n"


def size(text: str) -> int:
    """Measure text in the budgeting unit.

    Args:
        text: Text to measure; lone surrogates count as their UTF-8 encoding would.

    Returns:
        The UTF-8 byte length.
    """
    return len(text.encode("utf-8", "surrogatepass"))


def no_fallback(_omitted: int) -> str:
    """Render no fallback line.

    Args:
        _omitted: Number of omitted entries, unused.

    Returns:
        An empty string.
    """
    return ""


@dataclass(frozen=True)
class Item:
    """One complete optional unit of context.

    Attributes:
        priority: Lower values are filled first (PENDING, RECOVERY, HANDOFF, NOTICE).
        text: The complete text; it is emitted whole or not at all.
        key: Opaque once-only identity owned by the contributor; None when not once-only.
    """

    priority: int
    text: str
    key: str | None = None


@dataclass(frozen=True)
class Group:
    """A section whose frame is mandatory and whose ranked entries are optional.

    Rendered as lines: header, the kept entries (always a contiguous prefix), the fallback for
    the omitted count when that count is positive, then the trailer; empty lines are dropped.
    `fallback` must not get longer as its count falls, so reserving it for every entry is safe.

    Attributes:
        priority: Lower values are filled first.
        header: Mandatory first line(s).
        entries: Optional ranked entries, each complete.
        fallback: Renders the line naming how many entries were left out and where to find them.
        trailer: Mandatory closing line(s).
        hidden: Entries already left out before composition (for example by a configured limit);
            they are counted in the fallback but not in the composition's omitted count.
    """

    priority: int
    header: str
    entries: tuple[str, ...] = ()
    fallback: Callable[[int], str] = no_fallback
    trailer: str = ""
    hidden: int = 0

    def render(self, kept: int) -> str:
        """Render the group with its first `kept` entries.

        Args:
            kept: Number of leading entries to include.

        Returns:
            The group text.
        """
        omitted = len(self.entries) - kept + self.hidden
        lines = (self.header, *self.entries[:kept], self.fallback(omitted) if omitted > 0 else "", self.trailer)
        return LINE_SEPARATOR.join(line for line in lines if line)


@dataclass(frozen=True)
class Composition:
    """The composed context and what it carries.

    Attributes:
        text: The composed text.
        selected: Keys of the keyed items emitted in full.
        omitted: Optional items and group entries not emitted.
        overflow: Whether the mandatory text alone exceeded the capacity.
        size: UTF-8 byte length of `text`.
    """

    text: str = ""
    selected: frozenset[str] = field(default_factory=frozenset)
    omitted: int = 0
    overflow: bool = False
    size: int = 0


def ordered(groups: Sequence[Group], items: Sequence[Item]) -> list[Group | Item]:
    """Order optional sections by priority, groups before items at equal priority, otherwise stably.

    Args:
        groups: Contributed groups.
        items: Contributed items.

    Returns:
        The sections in output and filling order.
    """
    units: list[tuple[int, int, int, Group | Item]] = [
        (group.priority, 0, index, group) for index, group in enumerate(groups)
    ]
    units += [(item.priority, 1, index, item) for index, item in enumerate(items)]
    return [unit for *_, unit in sorted(units, key=lambda entry: entry[:3])]


def render(fixed: Sequence[str], units: Sequence[Group | Item], kept: dict[int, int], chosen: set[int]) -> str:
    """Join the fixed sections, every group frame and the chosen items.

    Args:
        fixed: Prefix and mandatory texts, in order.
        units: Optional sections in output order.
        kept: Kept entry count per group position in `units`.
        chosen: Positions in `units` of the items to include.

    Returns:
        The non-empty sections joined by a blank line.
    """
    sections = list(fixed)
    for index, unit in enumerate(units):
        if isinstance(unit, Group):
            sections.append(unit.render(kept[index]))
        elif index in chosen:
            sections.append(unit.text)
    return SECTION_SEPARATOR.join(section for section in sections if section)


def compose(
    capacity: int,
    *,
    prefix: str = "",
    mandatory: Sequence[str] = (),
    groups: Sequence[Group] = (),
    items: Sequence[Item] = (),
) -> Composition:
    """Compose one response's context within a byte capacity.

    Output order is the prefix, the mandatory texts in order, then groups and items by priority.
    When the reserved text (prefix, mandatory texts and every group frame with its worst-case
    fallback) exceeds the capacity it is emitted complete with no optional unit, and the result
    is marked as overflow. Otherwise each item is added only if it fits whole (a skipped item does
    not stop lower priorities) and each group keeps the longest prefix of entries that fits.

    Args:
        capacity: Most UTF-8 bytes the text may take unless the reserved text alone is larger.
        prefix: Reserved text that always comes first.
        mandatory: Reserved texts that are never shortened or omitted.
        groups: Groups with reserved frames and optional entries.
        items: Optional complete items.

    Returns:
        The composition.
    """
    fixed = [prefix, *mandatory]
    units = ordered(groups, items)
    kept = {index: 0 for index, unit in enumerate(units) if isinstance(unit, Group)}
    chosen: set[int] = set()
    total = sum(len(unit.entries) if isinstance(unit, Group) else 1 for unit in units)
    text = render(fixed, units, kept, chosen)
    if size(text) > capacity:
        return Composition(text, frozenset(), total, overflow=True, size=size(text))
    for index, unit in enumerate(units):
        if isinstance(unit, Item):
            chosen.add(index)
            candidate = render(fixed, units, kept, chosen)
            if size(candidate) > capacity:
                chosen.discard(index)
            else:
                text = candidate
            continue
        best = 0
        for count in range(1, len(unit.entries) + 1):
            kept[index] = count
            candidate = render(fixed, units, kept, chosen)
            if size(candidate) <= capacity:
                best, text = count, candidate
        kept[index] = best
    selected = frozenset(
        unit.key for index, unit in enumerate(units) if index in chosen and isinstance(unit, Item) and unit.key
    )
    emitted = len(chosen) + sum(kept.values())
    return Composition(text, selected, total - emitted, overflow=False, size=size(text))
