"""Genie prompt services bound to a provider that never makes a model call.

Genie declares the optional runner as a runtime limit (docs/genie.md#unsupported): its CLI
cannot make isolated, model-pinned calls. The hook and worker entry points still require
`services`, so it binds the shared prompt services to a provider whose executable does not
resolve on PATH and whose answer is always None. Every classifier, planner and calibration
call therefore returns None, and prompts pass on unchanged.
"""

from pathlib import Path

from core.runner import service
from core.runner.provider import Invocation, Provider

RUNTIME = "genie"
EXECUTABLE = "context-guard-genie-runner-unavailable"
ADAPTER_DIR = Path(__file__).resolve().parent


def command(program: str, _model: str, _prompt: str, _scratch: Path, _schema: dict | None) -> Invocation:
    """Build a bare call to the placeholder program, as the `Provider.command` contract requires.

    Args:
        program: The resolved placeholder path; `EXECUTABLE` is not expected on PATH.
        _model: The requested model; unused.
        _prompt: The prompt text; unused.
        _scratch: The run's scratch directory; unused.
        _schema: The requested answer schema; unused.

    Returns:
        An invocation of `program` with no arguments or input.
    """
    return Invocation([program])


def answer(_stdout: str, _scratch: Path) -> None:
    """Report no answer for any run, so model calls fail open.

    Args:
        _stdout: The run's standard output; unused.
        _scratch: The run's scratch directory; unused.
    """


def provider(_config: dict) -> Provider:
    """Build the unavailable provider.

    Args:
        _config: The merged configuration; unused.

    Returns:
        A provider whose executable does not resolve on PATH and whose answer is always None.
    """
    return Provider(EXECUTABLE, command, answer)


def services(home: Path) -> service.Services:
    """Build Genie's prompt services.

    Args:
        home: The home directory that config, state and handoff paths resolve against.

    Returns:
        The services bound to the unavailable provider and the cheap tier's `model`.
    """
    return service.build(RUNTIME, home, ADAPTER_DIR, provider, "model")
