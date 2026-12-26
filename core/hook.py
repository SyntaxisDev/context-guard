"""The hook sequence every adapter shares: process entry, fail-open guard and evaluation.

Adapters pass their native pieces as callables: payload parsing happens before `evaluate`,
`respond` renders a Decision as the native response, and `delivered` says whether that
response handed the message to the model.
"""

import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import BinaryIO

from core import config as config_mod, deadline, policy, state as state_mod
from core.observation import COMPACT, SESSION, Decision, Observation


def read_payload(stream: BinaryIO) -> object:
    """Read one JSON hook payload, failing open.

    Args:
        stream: The hook's standard input.

    Returns:
        The decoded payload, or None when it cannot be read or decoded.
    """
    try:
        return json.load(stream)
    except OSError, ValueError, UnicodeError:
        return None


def guarded(kit: Path, work: Callable[[], dict], fallback: dict, environ: Mapping[str, str] | None = None) -> dict:
    """Run a hook's work unless it must stand aside, failing open.

    Foreign homes pass before configuration or state is read; unreadable configuration,
    state or telemetry fails open.

    Args:
        kit: Directory the running hook code lives in.
        work: Produces the native response.
        fallback: The native pass response.
        environ: Environment to read; None reads the process environment.

    Returns:
        The response from `work`, or `fallback` for foreign homes, ValueError and OSError.
    """
    environment = os.environ if environ is None else environ
    if config_mod.foreign_home(kit, environment):
        return fallback
    try:
        return work()
    except ValueError, OSError:
        return fallback


def evaluate(
    obs: Observation,
    config: dict,
    home: Path,
    respond: Callable[[Decision], dict],
    delivered: Callable[[dict], bool],
    contribute: Callable[[Observation, dict], policy.Contribution] | None = None,
    hold: Callable[[Decision, dict], None] | None = None,
) -> dict:
    """Prune on session start, then decide, compose and answer in the policy transaction.

    Args:
        obs: The observation from the adapter's payload.
        config: Loaded configuration.
        home: Home directory the hook acts on.
        respond: Renders a composed decision as the native response, without side effects.
        delivered: Tells whether a native response hands the decision's message to the model.
        contribute: Reads the locked session state and returns the adapter's context contribution.
        hold: Changes the locked state for the composed decision, before the transaction commits; it cannot
            change the decision.

    Returns:
        The native response.
    """
    if obs.event in (SESSION, COMPACT) and not obs.is_subagent:
        state_mod.prune(config_mod.state_dir(config, home, obs.runtime), config["paths"]["prune_days"])
    _, response = policy.evaluate(
        obs,
        config,
        home,
        delivery=policy.Delivery(respond, delivered),
        contribute=contribute,
        hold=hold,
    )
    return response


def main(kit: Path, argv: list[str], run: Callable[[str, object, Path], dict]) -> None:
    """The process boundary: stdin read inside the deadline, one printed response.

    The pass response of every runtime is an empty object.

    Args:
        kit: Directory the running hook code lives in.
        argv: Command-line arguments after the program name; the first names the hook event.
        run: Answers an event name, its payload and the home with the native response.
    """
    home = config_mod.resolve_home(kit)
    event = argv[0] if argv else ""
    response = deadline.boundary(
        lambda: deadline.run_within(lambda: run(event, read_payload(sys.stdin.buffer), home), {}), {}, event
    )
    print(json.dumps(response), flush=True)
