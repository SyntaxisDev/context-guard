"""Claude Code capability declaration."""

from core.features import Adapter

ADAPTER = Adapter(
    name="claude",
    hooks="adapters.claude.hooks",
    mapping="adapters.claude.mapping",
    gaps={},
    # A case-insensitive filesystem would let coding agents load `docs/claude.md` as a `CLAUDE.md` instruction file.
    page="docs/claude-code.md",
)
