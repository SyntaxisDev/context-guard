"""Render the shipped content for one runtime from mapping data the adapter supplies."""

import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

CONTENT_DIR = Path(__file__).resolve().parent.parent / "content"
TOKEN = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
ENGINEERING_BEGIN = "<!-- BEGIN context-guard engineering (managed by context-guard install) -->"
ENGINEERING_END = "<!-- END context-guard engineering -->"
ORCHESTRATION_BEGIN = "<!-- BEGIN context-guard orchestration (managed by context-guard install) -->"
ORCHESTRATION_END = "<!-- END context-guard orchestration -->"
ENGINEERING_SLOT = "engineering_dir"
BRIEF_MODULE = "core/brief_command.py"
BRIEF_SCRIPT = "skills/brief/brief"
SKILL_DIRECTORY = "<directory of this skill>"
RUNTIME_SLOTS = frozenset(
    {
        "runtime_name",
        "runtime_notes",
        "brief_dir",
        "brief_command",
        "brief_notes",
    }
)


class RenderError(ValueError):
    """Content or mapping data that cannot be rendered completely."""


@dataclass(frozen=True)
class RuntimeMapping:
    """What one runtime fills into the shared content.

    Attributes:
        runtime: Runtime id used in errors and manifests.
        runtime_name: Display name filled into the content.
        runtime_notes: The runtime's notes for the delegation skill, as bullets.
        brief_dir: BRIEF directory shown in the content.
        brief_command: Shell command that runs the BRIEF command, from `installed_brief_command` or
            `packaged_brief_command`.
        brief_notes: The runtime's notes for the brief skill.
    """

    runtime: str
    runtime_name: str
    runtime_notes: str
    brief_dir: str
    brief_command: str
    brief_notes: str


def installed_brief_command(python: Path, kit: Path) -> str:
    """Build the shell command that runs an installed kit's BRIEF command.

    Args:
        python: Interpreter that runs it.
        kit: Installed kit root.

    Returns:
        The command, ready for a subcommand.
    """
    return shlex.join([str(python), str(kit / BRIEF_MODULE)])


def packaged_brief_command(skill: str = SKILL_DIRECTORY) -> str:
    """Build the shell command that runs a plugin's BRIEF script.

    Args:
        skill: The brief skill's directory as the runtime's shell or model can resolve it.

    Returns:
        The command, ready for a subcommand.
    """
    return f'sh "{skill}/{BRIEF_SCRIPT.rpartition("/")[2]}"'


def own_brief_command(python: Path, kit: Path) -> str:
    """Build the shell command that runs the BRIEF command of a kit or plugin from within it.

    Args:
        python: Interpreter that runs it in an installed kit; a plugin's script finds its own.
        kit: Root of the installed kit or plugin.

    Returns:
        The command that the kit's or plugin's `brief` skill names, ready for a subcommand.
    """
    script = kit / BRIEF_SCRIPT
    return packaged_brief_command(str(script.parent)) if script.is_file() else installed_brief_command(python, kit)


def render(template: str, values: Mapping[str, str]) -> str:
    """Substitute every `{{token}}`; inserted values are not rendered again.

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
    return TOKEN.sub(lambda match: values[match[1]], template)


def slot_values(mapping: RuntimeMapping) -> dict[str, str]:
    """Compute the value of every runtime slot.

    Args:
        mapping: The runtime mapping.

    Returns:
        Slot names (RUNTIME_SLOTS) mapped to their text.
    """
    return {
        "runtime_name": mapping.runtime_name,
        "runtime_notes": mapping.runtime_notes,
        "brief_dir": mapping.brief_dir,
        "brief_command": mapping.brief_command,
        "brief_notes": mapping.brief_notes,
    }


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
    values = slot_values(mapping)
    return {
        path.parent.name: render(read_text(path), values) for path in sorted((content / "skills").glob("*/SKILL.md"))
    }
