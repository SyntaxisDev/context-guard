"""OpenCode hooks: `python hooks.py <event>` reads what `plugin.js` reports on stdin and prints the response.

`step` runs before each model step and returns the text to add to the conversation; `permission` runs when
OpenCode is about to ask the user and can allow the use of the BRIEF store. Every failure path prints `{}`
(fail open).
"""

import os
import sys
from collections.abc import Mapping
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from adapters.opencode import mapping, permissions, tools
from core import config as config_mod, hook, instructions, policy, state as state_mod
from core.observation import COMPACT, PASS, PROMPT, SESSION, TOOL, Decision, Observation

RUNTIME = mapping.RUNTIME
ADAPTER_CONFIG = Path(__file__).resolve().parent / "config.json"
TEXT_FIELDS = ("sessionID", "parentID", "cwd", "action", "command")


def check_payload(payload: dict[str, object]) -> None:
    """Reject payloads whose fields the hook cannot interpret.

    Args:
        payload: Decoded payload object.

    Raises:
        ValueError: A known text field is not text.
    """
    for field in TEXT_FIELDS:
        value = payload.get(field)
        if value is not None and not config_mod.valid_text(value):
            msg = f"{field} must be text"
            raise ValueError(msg)


def last_step(config: dict, home: Path, session: str) -> dict | None:
    """Read what the session's previous step recorded.

    Args:
        config: Loaded OpenCode adapter configuration.
        home: Home directory holding the session state.
        session: The session id.

    Returns:
        The ids of the `message` and `compaction` it handled, or None before the session's first step.
    """
    path = config_mod.state_dir(config, home, RUNTIME) / f"{state_mod.session_key(RUNTIME, session)}.json"
    return state_mod.validated(state_mod.read_json(path)).get("adapter")


def step_event(payload: dict[str, object], seen: dict | None) -> str:
    """Name what one step means to the session.

    Args:
        payload: The step payload.
        seen: What the session's previous step recorded, or None before its first step.

    Returns:
        TOOL in a subagent, SESSION on a session's first step, COMPACT on the first step after a compaction,
        PROMPT on the first step for new input, otherwise TOOL.
    """
    if payload.get("parentID"):
        return TOOL
    if seen is None:
        return SESSION
    compaction = tools.text(tools.record(payload.get("compaction")).get("id"))
    if compaction and compaction != seen.get("compaction"):
        return COMPACT
    return PROMPT if payload.get("first") is True else TOOL


def observe(payload: dict[str, object], seen: dict | None, config: dict, home: Path) -> Observation:
    """Translate one step into an observation.

    Args:
        payload: The step payload, already checked.
        seen: What the session's previous step recorded, or None before its first step.
        config: Loaded OpenCode adapter configuration.
        home: Home directory that the BRIEF store resolves against.

    Returns:
        The observation. It reports the last message's tool calls unless an earlier step did, and no tokens
        when that message is older than the last compaction, which its usage does not reflect.
    """
    last, compaction = (tools.record(payload.get(name)) for name in ("last", "compaction"))
    limit = tools.record(payload.get("limit"))
    subagent = bool(payload.get("parentID"))
    fresh = seen is None or last.get("id") != seen.get("message")
    live = (tools.count(last.get("created")) or 0) > (tools.count(compaction.get("created")) or 0)
    return Observation(
        RUNTIME,
        payload.get("sessionID") or "",
        step_event(payload, seen),
        tokens=tools.context_tokens(last.get("tokens")) if live and not subagent else None,
        window=min(filter(None, (tools.count(limit.get(name)) for name in ("input", "context"))), default=None),
        model=tools.text(last.get("model")),
        is_subagent=subagent,
        cwd=payload.get("cwd") or "",
        tools=tools.completed(last, config_mod.brief_dir(config, home)) if fresh else (),
    )


def handled(payload: dict[str, object]) -> dict[str, str | None]:
    """Name what a step handles, for the session's next step to compare with.

    Args:
        payload: The step payload.

    Returns:
        The ids of its last `message` and `compaction`, each None when there is none.
    """
    return {
        name: tools.text(tools.record(payload.get(field)).get("id"))
        for name, field in (("message", "last"), ("compaction", "compaction"))
    }


