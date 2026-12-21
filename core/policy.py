"""Context policy: dynamic tiers, once-per-tier notes, resend pass, leaf mode and refreshes.

decide() is pure apart from reading the handoff store for session listings;
evaluate() adds the locked session state, budgeted composition, the native response and the
bounded event log.
"""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from core import compose, config as config_mod, events, handoffs, installation, kit, render, state as state_mod
from core.observation import (
    BLOCK,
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
)

TIERS = ("note", "firm", "block")
RANK = {None: 0, "note": 1, "firm": 2, "block": 3}
BUDGET_MESSAGE = (
    "[context-guard] Your live context is ~{tokens}k tokens, past your ~{budget}k subagent budget. "
    "Checkpoint now: write what is done, what is left and any processes or files you started to "
    "your progress file. If you have produced nothing yet (no edit, no finding), keep working "
    "until you have. Once you have, report what is done and what is left, and say explicitly if "
    "the remaining work cannot be split into smaller tasks. Then stop, unless finishing is only "
    "a few steps away."
)
NO_FALSE_CLAIM = "Never say the handoff is updated unless you wrote it in this turn."
SAVED_TARGET = "the handoff file {path} (keep this saved path; never start a second file for this task)"
FIRST_SAVE_TARGET = (
    "a new handoff file {directory}/<task-slug>-{suffix}.md, where <task-slug> is 3–6 lowercase hyphenated words "
    "you choose to describe the task, not words copied from the opening prompt; keep this directory and the "
    "suffix {suffix} exactly, use {fallback} if the subject is unclear, and reuse the saved path afterwards"
)


@dataclass(frozen=True)
class Thresholds:
    """Token levels at which each context tier fires.

    Attributes:
        note: Tokens for the advisory note.
        firm: Tokens for the firm note.
        block: Tokens at which prompts are blocked.
    """

    note: int
    firm: int
    block: int

    def reached(self, tokens: int | None) -> str | None:
        """Return the highest tier a token reading has reached.

        Args:
            tokens: Estimated live context tokens, or None when unknown.

        Returns:
            The tier name, or None below every tier or without a reading.
        """
        if tokens is None:
            return None
        return next((tier for tier in reversed(TIERS) if tokens >= getattr(self, tier)), None)


@dataclass(frozen=True)
class Context:
    """Explicit inputs policy needs besides the observation and session state.

    Attributes:
        config: Loaded configuration.
        handoff_dir: The handoff store.
        home: Home directory that `~` stands for.
        policy_text: Policy text for session and compaction context.
        now: Current time in epoch seconds; None reads the clock.
        content: Shipped content directory holding roles.json.
    """

    config: dict
    handoff_dir: Path
    home: Path
    policy_text: str = ""
    now: float | None = None
    content: Path = render.CONTENT_DIR

    def time(self) -> float:
        """Return the current time.

        Returns:
            `now` when set, else the clock in epoch seconds.
        """
        return time.time() if self.now is None else self.now


def thresholds(config: dict, window: int | None) -> Thresholds:
    """Each tier is the lower of its window fraction and absolute cap; caps alone without a window.

    Args:
        config: Loaded configuration with `thresholds.<tier>_fraction` and `thresholds.<tier>_cap`.
        window: The model's context window in tokens, or None when unknown.

    Returns:
        The token level of every tier.
    """
    conf = config["thresholds"]

    def level(tier: str) -> int:
        """Return one tier's token level.

        Args:
            tier: Tier name.

        Returns:
            The cap, lowered to the window fraction when the window is known.
        """
        cap = conf[f"{tier}_cap"]
        return cap if window is None else min(int(conf[f"{tier}_fraction"] * window), cap)

    return Thresholds(*(level(tier) for tier in TIERS))


def k(tokens: int) -> int:
    """Convert tokens to whole thousands.

    Args:
        tokens: Token count.

    Returns:
        `tokens` divided by 1000, rounded down.
    """
    return tokens // 1000


