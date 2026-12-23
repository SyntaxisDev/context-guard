"""Grok Build capability declaration."""

from core.features import Adapter

ADAPTER = Adapter(
    name="grok",
    hooks="adapters.grok.hooks",
    mapping="adapters.grok.mapping",
    gaps={},
    scope=(
        "Grok Build capabilities cover the desktop app and the legacy `cursor-agent` CLI; "
        "the `grok` CLI gets only the engineering guidance and the shared skills."
    ),
)
