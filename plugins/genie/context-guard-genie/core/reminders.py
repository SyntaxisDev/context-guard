"""Context reminders: when the live context calls for one, and its text.

Two concerns are tracked. Growth repeats at every multiple of an interval. Compaction comes once, at a
fraction of the context window. When one is due and the other is near, a single reminder covers both.
"""

GROWTH, COMPACTION, COMBINED = "growth", "compaction", "combined"
TEXTS = {
    GROWTH: (
        "Your context has grown significantly. When appropriate, update the BRIEF and inform the user about the "
        "potential cost of continuing with a large context. Proceed as you were."
    ),
    COMPACTION: (
        "Your context is approaching compaction. When appropriate, update the BRIEF and inform the user about the "
        "potential loss of detail. Proceed as you were."
    ),
    COMBINED: (
        "Your context has grown significantly and is approaching compaction. When appropriate, update the BRIEF and "
        "inform the user about the potential cost of continuing with a large context and the potential loss of "
        "detail. Proceed as you were."
    ),
}
NEAR = 10
"""Two reminders are near when they are at most the growth interval divided by this apart."""


def compaction_level(config: dict, window: int | None) -> float | None:
    """Return the tokens at which compaction is considered close.

    Args:
        config: Loaded configuration with `reminders.compaction_fraction`.
        window: The model's context window in tokens, or None when unknown.

    Returns:
        The token level, or None without a window or when a fraction above 1 turns the reminder off.
    """
    fraction = config["reminders"]["compaction_fraction"]
    return None if window is None or fraction > 1 else fraction * window


def due(tokens: int | None, window: int | None, state: dict, config: dict) -> str | None:
    """Pick the reminder a token reading calls for and record what it covers.

    Args:
        tokens: Estimated live context tokens, or None when unknown.
        window: The model's context window in tokens, or None when unknown.
        state: Session state; `growth` holds the interval multiple last covered and `compaction` whether
            that concern was covered. Updated in place.
        config: Loaded configuration with `reminders`.

    Returns:
        GROWTH, COMPACTION or COMBINED, or None when nothing new is due.
    """
    if tokens is None:
        return None
    interval, level = config["reminders"]["growth_tokens"], compaction_level(config, window)
    covered = state.get("growth", 0)
    ahead = tokens + interval // NEAR

    def compaction_by(reading: int) -> bool:
        return level is not None and not state.get("compaction") and reading >= level

    if tokens // interval <= covered and not compaction_by(tokens):
        return None
    growth, compaction = ahead // interval > covered, compaction_by(ahead)
    if growth:
        state["growth"] = ahead // interval
    if compaction:
        state["compaction"] = True
    if growth and compaction:
        return COMBINED
    return GROWTH if growth else COMPACTION


def rearm(state: dict) -> None:
    """Forget which reminders were given.

    Args:
        state: Session state, updated in place.
    """
    state.pop("growth", None)
    state.pop("compaction", None)


def below_all(tokens: int, window: int | None, state: dict, config: dict) -> bool:
    """Tell whether a token reading is under every level that gives a reminder.

    Args:
        tokens: Estimated live context tokens.
        window: The model's context window in tokens, or None when unknown.
        state: Session state with the reminders given.
        config: Loaded configuration with `reminders`.

    Returns:
        True below both the growth interval and the compaction level. Without a window the level is unknown,
        so False once the compaction reminder was given.
    """
    if window is None and state.get("compaction"):
        return False
    level = compaction_level(config, window)
    return tokens < config["reminders"]["growth_tokens"] and (level is None or tokens < level)