def handoff_target(path: str, *, first_save: bool) -> str:
    """Describe where the handoff goes: the saved file, or the first-save naming rule for a new one.

    Args:
        path: The session's saved or neutral provisional handoff path.
        first_save: Whether `path` is the unsaved neutral provisional path.

    Returns:
        For a first save, the `<task-slug>-<suffix>.md` pattern in the path's directory with the neutral
        fallback name; otherwise the saved path with the reuse rule.
    """
    match = handoffs.IDENTITY_SUFFIX.search(path)
    if not first_save or match is None:
        return SAVED_TARGET.format(path=path)
    suffix = match[1]
    fallback = f"{handoffs.NEUTRAL_STEM}-{suffix}.md"
    return FIRST_SAVE_TARGET.format(directory=Path(path).parent, suffix=suffix, fallback=fallback)


def note_message(tier: str, tokens: int, limits: Thresholds, window: int | None, target: str) -> str:
    """Render the context note for the note or firm tier.

    Args:
        tier: "note" for the advisory note; any other tier renders the firm note.
        tokens: Estimated live context tokens.
        limits: The session's tier levels; the firm note names the block level.
        window: The model's context window in tokens, or None when unknown.
        target: Where to write the handoff, from `handoff_target`.

    Returns:
        The note for the model.
    """
    size = f"~{k(tokens)}k tokens" + (f" of a {k(window)}k window" if window else "")
    if tier == "note":
        return (
            f"Context check: estimated live context {size}. Write {target}, in this same turn "
            f"with a file-writing tool (handoff skill), then answer the user as if this note were not there: "
            f"do not mention the handoff or its path. {NO_FALSE_CLAIM}"
        )
    return (
        f"Context check: estimated live context {size}; the chat blocks at ~{k(limits.block)}k. Write "
        f"{target}, now, in this same turn, with a file-writing tool (handoff skill), then answer "
        "the user and end with one short line suggesting a fresh chat, which picks the handoff up by itself; "
        f"do not name the path. {NO_FALSE_CLAIM} Chat length is never a reason to abandon the task."
    )


def block_message(tokens: int, limits: Thresholds, window: int | None) -> str:
    """Render the message shown to the user when a prompt is blocked.

    Args:
        tokens: Estimated live context tokens.
        limits: The session's tier levels; used when the window is unknown.
        window: The model's context window in tokens, or None when unknown.

    Returns:
        The block message.
    """
    limit = f"the {k(window)}k context window" if window else f"the {k(limits.block)}k context limit"
    return (
        f"Context check: this chat is at ~{k(tokens)}k tokens, close to {limit}. "
        "Send the same message again to continue here, or start a fresh chat: it picks up the saved handoff."
    )


def refresh_message(target: str, tokens: int, *, unwritten: bool = False) -> str:
    """Render the bookkeeping follow-up that asks the model to write or update the handoff.

    Args:
        target: Where to write the handoff, from `handoff_target`.
        tokens: Estimated live context tokens.
        unwritten: Say that this turn's note or handoff request got no write.

    Returns:
        The follow-up message, starting with the bookkeeping prefix.
    """
    lead = "The handoff was not written this turn. " if unwritten else ""
    return (
        f"[context-guard] Estimated context ~{k(tokens)}k tokens. {lead}Write {target}, with a file-writing "
        f"tool, using the handoff skill. {NO_FALSE_CLAIM} Write from what is already in context. Do not "
        "re-read files or re-run checks for this. Keep it under ~40 lines, record the exact Workspace, and "
        "then end without reply text. This is a bookkeeping continuation, not a new task."
    )


def session_target(obs: Observation, state: dict, ctx: Context) -> str:
    """Resolve the session's handoff path, remember it in the state and describe where to write.

    Args:
        obs: The observation; its runtime and session id form the identity.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The handoff target from `handoff_target`.
    """
    identity = obs.runtime + "\0" + obs.session_id
    path = handoffs.session_handoff_path(state, identity, ctx.handoff_dir)
    return handoff_target(path, first_save=handoffs.awaiting_first_save(path, identity, ctx.handoff_dir))


