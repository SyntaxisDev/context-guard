"""OpenCode capability declaration."""

from core.features import Adapter, Feature, Gap, GapKind

ADAPTER = Adapter(
    name="opencode",
    hooks="adapters.opencode.hooks",
    mapping="adapters.opencode.mapping",
    gaps={
        Feature.BACKGROUND_RESULT_WAKE: Gap(
            GapKind.NOT_APPLICABLE,
            "OpenCode itself starts a parent turn when a background agent finishes",
            "docs/opencode.md#subagents",
        ),
    },
)
