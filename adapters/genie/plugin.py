"""Genie plugin: the package spec for core.package.

Genie plugins ship skills and hooks but neither agents nor always-on instructions. `instructions.py` and
`agents.py` install those with the user's consent. Until the role agents are installed, the packaged
`delegation` skill spawns Genie's default agent with the role briefs it carries.
"""

import dataclasses
from collections.abc import Mapping

from adapters.genie import hooks, mapping
from core import kit, render
from core.package import LAUNCHER, PLUGINS_DIR, PluginSpec

NAME = hooks.PLUGIN_NAME
DISPLAY_NAME = "context-guard"
DESCRIPTION = "Context warnings, task handoffs and delegation support for Genie"
DEVELOPER = "SyntaxisDev"
CATEGORY = "Productivity"
MANIFEST_FILE = ".codex-plugin/plugin.json"
MARKETPLACE_FILE = ".agents/plugins/marketplace.json"
HOOKS_FILE = "hooks/hooks.json"
SKILLS_DIR = "skills"
ROLES_DIR = f"{SKILLS_DIR}/delegation/roles"
ROOT_TOKEN = hooks.PLUGIN_ROOT_TOKEN
UNSHIPPED_SKILLS = {"install-context-guard"}
ROLELESS_LIMITS = {"shell": "Do not run shell commands.", **mapping.ADVISORY_LIMITS}
DELEGATION_SYNTAX = (
    f"{mapping.OVERRIDE_SYNTAX}. If the named role agents are not installed, omit `agent_type` so Genie's default "
    "agent runs, pass `model` and `reasoning_effort` on every spawn (the role's default tier unless you step up), "
    "and start the message with the role's brief from this skill's `roles/<role>.md`, then your task brief"
)


def hook_command(event: str) -> str:
    """Build the plugin's hook command for an event.

    Args:
        event: Native Genie hook event.

    Returns:
        A command that runs the hook script through the packaged launcher under the plugin root.
    """
    return f'sh "{ROOT_TOKEN}/{LAUNCHER}" {mapping.HOOK_SCRIPT} {event}'


def hook_groups(config: Mapping) -> dict[str, list[dict]]:
    """Build the plugin's hooks.json `hooks` section.

    Args:
        config: Loaded Genie adapter configuration.

    Returns:
        A one-group list per native event.
    """
    groups = mapping.hook_groups(hook_command, config["hook_output"]["session_context_limit"])
    return {event: [group] for event, group in groups.items()}


def native_files(config: Mapping) -> dict[str, str]:
    """Render the plugin's own files: the shipped skills and the role briefs inside `delegation`.

    The skill serves homes with and without the named agents. Without a role file nothing is enforced, so
    it lists every denied capability as advisory.

    Args:
        config: Loaded Genie adapter configuration.

    Returns:
        Text per path relative to the plugin root.
    """
    runtime = dataclasses.replace(
        mapping.runtime_mapping(config),
        override_syntax=DELEGATION_SYNTAX,
        enforced_limits=render.no_enforced_limits,
    )
    files = {
        f"{ROLES_DIR}/{agent.name}.md": mapping.developer_instructions(agent, ROLELESS_LIMITS) + "\n"
        for agent in render.agents(runtime)
    }
    files |= {
        f"{SKILLS_DIR}/{name}/SKILL.md": text
        for name, text in render.render_skills(runtime).items()
        if name not in UNSHIPPED_SKILLS
    }
    return files


def plugin_spec(config: Mapping) -> PluginSpec:
    """Describe the Genie plugin package.

    Args:
        config: Loaded Genie adapter configuration.

    Returns:
        The manifest, hook file, root placeholder and native files for `core.package`.
    """
    manifest = {
        "name": NAME,
        "version": kit.source_version(),
        "description": DESCRIPTION,
        "skills": f"./{SKILLS_DIR}/",
        "hooks": f"./{HOOKS_FILE}",
        "author": {"name": DEVELOPER},
        "interface": {
            "displayName": DISPLAY_NAME,
            "shortDescription": DESCRIPTION,
            "longDescription": DESCRIPTION,
            "developerName": DEVELOPER,
            "category": CATEGORY,
            "capabilities": ["Interactive", "Write"],
            "defaultPrompt": ["Show context status and active handoffs."],
        },
    }
    hook_file = {"hooks": hook_groups(config)}
    return PluginSpec(MANIFEST_FILE, manifest, HOOKS_FILE, hook_file, ROOT_TOKEN, native_files(config))


def marketplace(name: str, spec: PluginSpec) -> tuple[str, dict]:
    """Build a marketplace listing that offers the packaged plugin.

    Args:
        name: Marketplace name, also its display name.
        spec: The packaged plugin's spec.

    Returns:
        The listing's path relative to the package root and its JSON document.
    """
    entry = {
        "name": spec.name,
        "source": {"source": "local", "path": f"./{PLUGINS_DIR}/{spec.name}"},
        "version": spec.manifest["version"],
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": CATEGORY,
    }
    return MARKETPLACE_FILE, {"name": name, "interface": {"displayName": name}, "plugins": [entry]}