def tool_events(obs: Observation, state: dict, ctx: Context) -> list[dict]:
    """Log handoff reads/writes and subagent spawns; any write into the store is a fresh handoff.

    A write records the handoff path, its turn and the acknowledged token count in the state.

    Args:
        obs: A tool observation.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The event records for this tool call; empty for other tools or paths outside the store.
    """
    tool = obs.tool
    if tool is None:
        return []
    if tool.action == SPAWN:
        detail = {key: tool.detail.get(key) for key in ("role", "tier", "model", "effort")}
        return [events.record("subagent_spawn", obs, detail=detail)]
    if tool.action not in (READ, WRITE) or not handoffs.in_store(tool.path, ctx.handoff_dir, ctx.home):
        return []
    if tool.action == READ:
        return [events.record("handoff_read", obs, detail={"path": tool.path})]
    state.update(
        handoff_path=str(config_mod.expand_path(tool.path, ctx.home)),
        handoff_turn=state.get("turn", 0),
    )
    state.pop("handoff_requested_at", None)
    requested = state.pop("pending_handoff_tokens", None)
    acknowledged = obs.tokens or requested
    if acknowledged is not None:
        state["handoff_at"] = acknowledged
    return [events.record("handoff_written", obs, detail={"path": tool.path})]


def role_budget(config: dict, role: str | None, content: Path) -> int:
    """A role's optional roles.json `budget_tokens`, else `subagent_budget.tokens`.

    Args:
        config: Loaded configuration with `subagent_budget.tokens`.
        role: The subagent's role, or None.
        content: Shipped content directory holding roles.json.

    Returns:
        The role's positive budget, or the configured default when it has none or roles are unreadable.
    """
    fallback = config["subagent_budget"]["tokens"]
    if not role:
        return fallback
    try:
        spec = render.read_roles_file(content)["roles"].get(role)
    except render.RenderError:
        return fallback
    value = spec.get("budget_tokens") if isinstance(spec, dict) else None
    return value if type(value) is int and value > 0 else fallback


