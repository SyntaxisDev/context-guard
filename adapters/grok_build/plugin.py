"""Grok Build plugin: the package spec for core.package.

A Grok Build plugin ships rules, agents and skills in its default component directories, so the
policy, agents and skills are the installer's files under `rules/`, `agents/` and `skills/`.
Grok Build does not namespace plugin agents, so their names stay the plain role names.

The plugin registers no hooks: the Grok Build app runs plugin hooks only with its Third-Party Imports
setting on, which also imports Claude Code and Codex configuration. The user registers them once in
`~/.cursor/hooks.json` with adapters/grok_build/hooks_install.py, run through the packaged launcher; the
policy rule ends with that command, so a hook can never fire twice when the setting is on.
"""

from collections.abc import Mapping
from pathlib import Path

from adapters.grok_build import mapping
from core import install, kit, render
from core.package import LAUNCHER, PLUGINS_DIR, PluginSpec

NAME = "context-guard"
DESCRIPTION = "Context warnings, task handoffs and delegation support for Grok Build"
MANIFEST_FILE = ".cursor-plugin/plugin.json"
MARKETPLACE_FILE = ".cursor-plugin/marketplace.json"
ROOT_TOKEN = "${CURSOR_PLUGIN_ROOT}"  # noqa: S105
INSTALL_PREFIX = f"{mapping.CURSOR_DIR}/"
POLICY_FILE = mapping.POLICY_FILE.removeprefix(INSTALL_PREFIX)
UNSHIPPED_SKILLS = {"install-context-guard"}
HOOKS_COMMAND = f'sh "<plugin root>/{LAUNCHER}" adapters/grok_build/hooks_install.py install'
HOOKS_OFFER_MARKER = install.offer_marker(Path("~"), mapping.PLUGIN_HOOKS)
HOOKS_NOTE = f"""
## Hooks

This plugin does not register hooks itself. Hooks deliver warnings, handoffs and subagent tracking;
registration also writes tiered role agents to `~/.cursor/agents`. With hooks, the first session
context line is `{mapping.SESSION_MARKER}` Subagents skip this section. If absent, check
`{HOOKS_OFFER_MARKER}` (`$CONTEXT_GUARD_HOME` replaces `~`). If present, do not offer again.
Otherwise offer registration once, then write that marker. On agreement run (or provide) the
command below, with `<plugin root>` containing this rule's `rules/` directory. Ask the user to
reload Grok Build and turn Settings > Agents > Third-Party Imports off unless needed to avoid duplicate
agents. Rerun after plugin updates; replace `install` with `uninstall` to remove hooks and agents.

```sh
{HOOKS_COMMAND}
```
"""


def shipped(relative: str) -> bool:
    """Tell whether an installer file belongs in the plugin.

    Args:
        relative: Path of the rendered file relative to the plugin root.

    Returns:
        False for the skills a plugin does not ship, else True.
    """
    parts = relative.split("/")
    return not (parts[0] == "skills" and parts[1] in UNSHIPPED_SKILLS)


def native_files(config: Mapping) -> dict[str, str]:
    """Render the plugin's own files: the policy rule with the hooks note, shipped skills and agents.

    Args:
        config: Loaded Grok Build adapter configuration.

    Returns:
        Text per path relative to the plugin root, laid out as under the installer's `.cursor/`.
    """
    rendered = {
        item.path.removeprefix(INSTALL_PREFIX): item.text
        for item in render.rendered_files(mapping.runtime_mapping(dict(config)))
    }
    files = {relative: text for relative, text in rendered.items() if shipped(relative)}
    files[POLICY_FILE] += HOOKS_NOTE
    return files


def plugin_spec(config: Mapping) -> PluginSpec:
    """Describe the Grok Build plugin package.

    Args:
        config: Loaded Grok Build adapter configuration.

    Returns:
        The manifest, root placeholder and native files for `core.package`, without a hooks file.
    """
    manifest = {
        "name": NAME,
        "version": kit.source_version(),
        "description": DESCRIPTION,
    }
    return PluginSpec(MANIFEST_FILE, manifest, None, None, ROOT_TOKEN, native_files(config))


def marketplace(name: str, spec: PluginSpec) -> tuple[str, dict]:
    """Build a marketplace listing that offers the packaged plugin.

    Args:
        name: Marketplace name, also used as its owner.
        spec: The packaged plugin's spec.

    Returns:
        The listing's path relative to the package root and its JSON document.
    """
    entry = {
        "name": spec.name,
        "source": f"./{PLUGINS_DIR}/{spec.name}",
        "version": spec.manifest["version"],
        "description": spec.manifest["description"],
    }
    return MARKETPLACE_FILE, {
        "name": name,
        "owner": {"name": name},
        "metadata": {"description": DESCRIPTION},
        "plugins": [entry],
    }
