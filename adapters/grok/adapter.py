"""Grok Build capability declaration: native rules, skills and roles, and no hooks."""

from core.features import Adapter, Feature, Gap, GapKind

NO_USAGE = Gap(
    GapKind.RUNTIME_LIMIT,
    "Grok Build gives hooks no token usage, in payloads or transcripts, to compare with a threshold",
    "docs/grok.md#no-context-measurements",
)
NATIVE_COMPACTION = Gap(
    GapKind.NOT_APPLICABLE,
    "Grok Build compacts at 85% of the window by default and keeps rules and the skill list across it",
    "docs/grok.md#native-compaction",
)

ADAPTER = Adapter(
    name="grok",
    hooks=None,
    mapping="adapters.grok.mapping",
    gaps={
        Feature.SESSION_CONTEXT: Gap(
            GapKind.RUNTIME_LIMIT,
            "SessionStart hook output never reaches the model; the policy is a native rule instead, without ranked "
            "handoffs",
            "docs/grok.md#no-session-or-prompt-context",
        ),
        Feature.PROMPT_WARNING: NO_USAGE,
        Feature.PROMPT_BLOCK: NO_USAGE,
        Feature.TOOL_WARNING: NO_USAGE,
        Feature.HANDOFF_REFRESH: NO_USAGE,
        Feature.COMPACTION_RECOVERY: NATIVE_COMPACTION,
        Feature.SUBAGENT_BUDGET: NO_USAGE,
        Feature.SILENT_SUBAGENT_NOTE: Gap(
            GapKind.RUNTIME_LIMIT,
            "Hook output reaches the model only with a tool result or a stop, not at an idle parent or its next "
            "prompt, where a silent background agent has to be reported",
            "docs/grok.md#background-agents",
        ),
        Feature.BACKGROUND_RESULT_WAKE: Gap(
            GapKind.NOT_APPLICABLE,
            "Grok Build itself starts a parent turn when a background agent finishes",
            "docs/grok.md#background-agents",
        ),
        Feature.HANDOFF_ACCESS: Gap(
            GapKind.NOT_APPLICABLE,
            "Grok Build has no boundary for files outside the workspace; its approval mode decides handoff writes like "
            "any other, and the default mode asks",
            "docs/grok.md#handoff-writes",
        ),
        Feature.RUNNER: Gap(
            GapKind.RUNTIME_LIMIT,
            "The runner starts at a context threshold and reports through prompt context; Grok Build offers neither",
            "docs/grok.md#no-session-or-prompt-context",
        ),
    },
)