def respond(decision: Decision) -> dict[str, object]:
    """Render a decision as the response the plugin reads.

    Args:
        decision: The decision to render.

    Returns:
        The message as `text`, or `{}` when the decision passes.
    """
    return {} if decision.kind == PASS or not decision.message else {"text": decision.message}


def load_config(home: Path, environ: Mapping[str, str] | None = None) -> dict:
    """Load the OpenCode configuration: defaults, adapter config, user config, environment.

    Args:
        home: Home directory holding the user configuration.
        environ: Environment overrides; None reads the process environment.

    Returns:
        The merged configuration.
    """
    return config_mod.load_config(config_mod.sources_for(RUNTIME, home, ADAPTER_CONFIG), environ)


def answer_step(payload: dict[str, object], config: dict, home: Path, environ: Mapping[str, str]) -> dict[str, object]:
    """Evaluate one model step.

    Args:
        payload: The step payload, already checked.
        config: Loaded OpenCode adapter configuration.
        home: Home directory of the context-guard install.
        environ: Environment that selects the OpenCode profile.

    Returns:
        The text to add to the conversation, or `{}`.
    """
    session = payload.get("sessionID") or ""

    def contribute(obs: Observation, state: dict) -> policy.Contribution:
        """Record what this step handled, which a failed or late hook leaves for the next step.

        Args:
            obs: The observation being answered.
            state: Locked session state.

        Returns:
            A packaged plugin's offer of the persistent guidance, when it is due.
        """
        state["adapter"] = handled(payload)
        return instructions.contribution(
            obs, home, KIT, lambda: mapping.instructions_entry(home, mapping.profile_dir(home, environ))
        )

    obs = observe(payload, last_step(config, home, session), config, home)
    return hook.evaluate(obs, config, home, respond, lambda response: "text" in response, contribute)


def answer_permission(
    payload: dict[str, object], config: dict, home: Path, _environ: Mapping[str, str]
) -> dict[str, object]:
    """Answer one permission question that OpenCode is about to put to the user.

    Args:
        payload: The permission payload, already checked.
        config: Loaded OpenCode adapter configuration.
        home: Home directory of the context-guard install.
        _environ: Unused, as no answer depends on the profile.

    Returns:
        `{"effect": "allow"}` for the use of the BRIEF store while `brief_access.enabled` is set, otherwise
        `{}`, which leaves the question to the user.
    """
    enabled = config["brief_access"]["enabled"]
    if enabled and permissions.allowed(payload, config_mod.brief_dir(config, home), KIT):
        return {"effect": "allow"}
    return {}


ANSWERS = {mapping.STEP: answer_step, mapping.PERMISSION: answer_permission}


def handle(event_name: str, payload: object, config: dict, home: Path, environ: Mapping[str, str]) -> dict[str, object]:
    """Check and answer one hook call.

    Invalid payload fields raise ValueError from `check_payload`; `run` turns that into a pass.

    Args:
        event_name: Event from the command line.
        payload: Decoded stdin JSON of the hook call.
        config: Loaded OpenCode adapter configuration.
        home: Home directory of the context-guard install.
        environ: Environment that selects the OpenCode profile.

    Returns:
        The response; `{}` for unknown events and non-object payloads.
    """
    if event_name not in ANSWERS or not isinstance(payload, dict):
        return {}
    check_payload(payload)
    return ANSWERS[event_name](payload, config, home, environ)


def run(event_name: str, payload: object, home: Path, environ: Mapping[str, str] | None = None) -> dict[str, object]:
    """Answer one hook call, failing open.

    Args:
        event_name: Event from the command line.
        payload: Decoded stdin JSON of the hook call.
        home: Home directory of the context-guard install.
        environ: Environment overrides; None reads the process environment.

    Returns:
        The response, or `{}` for foreign homes and unreadable configuration, state or payloads.
    """
    environment = os.environ if environ is None else environ
    return hook.guarded(
        KIT, lambda: handle(event_name, payload, load_config(home, environment), home, environment), {}, environ
    )


def main(argv: list[str] | None = None) -> None:
    """Run the hook process: argv names the event, stdin holds the payload, stdout gets one response.

    Args:
        argv: Command-line arguments after the script; None reads `sys.argv`.
    """
    hook.main(KIT, sys.argv[1:] if argv is None else argv, run)


if __name__ == "__main__":
    main()
