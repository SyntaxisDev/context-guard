"""Confirmed compaction recovery using native generation identities."""

from dataclasses import replace
from pathlib import Path

from core import config as config_mod, policy, state as state_mod
from core.observation import COMPACT, SESSION, Observation

RECOVERY = "compaction_recovery"
HEADER = "[context-guard] Recovery context after confirmed compaction. These are hook-provided handoff facts."


def lifecycle(native: str, payload: dict, config: dict, home: Path) -> bool:
    """Record compaction initiation or matching termination without evaluating warning policy.

    Args:
        native: Native hook name.
        payload: Validated hook payload.
        config: Loaded configuration.
        home: Explicit install home.

    Returns:
        Whether this hook is a compaction lifecycle event and has been handled.
    """
    if native not in ("preCompact", "stop") or payload.get("parent_tool_call_id"):
        return native == "preCompact"
    session = payload.get("conversation_id") or payload.get("session_id")
    generation = payload.get("generation_id")
    if not session or not generation:
        return native == "preCompact"
    directory = config_mod.state_dir(config, home, "grok-build")
    if native == "stop":
        path = directory / f"{state_mod.session_key('grok-build', session)}.json"
        existing = state_mod.read_json(path).get("adapter", {}).get(RECOVERY, {})
        if existing.get("pending") != generation:
            return False
    with state_mod.session_state(directory, "grok-build", session, commit=True) as state:
        adapter = state.setdefault("adapter", {})
        recovery = adapter.setdefault(RECOVERY, {})
        seen = recovery.setdefault("seen", [])
        if native == "preCompact":
            if generation not in seen:
                seen.append(generation)
                if not recovery.get("pending") and not recovery.get("ready"):
                    recovery["pending"] = generation
            return True
        if generation != recovery.get("pending"):
            return False
        recovery.pop("pending")
        if payload.get("status") == "completed" and payload.get("loop_count", 0) == 0:
            recovery["ready"] = generation
        return True


def contribution(obs: Observation, state: dict, config: dict, home: Path) -> policy.Contribution:
    """Offer a confirmed compaction's recovery facts to one main-session response.

    The caller decides that the response can carry model context. The recovery header is
    mandatory; the open handoff listing and pending reports follow as groups, except on a session
    start, whose own context already carries them. Grok Build's policy lives in its rule file, so none
    is injected. Consumption (and the rearm of warning tiers) happens in `mark`, only when the
    response delivers.

    Args:
        obs: Current main-session observation.
        state: Locked session state; read only here.
        config: Loaded configuration.
        home: Explicit install home.

    Returns:
        The recovery contribution, at session capacity, or an empty one when none is ready.
    """
    if not state.get("adapter", {}).get(RECOVERY, {}).get("ready"):
        return policy.NO_CONTRIBUTION
    ctx = policy.Context(config, config_mod.handoff_dir(config, home), home)
    groups = () if obs.event == SESSION else policy.session_context(replace(obs, event=COMPACT), ctx).groups
    return policy.Contribution(mandatory=(HEADER,), groups=groups, recovery=True, mark=consume)


def consume(_selected: frozenset[str], state: dict) -> None:
    """Retire the delivered recovery and rearm warning tiers.

    A held tier note is dropped because the rearmed tier supersedes it; a held untiered note (a
    runner report) stays for the next response that can carry it.

    Args:
        _selected: Selected item keys; the recovery header is mandatory, so they are not needed.
        state: Locked session state.
    """
    adapter = state.setdefault("adapter", {})
    adapter.get(RECOVERY, {}).pop("ready", None)
    for key in ("tier", "blocked_prompt"):
        state.pop(key, None)
    if isinstance(adapter.get("pending_tier"), str):
        for key in ("pending_note", "pending_tier"):
            adapter.pop(key, None)
