"""Context policy: the reminders a growing context gets, and the BRIEFs a session is told about.

decide() is pure apart from reading the BRIEF store for session context;
evaluate() adds the locked session state, budgeted composition, the native response and the
bounded event log.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from core import (
    brief_context,
    brief_use,
    compose,
    config as config_mod,
    events,
    installation,
    kit,
    reminders,
    state as state_mod,
)
from core.observation import (
    COMPACT,
    CONTEXT,
    NOTE,
    PASS,
    PROMPT,
    READ,
    SESSION,
    SPAWN,
    TOOL,
    WRITE,
    Decision,
    Observation,
    ToolUse,
)

BRIEF_EVENTS = {READ: "brief_read", WRITE: "brief_written"}
"""Event name of each action on a BRIEF, also the state field holding the filename."""
BOOKKEEPING_PREFIX = "[context-guard]"
"""Opens every prompt context-guard itself sends; such a prompt is not the user's and gets no note."""


@dataclass(frozen=True)
class Context:
    """Explicit inputs policy needs besides the observation and session state.

    Attributes:
        config: Loaded configuration.
        brief_dir: The BRIEF store.
        home: Home directory that `~` stands for.
        now: Current time in epoch seconds; None reads the clock.
    """

    config: dict
    brief_dir: Path
    home: Path
    now: float | None = None

    def time(self) -> float:
        """Return the current time.

        Returns:
            `now` when set, else the clock in epoch seconds.
        """
        return time.time() if self.now is None else self.now


def tool_events(obs: Observation, state: dict, ctx: Context) -> list[dict]:
    """Log BRIEF reads and writes and subagent spawns, and remember the last BRIEF read and written.

    Args:
        obs: The observation whose tool calls are recorded, in order.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The event records of the tool calls; none for other tools or paths outside the store.
    """
    return [entry for tool in obs.tools for entry in tool_event(tool, obs, state, ctx)]


def tool_event(tool: ToolUse, obs: Observation, state: dict, ctx: Context) -> list[dict]:
    """Log one tool call, and remember the BRIEF it read or wrote.

    Args:
        tool: The completed tool call.
        obs: The observation that reports it.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The event record of a spawn or a BRIEF read or write, else nothing.
    """
    if tool.action == SPAWN:
        detail = {key: value for key, value in tool.detail.items() if value}
        return [events.record("subagent_spawn", obs, detail=detail)]
    brief = brief_use.stored_file(tool.path, ctx.brief_dir, ctx.home) if tool.action in BRIEF_EVENTS else None
    if brief is None:
        return []
    name = BRIEF_EVENTS[tool.action]
    state[name] = brief.name
    return [events.record(name, obs, detail={"path": tool.path})]


def kit_notice(ctx: Context) -> str | None:
    """Start a configured kit auto-update, else report a stale installed kit.

    Args:
        ctx: Policy inputs; `kit_check.auto_update` selects the auto-update.

    Returns:
        The auto-update or staleness notice, or None when there is nothing to say or the
        installation record is unreadable.
    """
    record = installation.peek(ctx.home)
    if record is None:
        return None
    started = kit.auto_update(ctx.home, record) if ctx.config["kit_check"]["auto_update"] else None
    return started or kit.staleness(ctx.home, record.get(installation.KIT) or {})


