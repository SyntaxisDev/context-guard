"""Runtime-neutral capability and guarantee contracts."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, unique


@unique
class Feature(Enum):
    """Independently supportable capabilities that can have documented gaps."""

    PERSISTENT_GUIDANCE = "persistent_guidance"
    SESSION_CONTEXT = "session_context"
    PROMPT_WARNING = "prompt_warning"
    TOOL_WARNING = "tool_warning"
    COMPACTION_RECOVERY = "compaction_recovery"
    BACKGROUND_RESULT_WAKE = "background_result_wake"
    BRIEF_ACCESS = "brief_access"


@unique
class Guarantee(Enum):
    """Universal contracts that adapters cannot declare unsupported."""

    HOOK_BOUNDARY = "hook_boundary"
    INSTALL_PRESERVATION = "install_preservation"
    DOCTOR = "doctor"
    SKILLS = "skills"
    EVENT_LOGGING = "event_logging"
    ENGINEERING = "engineering"


HOOK_FEATURES = frozenset(Feature) - {
    Feature.PERSISTENT_GUIDANCE,
    Feature.BACKGROUND_RESULT_WAKE,
    Feature.BRIEF_ACCESS,
}
"""Capabilities only hooks can provide; an adapter without hooks must declare each one as a gap."""

HOOK_GUARANTEES = frozenset({Guarantee.HOOK_BOUNDARY, Guarantee.EVENT_LOGGING})
"""Guarantees about hook processes, which say nothing about an adapter without hooks."""


@unique
class GapKind(Enum):
    """Reason a capability is absent from an adapter."""

    RUNTIME_LIMIT = "runtime_limit"
    NOT_APPLICABLE = "not_applicable"
    NOT_IMPLEMENTED = "not_implemented"


@dataclass(frozen=True)
class Gap:
    """A missing capability and its evidence.

    Args:
        kind: Classification of the capability gap.
        reason: Why the runtime does not support the capability.
        documentation: Repository-relative Markdown link to runtime documentation.
    """

    kind: GapKind
    reason: str
    documentation: str


@dataclass(frozen=True)
class Adapter:
    """Lazy runtime declaration for registry consumers.

    Args:
        name: Unique runtime name matching the adapter package.
        hooks: Import path of the runtime hook module, or None when the adapter registers no hooks.
        mapping: Import path of the runtime installation and rendering module.
        gaps: Unsupported capabilities with reasons and documentation.
        page: Repository path of the runtime's documentation page; empty means `docs/<name>.md`.
        state_files: Patterns of the files, relative to its state directory, that the adapter writes besides
            sessions and events. Uninstall removes only files it recognises.
    """

    name: str
    hooks: str | None
    mapping: str
    gaps: Mapping[Feature, Gap]
    page: str = ""
    state_files: tuple[str, ...] = ()

    @property
    def documentation(self) -> str:
        """Name the runtime's documentation page.

        Returns:
            The repository path of the page.
        """
        return self.page or f"docs/{self.name}.md"
