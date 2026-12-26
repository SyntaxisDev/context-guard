"""Grok Build rendering and install spec: native user rules, skills and agents under the Grok home."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

from core import render
from core.install_spec import InstallSpec

RUNTIME = "grok"
GROK_DIR = ".grok"
INSTRUCTIONS_RULE = "rules/context-guard.md"
ENGINEERING_RULE = "rules/context-guard-engineering.md"
SKILLS_DIR = f"{GROK_DIR}/skills"
AGENTS_DIR = f"{GROK_DIR}/agents"
INHERITED_MODEL = "the parent's model"
OVERRIDE_SYNTAX = (
    "the Task tool: `subagent_type` names the role, whose agent file already sets its default tier's model. Pass "
    "`model` only to step up to a tier with its own model slug in the tier table; the user authorises that. A tier "
    f"without one runs on {INHERITED_MODEL}, so omit `model`"
)
TRANSCRIPTS = (
    "Grok Build keeps chat transcripts as JSONL files under "
    "`$GROK_HOME/agent-host/projects/<workspace>/agent-transcripts/` (default `~/.grok`)."
)


def describe_tier(profile: Mapping[str, str]) -> str:
    """Describe a tier for the delegation skill's tier table.

    Args:
        profile: Tier profile whose `model` is a slug, or empty for the parent's model.

    Returns:
        Markdown naming the model.
    """
    return f"`{profile['model']}`" if profile["model"] else INHERITED_MODEL


def enforced_limits(capabilities: Mapping[str, bool]) -> frozenset[str]:
    """Name the capability limits Grok Build enforces for a role.

    `readonly` refuses edits and shell commands; a role with a shell can do everything else anyway.

    Args:
        capabilities: The role's capability flags.

    Returns:
        `shell` and `write` for a role without shell, else nothing.
    """
    return frozenset() if capabilities["shell"] else frozenset({"shell", "write"})


def render_agent(agent: render.Agent, profile: Mapping[str, str]) -> render.RenderedFile:
    """Render a role as a Grok Build agent file.

    Without a configured model the file names none, so the role runs on its parent's model. Grok Build
    does the same, silently, for a slug it does not know.

    Args:
        agent: The role variant to render.
        profile: Tier profile whose `model` is a slug, or empty for the parent's model.

    Returns:
        The agent markdown file under the agents directory.
    """
    lines = [
        "---",
        f"name: {agent.name}",
        f"description: {json.dumps(agent.role.description)}",
        *([f"model: {json.dumps(profile['model'])}"] if profile["model"] else []),
        *([] if agent.role.capabilities["shell"] else ["readonly: true"]),
        "---",
    ]
    body = f"{agent.body.strip()}\n\nPermissions: {render.can_do(agent.role)}."
    return render.RenderedFile(f"{AGENTS_DIR}/{agent.name}.md", "\n".join(lines) + "\n\n" + body + "\n")


def runtime_mapping(config: Mapping) -> render.RuntimeMapping:
    """Describe Grok Build's rendering of the shared content.

    Args:
        config: Loaded Grok Build adapter configuration.

    Returns:
        The runtime mapping the renderer uses for agents and skills.
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name="Grok Build",
        handoff_dir=config["paths"]["handoff_dir"],
        tiers=config["tiers"],
        override_syntax=OVERRIDE_SYNTAX,
        transcripts=TRANSCRIPTS,
        parent_resume="native",
        describe_tier=describe_tier,
        render_agent=render_agent,
        skills_dir=SKILLS_DIR,
        enforced_limits=enforced_limits,
    )


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Grok Build home the environment selects.

    Args:
        home: User home for the default and leading `~/` expansion.
        environ: Environment to read; None reads the process environment.

    Returns:
        The absolute, resolved directory: GROK_HOME, else `<home>/.grok`.

    Raises:
        ValueError: GROK_HOME names a relative path.
    """
    environment = os.environ if environ is None else environ
    value = environment.get("GROK_HOME", "")
    root = home / GROK_DIR if not value else home / value[2:] if value.startswith("~/") else Path(value)
    if not root.is_absolute():
        msg = "GROK_HOME must be absolute or start with ~/"
        raise ValueError(msg)
    return root.resolve()


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Grok Build engineering entry: one user rule, plus the engineering skills.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Grok Build home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    files = {profile / ENGINEERING_RULE: render.render_engineering(kit), **render.engineering_skills(profile)}
    return InstallSpec(RUNTIME, files=files)


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Grok Build orchestration install: the instruction rule, skills and agents.

    Args:
        home: User home; unused, because every file goes into the profile.
        kit: Installed kit root; unused, because nothing installed runs from it.
        python: Kit interpreter; unused, because no hook is registered.
        config: Loaded Grok Build adapter configuration.
        profile: The Grok Build home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    del home, kit, python
    rendered = render.rendered_files(runtime_mapping(config))
    files = {profile / Path(item.path).relative_to(GROK_DIR): item.text for item in rendered}
    files[profile / INSTRUCTIONS_RULE] = render.orchestration_entry()
    return InstallSpec(RUNTIME, files=files)