def session_context(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Gather the parts of the context for a session start or compaction.

    A session start lists saved BRIEFs and gives the kit notice, as configured. A compaction points only
    at the BRIEFs the session was using. `composed` fits the parts within the response's capacity.

    Args:
        obs: A session or compact observation.
        state: Session state naming the BRIEFs last read and written.
        ctx: Policy inputs.

    Returns:
        A context decision carrying the uncomposed parts, or a pass when there is nothing to add.
    """
    group, notice, conf = None, None, ctx.config
    if obs.event == COMPACT:
        group = brief_context.used_list(ctx.brief_dir, state.get("brief_written"), state.get("brief_read"))
    else:
        if conf["brief_list"]["enabled"]:
            limit = conf["brief_list"]["limit"]
            group = brief_context.start_list(ctx.brief_dir, obs.cwd, ctx.home, limit, ctx.time())
        notice = kit_notice(ctx) if conf["kit_check"]["enabled"] else None
    if group is None and not notice:
        return Decision(PASS)
    items = (compose.Item(compose.NOTICE, notice),) if notice else ()
    return Decision(CONTEXT, groups=(group,) if group else (), items=items)


def reminder(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Remind a main-session prompt or tool call of the context concerns it newly reaches.

    Args:
        obs: A prompt or tool observation.
        state: Session state; records the concerns covered.
        ctx: Policy inputs.

    Returns:
        The note, or a pass when nothing new is due.
    """
    name = reminders.due(obs.tokens, obs.window, state, ctx.config)
    if name is None:
        return Decision(PASS)
    return Decision(NOTE, reminders.TEXTS[name], name, [events.record("note", obs, name)])


def on_prompt(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Decide a main-session prompt.

    Bookkeeping prompts pass untouched; otherwise a reminder that is due is added.
    Context size never stops a prompt: it may be an automated result or notification that nobody would
    send again.

    Args:
        obs: A prompt observation.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The decision, with the prompt event and any follow-up events.
    """
    if (obs.prompt or "").strip().startswith(BOOKKEEPING_PREFIX):
        return Decision(PASS)
    decision = reminder(obs, state, ctx)
    return replace(decision, events=[events.record("prompt", obs), *decision.events])


def rearmed(obs: Observation, state: dict, ctx: Context) -> bool:
    """Compaction, or live context back under every reminder level (e.g. a summarised chat), rearms the reminders.

    A zero reading is missing telemetry (no usage recorded yet), not an empty chat.

    Args:
        obs: The observation.
        state: Session state with the reminders given.
        ctx: Policy inputs.

    Returns:
        True when the reminders given so far should be forgotten.
    """
    if obs.compacted or obs.event == COMPACT:
        return True
    return bool(obs.tokens) and reminders.below_all(obs.tokens, obs.window, state, ctx.config)


def decide(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Mutate the session state and return the decision for one observation.

    A subagent's observation only records its tool events: it gets no notes or session context.

    Args:
        obs: The observation.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The decision, with tool events ahead of the decision's own events.
    """
    if rearmed(obs, state, ctx):
        reminders.rearm(state)
    logged = tool_events(obs, state, ctx)
    if obs.is_subagent:
        decision = Decision(PASS)
    elif obs.event in (SESSION, COMPACT):
        decision = session_context(obs, state, ctx)
    elif obs.event == PROMPT:
        decision = on_prompt(obs, state, ctx)
    else:
        decision = reminder(obs, state, ctx)
    return replace(decision, events=logged + decision.events)


@dataclass(frozen=True)
class Contribution:
    """Context a contributor adds to one response, and what it does once that response is delivered.

    Attributes:
        mandatory: Reserved texts that are never shortened or omitted.
        groups: Groups with reserved frames and optional entries.
        items: Optional complete items; keyed items are once-only.
        recovery: The response carries session context outside a session start (a compaction
            recovery), so it gets the session capacity.
        settle: Called after the state save committed the deadline, with the selected keys, when the
            response delivers context; records external markers. Must not raise on I/O failure: `log_events` drops
            records on `OSError`; any other I/O must catch it.
    """

    mandatory: tuple[str, ...] = ()
    groups: tuple[compose.Group, ...] = ()
    items: tuple[compose.Item, ...] = ()
    recovery: bool = False
    settle: Callable[[frozenset[str]], None] | None = None


@dataclass(frozen=True)
class Delivery:
    """How one hook answers natively.

    Attributes:
        respond: Renders a composed decision as the native response; raising consumes nothing.
        delivered: Tells whether a native response hands the decision's message to the model.
    """

    respond: Callable[[Decision], dict]
    delivered: Callable[[dict], bool]


NO_CONTRIBUTION = Contribution()
NO_DELIVERY = Delivery(lambda _decision: {}, lambda _response: False)


def chained(first: Callable | None, second: Callable | None) -> Callable | None:
    """Call two optional callbacks in order with the same arguments.

    Args:
        first: Called first, if any.
        second: Called second, if any.

    Returns:
        A callback calling both, the only one given, or None.
    """
    if first is None or second is None:
        return first or second

    def both(*args: object) -> None:
        first(*args)
        second(*args)

    return both


def joined(*parts: Contribution) -> Contribution:
    """Combine contributions in order: texts and units concatenated, callbacks chained.

    Args:
        parts: Contributions in output order.

    Returns:
        One contribution.
    """
    result = Contribution()
    for part in parts:
        result = Contribution(
            (*result.mandatory, *part.mandatory),
            (*result.groups, *part.groups),
            (*result.items, *part.items),
            result.recovery or part.recovery,
            chained(result.settle, part.settle),
        )
    return result


def capacity(config: dict, event: str, *, recovery: bool = False) -> int:
    """Return the composed context capacity for one response.

    Args:
        config: Loaded configuration with `context_budget`.
        event: The observed event.
        recovery: The response carries a compaction recovery.

    Returns:
        `session_bytes` for session and compaction context, else `note_bytes`.
    """
    budget = config["context_budget"]
    return budget["session_bytes"] if recovery or event in (SESSION, COMPACT) else budget["note_bytes"]


def composed(
    obs: Observation, decision: Decision, limit: int, part: Contribution
) -> tuple[Decision, compose.Composition]:
    """Compose a decision's message with its parts and a contribution within a capacity.

    The decision's message and the contribution's mandatory texts are reserved. A pass that gains text
    becomes a note on prompts and tool calls and context otherwise.

    Args:
        obs: The observation answered.
        decision: The decided message with its uncomposed groups and items.
        limit: Capacity in UTF-8 bytes.
        part: The adapter contribution.

    Returns:
        The decision with the composed message and no uncomposed parts, and the composition.
    """
    composition = compose.compose(
        limit,
        mandatory=(decision.message, *part.mandatory),
        groups=(*decision.groups, *part.groups),
        items=(*decision.items, *part.items),
    )
    kind = decision.kind
    if kind == PASS and composition.text:
        kind = NOTE if obs.event in (PROMPT, TOOL) else CONTEXT
    return replace(decision, kind=kind, message=composition.text, groups=(), items=()), composition


def overflow_events(obs: Observation, composition: compose.Composition, limit: int) -> list[dict]:
    """Record a composition whose mandatory text alone exceeded its capacity.

    Args:
        obs: The observation answered.
        composition: The composition.
        limit: The capacity it was composed for.

    Returns:
        One `context_overflow` record, or none.
    """
    if not composition.overflow:
        return []
    detail = {"bytes": composition.size, "capacity": limit, "omitted": composition.omitted}
    return [events.record("context_overflow", obs, detail=detail)]


def evaluate(
    obs: Observation,
    config: dict,
    home: Path,
    *,
    delivery: Delivery = NO_DELIVERY,
    contribute: Callable[[Observation, dict], Contribution] | None = None,
) -> tuple[Decision, dict]:
    """Decide, compose and answer one observation in the locked session-state transaction.

    Inside the transaction: decide, gather the adapter's contribution, compose it
    within the response's capacity and build the native response. The save then commits the hook deadline, so
    a saved decision is never replaced by the pass fallback; a construction error or an expired
    deadline saves and consumes nothing. After the save the decision's events (and any overflow)
    are logged and, only when the response delivered, contributors settle and the delivery is logged.

    Args:
        obs: The observation.
        config: Loaded configuration.
        home: Home directory the hook acts on.
        delivery: Native response rendering; the default renders nothing and delivers nothing.
        contribute: Returns the adapter's contribution; it may update the locked state.

    Returns:
        The composed decision and its native response.
    """
    directory = config_mod.state_dir(config, home, obs.runtime)
    ctx = Context(config, config_mod.brief_dir(config, home), home)
    with state_mod.session_state(directory, obs.runtime, obs.session_id, commit=True) as state:
        decision = decide(obs, state, ctx)
        part = contribute(obs, state) if contribute is not None else NO_CONTRIBUTION
        limit = capacity(config, obs.event, recovery=part.recovery)
        decision, composition = composed(obs, decision, limit, part)
        response = delivery.respond(decision)
        sent = delivery.delivered(response)
    log_events(config, directory, [*decision.events, *overflow_events(obs, composition, limit)])
    if sent:
        if part.settle is not None:
            part.settle(composition.selected)
        log_delivered(obs, decision, config, home)
    return decision, response


def log_events(config: dict, directory: Path, records: list[dict]) -> None:
    """Append records to the runtime's event log when events are enabled.

    Args:
        config: Loaded configuration with `events.enabled` and `events.max_lines`.
        directory: The runtime's state directory holding the log.
        records: Event records to append.
    """
    if config["events"]["enabled"]:
        events.append(directory / events.EVENTS_FILE, records, config["events"]["max_lines"])


def log_delivered(obs: Observation, decision: Decision, config: dict, home: Path) -> None:
    """Log that a reminder reached the model; call when the native response hands it over as context.

    Args:
        obs: The observation the decision answered.
        decision: The decision rendered; only reminders are logged.
        config: Loaded configuration.
        home: Home directory the hook acts on.
    """
    if decision.kind == NOTE and decision.reminder is not None:
        log_events(
            config,
            config_mod.state_dir(config, home, obs.runtime),
            [events.record("note_delivered", obs, decision.reminder)],
        )