def leaf(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Subagents only ever get the one advisory budget message.

    Args:
        obs: A subagent observation.
        state: Session state; records that the budget message was sent.
        ctx: Policy inputs.

    Returns:
        A note with the budget message the first time a prompt or tool reading reaches the budget,
        else a pass.
    """
    if (
        obs.event not in (PROMPT, TOOL)
        or not ctx.config["subagent_budget"]["enabled"]
        or obs.tokens is None
        or state.get("budget_sent")
    ):
        return Decision(PASS)
    budget = role_budget(ctx.config, obs.role, ctx.content)
    if obs.tokens < budget:
        return Decision(PASS)
    state["budget_sent"] = True
    return Decision(
        NOTE,
        BUDGET_MESSAGE.format(tokens=k(obs.tokens), budget=k(budget)),
        events=[events.record("subagent_budget", obs, detail={"role": obs.role, "budget": budget})],
    )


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


def session_context(obs: Observation, ctx: Context) -> Decision:
    """Gather the parts of the context for a session start or compaction.

    The policy text is the mandatory message; pending runner reports for the workspace and the open
    handoff listing are groups and, on session start, the kit notice is an item, as configured. The
    parts are composed within the response's capacity by `composed`.

    Args:
        obs: A session or compact observation.
        ctx: Policy inputs.

    Returns:
        A context decision carrying the uncomposed parts, or a pass when there is nothing to add.
    """
    groups = [handoffs.pending_group([obs.cwd] if obs.cwd else [], ctx.handoff_dir)]
    if ctx.config["handoff_list"]["enabled"]:
        groups.append(handoffs.listing_group(ctx.handoff_dir, obs.cwd, ctx.home, ctx.config["handoff_list"]["limit"]))
    notice = kit_notice(ctx) if obs.event == SESSION and ctx.config["kit_check"]["enabled"] else None
    present = tuple(group for group in groups if group is not None)
    items = (compose.Item(compose.NOTICE, notice),) if notice else ()
    text = ctx.policy_text.strip()
    if not (text or present or items):
        return Decision(PASS)
    return Decision(CONTEXT, text, groups=present, items=items)


def prompt_digest(prompt: str) -> str:
    """Digest a prompt so a resend can be recognised without storing its text.

    Args:
        prompt: Prompt text; surrounding whitespace is ignored.

    Returns:
        The SHA-256 hex digest.
    """
    return hashlib.sha256(prompt.strip().encode("utf-8", "surrogatepass")).hexdigest()


def fire_tier(obs: Observation, state: dict, ctx: Context, tier: str, limits: Thresholds) -> Decision:
    """Record a newly reached tier and return its note or block.

    Args:
        obs: The observation with a token reading.
        state: Session state; records the tier and the blocked prompt or the turn the note asked.
        ctx: Policy inputs.
        tier: The tier reached.
        limits: The session's tier levels.

    Returns:
        A block decision for the block tier, else a note asking for the handoff.
    """
    state["tier"] = tier
    if tier == "block":
        state["blocked_prompt"] = prompt_digest(obs.prompt or "")
        message = block_message(obs.tokens, limits, obs.window)
        return Decision(BLOCK, message, tier, [events.record("block", obs, tier)])
    state["asked_turn"] = state.get("turn", 0)
    message = note_message(tier, obs.tokens, limits, obs.window, session_target(obs, state, ctx))
    return Decision(NOTE, message, tier, [events.record("note", obs, tier)])


def on_prompt(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Decide a main-session prompt.

    Bookkeeping prompts pass untouched; a resend of the blocked prompt and an explicit handoff request
    pass; otherwise a tier above the one already fired fires. A subagent hand-back never blocks: the
    block tier fires as firm, as for tool calls.

    Args:
        obs: A prompt observation.
        state: Session state; advances the turn.
        ctx: Policy inputs.

    Returns:
        The decision, with the prompt event and any follow-up events.
    """
    prompt = (obs.prompt or "").strip()
    if prompt.startswith(handoffs.BOOKKEEPING_PREFIX):
        return Decision(PASS)
    state["turn"] = state.get("turn", 0) + 1
    logged = [events.record("prompt", obs)]
    blocked = state.pop("blocked_prompt", None)
    if blocked is not None and blocked == prompt_digest(prompt):
        return Decision(PASS, events=[*logged, events.record("resend", obs, state.get("tier"))])
    if handoffs.HANDOFF_REQUEST.search(prompt):
        state["asked_turn"] = state["turn"]
        return Decision(
            PASS,
            events=[*logged, events.record("handoff_requested", obs, detail={"source": "user"})],
        )
    limits = thresholds(ctx.config, obs.window)
    tier = limits.reached(obs.tokens)
    if tier == "block" and handoffs.SUBAGENT_RESULT.match(prompt):
        tier = "firm"
    if RANK[tier] <= RANK[state.get("tier")]:
        return Decision(PASS, events=logged)
    decision = fire_tier(obs, state, ctx, tier, limits)
    return Decision(decision.kind, decision.message, decision.tier, logged + decision.events)


def on_tool(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Decide a main-session tool call; tool calls never block, so the block tier fires as firm.

    Args:
        obs: A tool observation.
        state: Session state.
        ctx: Policy inputs.

    Returns:
        A note when a tier above the one already fired is reached, else a pass.
    """
    limits = thresholds(ctx.config, obs.window)
    tier = limits.reached(obs.tokens)
    tier = "firm" if tier == "block" else tier
    if RANK[tier] <= RANK[state.get("tier")]:
        return Decision(PASS)
    return fire_tier(obs, state, ctx, tier, limits)


def refresh_due(tokens: int, state: dict, ctx: Context) -> bool:
    """Tell whether context has grown enough, for long enough, to ask for a handoff refresh.

    Due after `refresh_tokens` of growth since the last handoff write or refresh request, and
    `min_seconds` since that request; a reading below the baseline (compaction) restarts the count.

    Args:
        tokens: Estimated live context tokens.
        state: Session state.
        ctx: Policy inputs with `handoff_refresh` settings.

    Returns:
        True when a refresh is due.
    """
    conf = ctx.config["handoff_refresh"]
    baseline = max(state.get("handoff_at", 0), state.get("pending_handoff_tokens", 0))
    if tokens < baseline:
        baseline = 0
    return (
        tokens - baseline >= conf["refresh_tokens"]
        and ctx.time() - state.get("handoff_requested_at", 0) >= conf["min_seconds"]
    )


def request_refresh(obs: Observation, state: dict, ctx: Context, *, unwritten: bool) -> Decision:
    """Ask for a handoff refresh and record the request in the state.

    Args:
        obs: A stop observation with a token reading.
        state: Session state; records the requested tokens, time and turn.
        ctx: Policy inputs.
        unwritten: The request follows a note or handoff request that got no write this turn.

    Returns:
        A context decision carrying the bookkeeping follow-up.
    """
    target = session_target(obs, state, ctx)
    state.update(
        pending_handoff_tokens=obs.tokens,
        handoff_requested_at=ctx.time(),
        refresh_turn=state.get("turn", 0),
    )
    source = "unwritten" if unwritten else "refresh"
    return Decision(
        CONTEXT,
        refresh_message(target, obs.tokens, unwritten=unwritten),
        events=[events.record("handoff_requested", obs, detail={"source": source})],
    )


def on_stop(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Decide the end of a main-session turn: at most one handoff refresh per turn.

    None in a turn that wrote the handoff; at once when this turn's note or handoff request got no
    write, otherwise when `refresh_due`. Nothing below the note tier or when refreshes are disabled.

    Args:
        obs: A stop observation.
        state: Session state.
        ctx: Policy inputs.

    Returns:
        A refresh request, or a pass.
    """
    conf, tokens, turn = ctx.config["handoff_refresh"], obs.tokens, state.get("turn", 0)
    if not conf["enabled"] or tokens is None or tokens < thresholds(ctx.config, obs.window).note:
        return Decision(PASS)
    if turn in (state.get("handoff_turn"), state.get("refresh_turn")):
        return Decision(PASS)
    if state.get("asked_turn") == turn:
        return request_refresh(obs, state, ctx, unwritten=True)
    if not refresh_due(tokens, state, ctx):
        return Decision(PASS)
    return request_refresh(obs, state, ctx, unwritten=False)


def rearmed(obs: Observation, state: dict, ctx: Context) -> bool:
    """Compaction, or live context back under the first tier (e.g. a summarised chat), resets fired tiers.

    A zero reading is missing telemetry (no usage recorded yet), not an empty chat.
    Adapters requiring explicit completion evidence disable usage-based rearming.

    Args:
        obs: The observation.
        state: Session state.
        ctx: Policy inputs.

    Returns:
        True when fired tiers should be cleared.
    """
    if obs.compacted or obs.event == COMPACT:
        return True
    return (
        obs.rearm_on_usage
        and bool(obs.tokens)
        and "tier" in state
        and obs.tokens < thresholds(ctx.config, obs.window).note
    )


def decide(obs: Observation, state: dict, ctx: Context) -> Decision:
    """Mutate the session state and return the decision for one observation.

    Args:
        obs: The observation.
        state: Session state, updated in place.
        ctx: Policy inputs.

    Returns:
        The decision, with tool events ahead of the decision's own events.
    """
    if rearmed(obs, state, ctx):
        state.pop("tier", None)
        state.pop("blocked_prompt", None)
    logged = tool_events(obs, state, ctx) if obs.event == TOOL else []
    if obs.is_subagent:
        decision = leaf(obs, state, ctx)
    elif obs.event in (SESSION, COMPACT):
        decision = session_context(obs, ctx)
    elif obs.event == PROMPT:
        decision = on_prompt(obs, state, ctx)
    elif obs.event == TOOL:
        decision = on_tool(obs, state, ctx)
    else:
        decision = on_stop(obs, state, ctx)
    return replace(decision, events=logged + decision.events)


@dataclass(frozen=True)
class Contribution:
    """Context a contributor adds to one response, and what it does once that response is delivered.

    Attributes:
        prefix: Reserved text that comes first (for example an adapter's first line).
        mandatory: Reserved texts that are never shortened or omitted.
        groups: Groups with reserved frames and optional entries.
        items: Optional complete items; keyed items are once-only.
        recovery: The response carries session context outside a session start (a compaction
            recovery), so it gets the session capacity.
        mark: Called inside the session-state transaction with the selected keys once the response
            is built and delivers context; records in-state markers. Must not do I/O of its own.
        settle: Called after the state save committed the deadline, with the selected keys, when the
            response delivers context; records external markers. Must not raise on I/O failure: `log_events` drops
            records on `OSError`; any other I/O must catch it.
    """

    prefix: str = ""
    mandatory: tuple[str, ...] = ()
    groups: tuple[compose.Group, ...] = ()
    items: tuple[compose.Item, ...] = ()
    recovery: bool = False
    mark: Callable[[frozenset[str], dict], None] | None = None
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

    A response carries one pending-reports group: the first in order wins, so a routed group
    precedes an adapter's for the same reports.

    Args:
        parts: Contributions in output order.

    Returns:
        One contribution.
    """
    result = Contribution()
    for part in parts:
        if any(group.priority == compose.PENDING for group in result.groups):
            part = replace(part, groups=tuple(g for g in part.groups if g.priority != compose.PENDING))  # noqa: PLW2901
        result = Contribution(
            compose.SECTION_SEPARATOR.join(text for text in (result.prefix, part.prefix) if text),
            (*result.mandatory, *part.mandatory),
            (*result.groups, *part.groups),
            (*result.items, *part.items),
            result.recovery or part.recovery,
            chained(result.mark, part.mark),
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

    The decision's message and the contribution's mandatory texts are reserved. A block carries
    only its own message: no contribution text joins it and nothing is selected. A pass that gains text
    becomes a note on prompts and tool calls and context otherwise.

    Args:
        obs: The observation answered.
        decision: The decided message with its uncomposed groups and items.
        limit: Capacity in UTF-8 bytes.
        part: The routed and adapter contributions.

    Returns:
        The decision with the composed message and no uncomposed parts, and the composition.
    """
    if decision.kind == BLOCK:
        composition = compose.compose(limit, mandatory=(decision.message,))
        return replace(decision, message=composition.text, groups=(), items=()), composition
    composition = compose.compose(
        limit,
        prefix=part.prefix,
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
    policy_text: str = "",
    *,
    delivery: Delivery = NO_DELIVERY,
    routing: Contribution = NO_CONTRIBUTION,
    contribute: Callable[[Observation, dict], Contribution] | None = None,
    hold: Callable[[Decision, dict], None] | None = None,
) -> tuple[Decision, dict]:
    """Decide, compose and answer one observation in the locked session-state transaction.

    Inside the transaction: decide, gather the routed and adapter contributions, compose them
    within the response's capacity, let `hold` change the state, build the native response and, when it delivers
    context, let contributors mark what was selected. The save then commits the hook deadline, so
    a saved decision is never replaced by the pass fallback; a construction error or an expired
    deadline saves and consumes nothing. After the save the decision's events (and any overflow)
    are logged and, only when the response delivered, contributors settle and the delivery is logged.

    Args:
        obs: The observation.
        config: Loaded configuration.
        home: Home directory the hook acts on.
        policy_text: Policy text for session and compaction context.
        delivery: Native response rendering; the default renders nothing and delivers nothing.
        routing: The prompt router's contribution.
        contribute: Reads the locked state and returns the adapter's contribution.
        hold: Optional state-only callback for the composed decision, inside the transaction; the
            decision is never changed after composition.

    Returns:
        The composed decision and its native response.
    """
    directory = config_mod.state_dir(config, home, obs.runtime)
    ctx = Context(config, config_mod.handoff_dir(config, home), home, policy_text)
    with state_mod.session_state(directory, obs.runtime, obs.session_id, commit=True) as state:
        decision = decide(obs, state, ctx)
        part = joined(routing, contribute(obs, state)) if contribute is not None else routing
        limit = capacity(config, obs.event, recovery=part.recovery)
        decision, composition = composed(obs, decision, limit, part)
        if hold is not None:
            hold(decision, state)
        response = delivery.respond(decision)
        sent = delivery.delivered(response)
        if sent and decision.kind != BLOCK and part.mark is not None:
            part.mark(composition.selected, state)
    log_events(config, directory, [*decision.events, *overflow_events(obs, composition, limit)])
    if sent:
        if decision.kind != BLOCK and part.settle is not None:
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
    """Log that a tier note reached the model; call when the native response hands it over as context.

    Args:
        obs: The observation the decision answered.
        decision: The decision rendered; only tier notes are logged.
        config: Loaded configuration.
        home: Home directory the hook acts on.
    """
    if decision.kind == NOTE and decision.tier in TIERS:
        log_events(
            config,
            config_mod.state_dir(config, home, obs.runtime),
            [events.record("note_delivered", obs, decision.tier)],
        )
