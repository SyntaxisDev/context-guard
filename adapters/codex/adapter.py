"""Codex capability declaration."""

from core.features import Adapter

ADAPTER = Adapter(
    name="codex",
    hooks="adapters.codex.hooks",
    mapping="adapters.codex.mapping",
    gaps={},
    state_files=(r"waker\.log", r"wakes/[0-9a-f-]{36}\.(?:json|lock)"),
)
