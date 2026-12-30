"""Run one case once: a fresh home, the unmodified CLI, and the evidence it leaves."""

import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import claude
import confine
from arms import SYSTEM_PATH, Arm, make_repository, runs_directory
from catalog import Case, CatalogError, Target
from evidence import EXITED, Evidence, read_tree, write_tree
from recorder import Recording, recorder

TIME_LIMIT = "time limit"
REQUEST_LIMIT = "request limit"
POLL_SECONDS = 0.5
BRIEFS = Path(".context-guard") / "briefs"
PAID = "CONTEXT_GUARD_EVALS_PAID"


def credential(target: Target) -> str | None:
    """Check that a target may be used and read its credential.

    Permission to spend money comes from the environment of the current command. Inspect stores task arguments
    in the log and repeats them on a retry, so one of those would authorize later runs too.

    Args:
        target: The target.

    Returns:
        The credential, or None for a target without one.

    Raises:
        CatalogError: If the target is paid and not authorized, or its credential is missing.
    """
    if target.paid and os.environ.get(PAID) != target.name:
        msg = f"target {target.name} costs money; authorize this command with {PAID}={target.name}"
        raise CatalogError(msg)
    if target.key_env and not os.environ.get(target.key_env):
        msg = f"target {target.name} needs a credential in {target.key_env}"
        raise CatalogError(msg)
    return os.environ[target.key_env] if target.key_env else None


def _collect(root: Path, pattern: str = "*") -> dict[str, str]:
    """Read a directory the agent could have replaced.

    Args:
        root: The directory, as an absolute path without links.
        pattern: The file name pattern.

    Returns:
        Contents by relative path; nothing for a missing directory.

    Raises:
        ValueError: If the path now leads elsewhere, which could be outside the run.
    """
    if root.resolve() != root:
        msg = f"{root.name} was replaced by a link"
        raise ValueError(msg)
    return read_tree(root, pattern) if root.is_dir() else {}


def _supervise(
    argv: list[str], cwd: Path, environment: dict[str, str], run: Path, case: Case, recording: Recording
) -> str:
    """Run the CLI until it exits or reaches a limit, then stop everything it started.

    Args:
        argv: The confined command.
        cwd: The workspace.
        environment: The complete environment.
        run: The run's directory, which receives its output.
        case: Supplies the limits.
        recording: The requests made so far.

    Returns:
        `EXITED` or the limit reached.
    """
    deadline = time.monotonic() + case.seconds
    with (run / "out").open("wb") as out, (run / "err").open("wb") as err:
        process = subprocess.Popen(  # noqa: S603
            argv, cwd=cwd, env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True
        )
        try:
            while process.poll() is None and not recording.exhausted and time.monotonic() < deadline:
                time.sleep(POLL_SECONDS)
            finished = process.poll() is not None
        finally:
            confine.stop(process, run)
    if recording.exhausted:
        return REQUEST_LIMIT
    return EXITED if finished else TIME_LIMIT


def execute(case: Case, arm: Arm, target: Target, key: str | None = None, cli: str | None = None) -> Evidence:
    """Run a case with one version of context-guard against one target.

    The disposable directory is removed afterwards; the evidence is all that remains.

    Args:
        case: The case.
        arm: The version to install.
        target: Where model requests go.
        key: The target's credential.
        cli: The Claude Code executable, or None to find it on PATH.

    Returns:
        The evidence, with any faults that keep it from saying anything about behaviour.

    Raises:
        CatalogError: If Claude Code is not installed.
    """
    found = cli or shutil.which("claude")
    if not found:
        msg = "Claude Code is not on PATH"
        raise CatalogError(msg)
    binary = Path(found).resolve()
    run = Path(tempfile.mkdtemp(dir=runs_directory()))
    try:
        home, workspace = run / "home", run / case.project
        for directory in (home / claude.HOME_DIRECTORY, workspace, run / "tmp"):
            directory.mkdir(parents=True)
        arm.install(claude.RUNTIME, home)
        guidance = claude.installed_guidance(home) if arm.commit else None
        write_tree(workspace, case.files)
        make_repository(workspace, home, case.previous, case.commits)
        with recorder(target, key, case.requests) as (port, recording):
            arguments, extra = claude.launch(run, case, target, port, recording.token)
            environment = {"PATH": SYSTEM_PATH, "HOME": str(home), "TMPDIR": str(run / "tmp"), "TERM": "dumb"}
            environment |= {"LANG": "en_US.UTF-8", "SHELL": "/bin/zsh", **extra}
            readable = (binary.parent, Path(sys.base_prefix))
            argv = confine.command([str(binary), *arguments], run, readable, port)
            started = time.monotonic()
            stop = _supervise(argv, workspace, environment, run, case, recording)
            seconds = round(time.monotonic() - started)
        output, errors = ((run / name).read_text(errors="replace") for name in ("out", "err"))
        stream = claude.events(output)
        result = case.evidence(
            files=_collect(workspace),
            answer=claude.answer(stream),
            briefs=_collect(home / BRIEFS, "*.md"),
            actions=claude.actions(stream),
            stop=stop,
            details={
                "diagnostics": {**claude.diagnostics(stream, recording.exchanges), "seconds": seconds},
                "exchanges": recording.exchanges,
                "first_request": recording.first_request,
                "stream": stream,
                "stderr": errors[-4000:],
            },
        )
        faults = claude.faults(
            guidance=guidance,
            first_request=recording.first_request,
            stream=stream,
            stop=stop,
            errors=errors,
            exchanges=recording.exchanges,
        )
        return dataclasses.replace(result, faults=faults)
    finally:
        shutil.rmtree(run, ignore_errors=True)
