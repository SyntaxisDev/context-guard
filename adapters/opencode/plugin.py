"""OpenCode plugin: the package spec for core.package.

The package is an npm package directory that OpenCode installs from a directory or from a directory of a Git
repository. OpenCode plugins register no hook commands and read no skills directory, so the module that
`package.json` exports does both: it runs the hook script through the packaged launcher and adds the skills.
The explicit `instructions.py` helper installs the persistent guidance, which a plugin cannot load by itself.
OpenCode has no marketplace listing, so this module offers none.
"""

from collections.abc import Mapping

from adapters.opencode import mapping
from core import kit, package, render
from core.package import LAUNCHER, PluginSpec

NAME = "context-guard"
DESCRIPTION = "Context warnings, task BRIEFs and delegation support for OpenCode"
MANIFEST_FILE = "package.json"
MODULE_FILE = "plugin.js"
SKILLS_DIR = "skills"
UNSHIPPED_SKILLS = {"install-context-guard"}


def registration(name: str, text: str) -> dict[str, str]:
    """Describe a skill the way a plugin adds it to OpenCode, which reads no frontmatter from a plugin.

    Args:
        name: The skill's directory name.
        text: The rendered SKILL.md, whose frontmatter has one plain `key: value` per line.

    Returns:
        The skill's id, name, description and text without frontmatter.
    """
    _, header, content = text.split("---\n", 2)
    fields = dict(line.split(": ", 1) for line in header.splitlines())
    return {"id": name, "name": fields["name"], "description": fields["description"], "content": content.strip()}


def plugin_spec(config: Mapping) -> PluginSpec:
    """Describe the OpenCode plugin package.

    Args:
        config: Loaded OpenCode adapter configuration.

    Returns:
        The npm manifest, the module, the skills and the script that runs the BRIEF command, for `core.package`.
    """
    rendered = render.render_skills(mapping.runtime_mapping(config, render.packaged_brief_command()))
    skills = {name: text for name, text in rendered.items() if name not in UNSHIPPED_SKILLS}
    command = f'["sh", beside("{LAUNCHER}"), "{mapping.HOOK_SCRIPT}"]'
    manifest = {
        "name": NAME,
        "version": kit.source_version(),
        "description": DESCRIPTION,
        "type": "module",
        "exports": f"./{MODULE_FILE}",
    }
    files = {
        MODULE_FILE: mapping.plugin_text(command, [registration(name, text) for name, text in skills.items()]),
        **{f"{SKILLS_DIR}/{name}/SKILL.md": text for name, text in skills.items()},
        render.BRIEF_SCRIPT: package.BRIEF_TEXT,
    }
    return PluginSpec(MANIFEST_FILE, manifest, files=files)
