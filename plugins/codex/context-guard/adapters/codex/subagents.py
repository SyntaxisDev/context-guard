"""Track child hook activity and deliver silence notes on the next root opportunity, when they fit whole."""

import time
from dataclasses import dataclass
from pathlib import Path

from core import events, policy, state as state_mod, subagent_notes
from core.compose import RECOVERY, Item
from core.observation import COMPACT, PROMPT, SESSION, TOOL, Observation

RUNTIME = "codex"
TRACKED = "children"
STOP = "SubagentStop"


def clock() -> float:
    """Read the child activity clock.

    Returns:
        Epoch seconds.
    """
    return time.time()


def tracked(adapter: dict) -> dict[str, dict]:
    """Filter corrupt tracking data before using it.

    Args:
        adapter: Stored adapter state.

    Returns:
        Valid child identities and activity records.
    """
    children = adapter.get(TRACKED)
    if not isinstance(children, dict):
        return {}
    return {
        agent: record
        for agent, record in children.items()
        if isinstance(agent, str)
        and agent
        and isinstance(record, dict)
        and state_mod.valid_field(record.get("active"), float)
    }


def track(event: str, payload: dict, obs: Observation, directory: Path, transcript: str | None) -> None:
    """Record genuine child activity under its reported parent, retiring completed children.

    Args:
        event: Native hook event.
        payload: Validated hook payload.
        obs: Observation retaining the child's ancestry and role.
        directory: Runtime state directory.
        transcript: Resolved child rollout, if available.
    """
    parent = payload.get("session_id")
    agent = payload.get("agent_id")
    if not agent or not parent or agent == parent:
        return
    now = clock()
    if not state_mod.valid_field(now, float):
        return
    with state_mod.session_state(directory, RUNTIME, parent) as state:
        adapter = state.setdefault("adapter", {})
        children = tracked(adapter)
        if event == STOP:
            children.pop(agent, None)
        else:
            children[agent] = {"active": now, "role": obs.role, "transcript": transcript}
        adapter[TRACKED] = children


def refresh(record: dict, now: float) -> None:
    """Rearm silence when the child's rollout changes, without counting parent activity.

    Args:
        record: Stored child activity, updated in place.
        now: Current epoch seconds.
    """
    transcript = record.get("transcript")
    if not isinstance(transcript, str) or not transcript or "\0" in transcript:
        return
    try:
        modified = Path(transcript).stat().st_mtime
    except OSError:
        return
    if record["active"] < modified <= now:
        record["active"] = modified
        record.pop("warned", None)


@dataclass(frozen=True)
class Due:
    """A newly silent child's note and what to record once the note is delivered.

    Attributes:
        item: The note as a once-only recovery item.
        agent: The child's agent id.
        mark: The inactivity mark the warning is for.
        record: The `subagent_silent` event to log after delivery.
    """

    item: Item
    agent: str
    mark: float
    record: dict


def silent_items(obs: Observation, state: dict, config: dict, now: float) -> list[Due]:
    """Refresh child activity in the locked state and word a note for each newly silent child.

    Only activity bookkeeping is written; warned marks wait for delivery.

    Args:
        obs: Root observation.
        state: Locked session state; child activity is refreshed in place.
        config: Loaded runtime configuration.
        now: Current epoch seconds.

    Returns:
        One entry per child silent past the threshold and not yet warned for its mark.
    """
    threshold = config["subagents"]["silence_minutes"] * 60
    adapter = state.setdefault("adapter", {})
    children = tracked(adapter)
    due = []
    for agent, record in children.items():
        refresh(record, now)
        mark = record["active"]
        if now - mark < threshold or record.get("warned") == mark:
            continue
        minutes = int(now - mark) // 60
        note = subagent_notes.silent_note(record.get("role"), agent, record.get("transcript"), minutes)
        detail = {"role": record.get("role"), "agent": agent, "minutes": minutes}
        item = Item(RECOVERY, note, key=f"silent:{agent}:{mark}")
        due.append(Due(item, agent, mark, events.record("subagent_silent", obs, detail=detail)))
    adapter[TRACKED] = children
    return due


def contribution(obs: Observation, state: dict, config: dict, directory: Path) -> policy.Contribution:
    """Contribute silence notes for the next root opportunity.

    A child is marked warned in the locked state only when its note was selected and delivered,
    and its `subagent_silent` event is logged then; an omitted note is offered again. A blocked
    prompt selects nothing, so its notes wait for the next delivering hook.

    Args:
        obs: Root or child observation.
        state: Locked session state.
        config: Loaded runtime configuration.
        directory: Runtime state directory, for the event log.

    Returns:
        The notes as recovery items with their marking and logging, or nothing when none are due.
    """
    now = clock()
    if obs.is_subagent or obs.event not in (PROMPT, TOOL, SESSION, COMPACT) or not state_mod.valid_field(now, float):
        return policy.Contribution()
    due = {entry.item.key: entry for entry in silent_items(obs, state, config, now)}
    if not due:
        return policy.Contribution()

    def mark(selected: frozenset[str], locked: dict) -> None:
        children = tracked(locked.get("adapter", {}))
        for key in selected & due.keys():
            children[due[key].agent]["warned"] = due[key].mark

    def settle(selected: frozenset[str]) -> None:
        policy.log_events(config, directory, [entry.record for key, entry in due.items() if key in selected])

    return policy.Contribution(items=tuple(entry.item for entry in due.values()), mark=mark, settle=settle)
