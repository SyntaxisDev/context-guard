"""The target of an evaluation: Claude Code in a fresh home, with or without context-guard."""

import json
import os
import shutil
import sys
from pathlib import Path

from inspect_ai.model import ChatMessageAssistant, ModelOutput, messages_from_anthropic
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox

REPOSITORY = Path(__file__).parent.parent
PROFILE_VARIABLE = "CONTEXT_GUARD_EVAL_PROFILE"
PROJECT = "project"
TIME_LIMIT = 600


async def run(*command: str, cwd: str | None = None) -> str:
    """Run a command in the sample's directory.

    Args:
        command: The program and its arguments.
        cwd: Directory below the sample's directory.

    Returns:
        Standard output.

    Raises:
        RuntimeError: If the command fails, which makes the sample an error instead of a result.
    """
    result = await sandbox().exec(list(command), cwd=cwd, timeout=TIME_LIMIT)
    if not result.success:
        msg = f"{command[0]} exited with {result.returncode}: {(result.stderr + result.stdout)[-2000:]}"
        raise RuntimeError(msg)
    return result.stdout


def in_home(home: str) -> list[str]:
    """Build the start of a command that uses the temporary home.

    Without it, variables of the evaluator such as `CLAUDE_CONFIG_DIR` would send the installer or Claude Code to the
    evaluator's own files. The command still runs under the evaluator's account and can access the same files.

    Args:
        home: The home.

    Returns:
        An `env` command that clears the environment and sets the few variables that programs need.
    """
    kept = [f"{name}={os.environ[name]}" for name in ("PATH", "USER", "LANG") if name in os.environ]
    return ["env", "-i", f"HOME={home}", *kept]


def prepare_home(home: Path, profile: Path) -> None:
    """Give a directory what Claude Code needs to run there as a new user who is logged in.

    The home takes the profile's settings and refers to its keychain, so the login itself is never read or copied.

    Args:
        home: An existing directory. It may already hold files for the agent, such as a sample's.
        profile: The absolute path of the home that holds the login.
    """
    for name in (PROJECT, ".claude", "Library"):
        (home / name).mkdir(exist_ok=True)
    shutil.copyfile(profile / ".claude" / "settings.json", home / ".claude" / "settings.json")
    (home / "Library" / "Keychains").symlink_to(profile / "Library" / "Keychains")


async def create_home(profile: Path) -> str:
    """Turn the sample's directory into the home of a new user who is logged in.

    Args:
        profile: The absolute path of the home that holds the login.

    Returns:
        The home.
    """
    home = (await run("pwd", "-P")).strip()
    prepare_home(Path(home), profile)
    return home


async def install(home: str, version: str, components: list[str]) -> str:
    """Install context-guard with that version's own installer.

    Args:
        home: The home.
        version: A git revision.
        components: Components to install; the installer's default when empty.

    Returns:
        The commit that was installed.
    """
    git = ("git", "-C", str(REPOSITORY))
    commit = (await run(*git, "rev-parse", "--verify", "--end-of-options", f"{version}^{{commit}}")).strip()
    await run("mkdir", "source")
    await run(*git, "archive", "--output", f"{home}/source.tar", commit)
    await run("tar", "-xf", "source.tar", "-C", "source")
    python = str(Path(sys.base_prefix) / "bin" / "python3")
    selected = [argument for component in components for argument in ("--component", component)]
    command = [python, "cli.py", "install", "--runtime", "claude", "--home", home, *selected]
    await run(*in_home(home), *command, cwd="source")
    await run("rm", "-r", "source", "source.tar")
    return commit


async def ask(home: str, prompt: str, model: str) -> list[dict]:
    """Hold one non-interactive conversation with an unmodified Claude Code.

    Without a permission mode, Claude Code denies whatever would need approval.

    Args:
        home: The home.
        prompt: The user's message.
        model: The model, as Claude Code names it.

    Returns:
        Claude Code's events.

    Raises:
        RuntimeError: If Claude Code is missing or did not finish the conversation.
    """
    claude = shutil.which("claude")
    if not claude:
        msg = "Claude Code is not on PATH"
        raise RuntimeError(msg)
    options = ["--model", model, "--output-format", "stream-json", "--verbose"]
    output = await run(*in_home(home), claude, "-p", prompt, *options, cwd=PROJECT)
    events = [json.loads(line) for line in output.splitlines()]
    if events[-1]["type"] != "result" or events[-1]["is_error"]:
        msg = f"Claude Code did not finish: {events[-1]}"
        raise RuntimeError(msg)
    return events


@solver
def claude_code(version: str = "", components: str | list[str] = "", model: str = "haiku") -> Solver:
    """Answer a sample with Claude Code.

    Args:
        version: The context-guard version to install, as a git revision; empty for a home without context-guard.
        components: The components to install, comma-separated; empty for the installer's default.
        model: The model, as Claude Code names it.

    Returns:
        The solver.

    Raises:
        ValueError: If components are selected without a version.
    """
    selected = components.split(",") if isinstance(components, str) and components else list(components)
    if selected and not version:
        msg = "components need a version"
        raise ValueError(msg)
    profile = Path(os.environ[PROFILE_VARIABLE]).expanduser().resolve()

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        home = await create_home(profile)
        commit = await install(home, version, selected) if version else None
        events = await ask(home, state.input_text, model)
        messages = [event["message"] for event in events if event["type"] in {"assistant", "user"}]
        state.messages += await messages_from_anthropic(messages)
        state.output = ModelOutput(
            model=model, choices=[{"message": ChatMessageAssistant(content=events[-1]["result"])}]
        )
        # Installed hooks report before Claude Code says how it started, so the start is not always the first event.
        start = next(event for event in events if event.get("subtype") == "init")
        state.metadata |= {"commit": commit, "start": start, "result": events[-1]}
        return state

    return solve
