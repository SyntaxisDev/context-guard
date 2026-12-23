"""Grok Build capability declaration."""

from core.features import Adapter

ADAPTER = Adapter(
    name="grok-build",
    hooks="adapters.grok_build.hooks",
    mapping="adapters.grok_build.mapping",
    gaps={},
)
