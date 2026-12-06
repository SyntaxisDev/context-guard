"""Track native Copilot child activity and notify its parent once per silence period."""

import math
import time
from pathlib import Path

from adapters.copilot.tools import text
from core import compose, events, policy, state as state_mod, subagent_notes
from core.observation import PROMPT, TOOL, Observation

RUNTIME = "copilot"
TRACKED = "children"
START = "subagentStart"
STOP = "subagentStop"
ACTIVITY = ("userPromptSubmitted", "postToolUse")


def clock() -> float:
    """Read the native activity clock.

    Returns:
        Epoch seconds.
    """
    return time.time()


def tracked(adapter: dict) -> dict[str, dict]:
    """Read valid child records from adapter state, ignoring corrupted entries.

    Args:
        adapter: Parent adapter state.

    Returns:
        Children with genuine stored identities and valid activity times.
    """
    children = adapter.get(TRACKED)
    if not isinstance(children, dict):
        return {}
    return {
        agent: record
        for agent, record in children.items()
        if text(agent)
        and isinstance(record, dict)
        and type(record.get("active")) in (int, float)
        and math.isfinite(record["active"])
        and record["active"] >= 0
    }


def track(event: str, payload: dict, directory: Path) -> None:
    """Track observed lifecycle and child activity without counting parent tool activity.

    Args:
        event: Native hook event from argv.
        payload: Validated native input, with lifecycle identity recovered when needed.
        directory: Adapter state directory.
    """
    agent, parent = text(payload.get("agentId")), text(payload.get("parentAgentId"))
    if not agent or not parent or agent == parent or event not in (START, STOP, *ACTIVITY):
        return
    now = clock()
    if not math.isfinite(now) or now < 0:
        return
    with state_mod.session_state(directory, RUNTIME, parent) as state:
        adapter = state.setdefault("adapter", {})
        children = tracked(adapter)
        if event == STOP:
            children.pop(agent, None)
        elif event == START:
            children.setdefault(
                agent,
                {
                    "active": now,
                    "role": text(payload.get("agentType")),
                    "transcript": text(payload.get("transcriptPath")),
                },
            )
        elif agent in children:
            children[agent].update(active=now)
            children[agent].pop("warned", None)
        adapter[TRACKED] = children


def silence_key(agent: str, mark: float) -> str:
    """Name one child's silence period for once-only delivery.

    Args:
        agent: Native child identity.
        mark: The child's last activity time that began the period.

    Returns:
        The item key.
    """
    return f"silent:{agent}:{mark}"


def due(obs: Observation, state: dict, config: dict) -> dict[str, dict]:
    """Find children newly silent beyond the configured threshold, without changing state.

    Args:
        obs: Root or child observation.
        state: Locked parent session state.
        config: Loaded configuration with subagents.silence_minutes.

    Returns:
        Silence details by item key (agent, mark, role, minutes, note); empty for child
        observations and events other than prompts and tool results.
    """
    if obs.is_subagent or obs.event not in (PROMPT, TOOL):
        return {}
    threshold = config["subagents"]["silence_minutes"] * 60
    now, found = clock(), {}
    for agent, record in tracked(state.get("adapter", {})).items():
        mark = record["active"]
        if now - mark < threshold or record.get("warned") == mark:
            continue
        minutes, role = int(now - mark) // 60, text(record.get("role"))
        found[silence_key(agent, mark)] = {
            "agent": agent,
            "mark": mark,
            "role": role,
            "minutes": minutes,
            "note": subagent_notes.silent_note(role, agent, text(record.get("transcript")), minutes),
        }
    return found


def contribution(obs: Observation, state: dict, config: dict, directory: Path) -> policy.Contribution:
    """Offer each newly silent child's note as a once-only item.

    Delivering a note marks that child's period warned in state; the `subagent_silent` event is
    logged after the state commit, only for notes that were delivered.

    Args:
        obs: Root or child observation.
        state: Locked parent session state.
        config: Loaded configuration.
        directory: Adapter state directory holding the event log.

    Returns:
        The contribution; empty when no child is newly silent.
    """
    found = due(obs, state, config)
    if not found:
        return policy.Contribution()

    def mark(selected: frozenset[str], locked: dict) -> None:
        """Mark delivered periods warned.

        Args:
            selected: Keys of the delivered items.
            locked: Locked parent session state.
        """
        adapter = locked.setdefault("adapter", {})
        children = tracked(adapter)
        for key in selected & found.keys():
            children[found[key]["agent"]]["warned"] = found[key]["mark"]
        adapter[TRACKED] = children

    def settle(selected: frozenset[str]) -> None:
        """Log the delivered silence notices.

        Args:
            selected: Keys of the delivered items.
        """
        records = [
            events.record(
                "subagent_silent",
                obs,
                detail={key: found[name][key] for key in ("role", "agent", "minutes")},
            )
            for name in found
            if name in selected
        ]
        try:
            policy.log_events(config, directory, records)
        except OSError:
            return

    items = tuple(compose.Item(compose.RECOVERY, detail["note"], key=key) for key, detail in found.items())
    return policy.Contribution(items=items, mark=mark, settle=settle)
