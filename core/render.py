"""Render the shipped content for one runtime from mapping data the adapter supplies."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

CONTENT_DIR = Path(__file__).resolve().parent.parent / "content"
TOKEN = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
TOKEN_PARAGRAPH = re.compile(rf"^{TOKEN.pattern}\n\n?", re.MULTILINE)
ENGINEERING_BEGIN = "<!-- BEGIN context-guard engineering (managed by context-guard install) -->"
ENGINEERING_END = "<!-- END context-guard engineering -->"
ORCHESTRATION_BEGIN = "<!-- BEGIN context-guard orchestration (managed by context-guard install) -->"
ORCHESTRATION_END = "<!-- END context-guard orchestration -->"
ENGINEERING_SLOT = "engineering_dir"
RUNTIME_SLOTS = frozenset(
    {
        "runtime_name",
        "handoff_dir",
        "spawn_notes",
        "transcripts",
        "handoff_rules",
        "subagent_delivery",
    }
)
ParentResume = Literal["native", "adapter", "none"]
PARENT_RESUMES = frozenset({"native", "adapter", "none"})


class RenderError(ValueError):
    """Content or mapping data that cannot be rendered completely."""


@dataclass(frozen=True)
class RuntimeMapping:
    """What one runtime fills into the shared content.

    Attributes:
        runtime: Runtime id used in errors and manifests.
        runtime_name: Display name filled into the content.
        handoff_dir: Handoff directory shown in the content.
        spawn_notes: What this runtime's delegation tool needs to be told, empty for nothing.
        transcripts: Where the runtime keeps past chats, as shown in the content.
        parent_resume: How completed background work resumes an idle parent.
    """

    runtime: str
    runtime_name: str
    handoff_dir: str
    spawn_notes: str
    transcripts: str
    parent_resume: ParentResume


def render(template: str, values: Mapping[str, str]) -> str:
    """Substitute every `{{token}}`; inserted values are not rendered again.

    A paragraph holding only a token with an empty value is dropped with its blank line.

    Args:
        template: Text holding `{{token}}` placeholders.
        values: Token names mapped to their text.

    Returns:
        The template with every token replaced.

    Raises:
        RenderError: A token in the template has no value.
    """
    missing = sorted({match[1] for match in TOKEN.finditer(template)} - values.keys())
    if missing:
        msg = "unfilled tokens: " + ", ".join(missing)
        raise RenderError(msg)
    filled = TOKEN_PARAGRAPH.sub(lambda match: match[0] if values[match[1]] else "", template)
    return TOKEN.sub(lambda match: values[match[1]], filled)


def subagent_delivery(mapping: RuntimeMapping) -> str:
    """Render completion-delivery guidance from the runtime's parent-resume capability.

    Args:
        mapping: The runtime mapping.

    Returns:
        Instructions for spawning and receiving delegated work.

    Raises:
        RenderError: The mapping declares an unknown parent-resume capability.
    """
    if mapping.parent_resume not in PARENT_RESUMES:
        msg = f"{mapping.runtime}: unknown parent resume capability {mapping.parent_resume!r}"
        raise RenderError(msg)
    if mapping.parent_resume == "none":
        return (
            "Spawn independent agents together. If their results are required, keep the parent turn active; "
            "after useful local work use one long `wait_agent` or equivalent event wait. Do not end the turn "
            "or poll. Fire-and-forget work may run in the background; tell the user delivery waits for their "
            "next turn because idle parents cannot be resumed. Use foreground only for a short lookup whose "
            "answer your next step needs."
        )
    waker = "context-guard" if mapping.parent_resume == "adapter" else mapping.runtime_name
    return (
        "Spawn independent agents together in the background when supported; use foreground only for a short "
        "lookup needed by your next step. Continue work that does not overlap with theirs. In a session that "
        f"stays open, {waker} starts a new turn when an agent finishes: tell the user what is running, end your "
        "turn, and pick up each result then. If the session ends with your turn, as in a one-shot command, or you "
        "cannot tell, use the runtime's blocking wait for the results you need before ending it. Do not poll."
    )


def slot_values(mapping: RuntimeMapping, content: Path = CONTENT_DIR) -> dict[str, str]:
    """Compute the value of every runtime slot, including the rendered handoff rules.

    Args:
        mapping: The runtime mapping.
        content: The content directory.

    Returns:
        Slot names (RUNTIME_SLOTS) mapped to their text.
    """
    values = {
        "runtime_name": mapping.runtime_name,
        "handoff_dir": mapping.handoff_dir,
        "spawn_notes": mapping.spawn_notes,
        "transcripts": mapping.transcripts,
        "subagent_delivery": subagent_delivery(mapping),
    }
    fragment = read_text(content / "policy" / "handoff.md")
    values["handoff_rules"] = render(fragment, values).strip()
    return values


def read_text(path: Path) -> str:
    """Read one content file.

    Args:
        path: The file.

    Returns:
        The file's text.

    Raises:
        RenderError: The file cannot be read.
    """
    try:
        return path.read_text()
    except OSError as error:
        msg = f"unreadable content file {path}: {error}"
        raise RenderError(msg) from error


def orchestration_entry(content: Path = CONTENT_DIR) -> str:
    """Read the orchestration instruction entry, which is the same text for every runtime.

    Args:
        content: The content directory.

    Returns:
        The entry text; an unreadable file raises RenderError from `read_text`.
    """
    return read_text(content / "policy" / "orchestration.md")


def orchestration_block(content: Path = CONTENT_DIR) -> str:
    """Wrap the orchestration entry in the markers that delimit it inside a shared instruction file.

    Args:
        content: The content directory.

    Returns:
        The ORCHESTRATION_BEGIN line, the entry, then the ORCHESTRATION_END line.
    """
    return f"{ORCHESTRATION_BEGIN}\n{orchestration_entry(content)}{ORCHESTRATION_END}\n"


def render_engineering(kit: Path, content: Path = CONTENT_DIR) -> str:
    """Render the instruction entry: where the kit's engineering foundations are and when its skills help.

    Args:
        kit: The installed kit root; the entry names `<kit>/content/engineering/` files by absolute path.
        content: The content directory the template is read from.

    Returns:
        The entry text, ending with one newline.
    """
    template = read_text(content / "policy" / "engineering.md")
    return render(template, {ENGINEERING_SLOT: str(kit / "content" / "engineering")}).strip() + "\n"


def engineering_block(kit: Path, content: Path = CONTENT_DIR) -> str:
    """Wrap the engineering entry in the markers that delimit it inside a shared instruction file.

    Args:
        kit: The installed kit root.
        content: The content directory the template is read from.

    Returns:
        The ENGINEERING_BEGIN line, the entry from `render_engineering`, then the ENGINEERING_END line.
    """
    return f"{ENGINEERING_BEGIN}\n{render_engineering(kit, content)}{ENGINEERING_END}\n"


def skill_files(profile: Path, mapping: RuntimeMapping) -> dict[Path, str]:
    """Lay out every rendered skill in a runtime profile.

    Every supported runtime discovers user skills in `<profile>/skills/<name>/SKILL.md`.

    Args:
        profile: The runtime profile directory.
        mapping: The runtime mapping.

    Returns:
        Native skill file paths mapped to their text, sorted by name.
    """
    return {profile / "skills" / name / "SKILL.md": text for name, text in render_skills(mapping).items()}


def engineering_skills(profile: Path, content: Path = CONTENT_DIR) -> dict[Path, str]:
    """Lay out the engineering component's skills in a runtime profile, exactly as shipped.

    Args:
        profile: The runtime profile directory.
        content: The content directory the skills are read from.

    Returns:
        Native skill file paths mapped to their text, sorted by name.
    """
    sources = sorted((content / "engineering" / "skills").glob("*/SKILL.md"))
    return {profile / "skills" / path.parent.name / path.name: read_text(path) for path in sources}


def render_skills(mapping: RuntimeMapping, content: Path = CONTENT_DIR) -> dict[str, str]:
    """Render every shipped skill for one runtime.

    Args:
        mapping: The runtime mapping.
        content: The content directory.

    Returns:
        Skill directory names mapped to their rendered SKILL.md text, sorted by name.
    """
    values = slot_values(mapping, content)
    return {
        path.parent.name: render(read_text(path), values) for path in sorted((content / "skills").glob("*/SKILL.md"))
    }
