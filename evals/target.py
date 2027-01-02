"""The target of an evaluation: Claude Code in a fresh home, with or without context-guard.

A sample may start with BRIEFs in the store, as `metadata={"briefs": [...]}`. Each has a `name`, a `text` in which
`{project}` stands for the project's path, and optionally `age_days` since it was last changed (default 0) and the
`folder` of the store it lies in.

A sample may ask for a second, fresh conversation with `metadata={"fresh_conversation": {...}}`:

- `prompt`: what the user says in it.
- `carry`: whether the second conversation gets the BRIEF store as the first one left it (default true), rather than
  as the first one found it.
- `briefs`: other BRIEFs to add before it, described in the same way.
"""

import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, ModelOutput, messages_from_anthropic
from inspect_ai.scorer import Score, Scorer, Target, mean, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox

REPOSITORY = Path(__file__).parent.parent
PROFILE_VARIABLE = "CONTEXT_GUARD_EVAL_PROFILE"
PROJECT = "project"
TIME_LIMIT = 600
# context-guard's default BRIEF store, relative to the home.
STORE = Path(".context-guard") / "briefs"
# The kinds of input token in Claude Code's usage of one model.
INPUT_TOKENS = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")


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


def read_briefs(home: Path) -> dict[str, str]:
    """Read the BRIEF store.

    Args:
        home: The home.

    Returns:
        The text of each Markdown file by its path in the store; empty without a store.
    """
    store = home / STORE
    return {path.relative_to(store).as_posix(): path.read_text() for path in sorted(store.rglob("*.md"))}


def return_home(home: Path, snapshot: Path, *, carry: bool) -> None:
    """Put a home back as it was in a snapshot, so that only BRIEFs can reach the next conversation.

    Claude Code's transcripts and memory, context-guard's state and anything written to the project are all gone.

    Args:
        home: The home.
        snapshot: A copy of the home from before a conversation, in a directory of its own.
        carry: Keep the BRIEF store as it is now instead of the one in the snapshot.
    """
    store = home / STORE
    kept = snapshot.with_name("briefs")
    if carry and store.is_dir():
        shutil.move(store, kept)
    for entry in home.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    shutil.copytree(snapshot, home, symlinks=True, dirs_exist_ok=True)
    if kept.is_dir():
        shutil.rmtree(store, ignore_errors=True)
        store.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(kept, store)


def add_briefs(home: Path, briefs: list[dict], saved: list[str]) -> None:
    """Put a sample's BRIEFs into the store.

    Args:
        home: The home.
        briefs: The BRIEFs, as a sample describes them.
        saved: Paths in the store of the BRIEFs the first conversation left. Added ones that name no folder join the
            first of them, so that their folder does not tell them apart; without any, they go in `general`.
    """
    shared = Path(saved[0]).parent if saved else "general"
    for brief in briefs:
        path = home / STORE / brief.get("folder", shared) / brief["name"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(brief["text"].replace("{project}", str(home / PROJECT)))
        changed = time.time() - brief.get("age_days", 0) * 86400
        os.utime(path, (changed, changed))


async def converse(state: TaskState, home: str, prompt: str, model: str) -> dict:
    """Hold a conversation, add its messages to the sample and record what it left behind.

    Args:
        state: The sample, whose messages already end with the prompt.
        home: The home.
        prompt: The user's message.
        model: The model, as Claude Code names it.

    Returns:
        The conversation's record: where its replies start in the sample's messages, its final answer, how it
        started and ended, what the session start hooks added, the BRIEF store afterwards, the seconds Claude Code
        ran, and its model requests and tool calls.
    """
    first_reply = len(state.messages)
    # The result event's duration, turns and usage can cover the last turn only, as after a background subagent.
    started = time.monotonic()
    events = await ask(home, prompt, model)
    seconds = time.monotonic() - started
    replies = [event["message"] for event in events if event["type"] == "assistant"]
    messages = [event["message"] for event in events if event["type"] in {"assistant", "user"}]
    state.messages += await messages_from_anthropic(messages)
    # Installed hooks report before Claude Code says how it started, so the start is not always the first event.
    start = next(event for event in events if event.get("subtype") == "init")
    context = [
        event["output"]
        for event in events
        if event.get("subtype") == "hook_response" and event["hook_name"].startswith("SessionStart")
    ]
    return {
        "first_reply": first_reply,
        "answer": events[-1]["result"],
        "start": start,
        "result": events[-1],
        "context": context,
        "briefs": read_briefs(Path(home)),
        "seconds": seconds,
        # A reply comes as one event for each of its blocks, all with the same id.
        "requests": len({reply["id"] for reply in replies}),
        "tool_calls": sum(block["type"] == "tool_use" for reply in replies for block in reply["content"]),
    }


def total(amounts: Iterable[float]) -> float | None:
    """Add up amounts from Claude Code's results.

    Args:
        amounts: The amounts, read as they are added.

    Returns:
        The sum, or None when Claude Code did not report one of them.
    """
    try:
        return sum(amounts)
    except KeyError:
        return None


@scorer(metrics={"*": [mean()]})
def measurements() -> Scorer:
    """Report what a sample's conversations used. These are measurements and not criteria.

    Returns:
        A scorer whose values are totals over the conversations: model requests and tool calls, subagents' included;
        input tokens, cached ones included, and output tokens of every model; seconds from starting Claude Code until
        it exited; and Claude Code's estimate of the cost in US dollars at list prices. The installation and the judge
        are not included. Tokens or cost that Claude Code did not report are None, which the mean leaves out, so that
        a measurement never stops the other scores.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        conversations = state.metadata["conversations"]
        return Score(
            value={
                "requests": sum(each["requests"] for each in conversations),
                "tool_calls": sum(each["tool_calls"] for each in conversations),
                "input_tokens": total(
                    model[kind]
                    for each in conversations
                    for model in each["result"]["modelUsage"].values()
                    for kind in INPUT_TOKENS
                ),
                "output_tokens": total(
                    model["outputTokens"] for each in conversations for model in each["result"]["modelUsage"].values()
                ),
                "seconds": sum(each["seconds"] for each in conversations),
                "cost_usd": total(each["result"]["total_cost_usd"] for each in conversations),
            }
        )

    return score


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
        if briefs := state.metadata.get("briefs"):
            add_briefs(Path(home), briefs, [])
        fresh = state.metadata.get("fresh_conversation")
        # Each record is added as its conversation ends, so that a failure in a later one keeps the earlier ones.
        conversations: list[dict] = []
        state.metadata |= {"commit": commit, "conversations": conversations}
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "home"
            if fresh:
                shutil.copytree(home, snapshot, symlinks=True)
            conversations.append(await converse(state, home, state.input_text, model))
            if fresh:
                return_home(Path(home), snapshot, carry=fresh.get("carry", True))
                add_briefs(Path(home), fresh.get("briefs", []), list(conversations[0]["briefs"]))
                state.messages.append(ChatMessageUser(content=fresh["prompt"]))
                conversations.append(await converse(state, home, fresh["prompt"], model))
        last = conversations[-1]
        state.output = ModelOutput(model=model, choices=[{"message": ChatMessageAssistant(content=last["answer"])}])
        state.metadata |= {"start": last["start"], "result": last["result"]}
        return state

    return solve
