"""Run one case once: a fresh home, the unmodified CLI, and the evidence it leaves."""

import contextlib
import os
import shutil
import signal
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


def credential(target: Target, *, allow_paid: bool) -> str | None:
    """Check that a target may be used and read its credential.

    Args:
        target: The target.
        allow_paid: Whether the caller authorized inference that costs money.

    Returns:
        The credential, or None for a target without one.

    Raises:
        CatalogError: If the target is paid and not authorized, or its credential is missing.
    """
    if target.paid and not allow_paid:
        msg = f"target {target.name} costs money; authorize it with `-T allow_paid=true`"
        raise CatalogError(msg)
    if target.key_env and not os.environ.get(target.key_env):
        msg = f"target {target.name} needs a credential in {target.key_env}"
        raise CatalogError(msg)
    return os.environ[target.key_env] if target.key_env else None


def _stop(process: subprocess.Popen[bytes], run: Path) -> None:
    """Stop a session and what it left running.

    Runtimes give the commands they start process groups of their own, so those are found by working directory.
    Outside macOS only the session's own group is stopped, because the machine itself is disposable there.

    Args:
        process: The session, started as a group leader.
        run: The run's directory.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):  # the group has already ended
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    if sys.platform != "darwin":
        return
    argv = ["/usr/sbin/lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpn"]
    listing = subprocess.run(argv, capture_output=True, text=True, check=False).stdout  # noqa: S603
    pid = 0
    for line in listing.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and Path(line[1:]).is_relative_to(run):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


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
    deadline, stop = time.monotonic() + case.seconds, EXITED
    with (run / "out").open("wb") as out, (run / "err").open("wb") as err:
        process = subprocess.Popen(  # noqa: S603
            argv, cwd=cwd, env=environment, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True
        )
        try:
            while process.poll() is None and stop == EXITED:
                time.sleep(POLL_SECONDS)
                if time.monotonic() > deadline:
                    stop = TIME_LIMIT
                elif len(recording.exchanges) >= case.requests:
                    stop = REQUEST_LIMIT
        finally:
            _stop(process, run)
    return stop


def execute(
    case: Case, arm: Arm, target: Target, key: str | None = None, cli: str | None = None
) -> tuple[Evidence, list[str]]:
    """Run a case with one version of context-guard against one target.

    The disposable directory is removed afterwards; the evidence is all that remains.

    Args:
        case: The case.
        arm: The version to install.
        target: Where model requests go.
        key: The target's credential.
        cli: The Claude Code executable, or None to find it on PATH.

    Returns:
        The evidence and the faults that keep it from saying anything about behaviour.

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
        write_tree(workspace, case.files)
        make_repository(workspace, home, case.previous, case.commits)
        with recorder(target, key) as (port, recording):
            arguments, extra = claude.launch(run, case, target, port)
            environment = {"PATH": SYSTEM_PATH, "HOME": str(home), "TMPDIR": str(run / "tmp"), "TERM": "dumb"}
            environment |= {"LANG": "en_US.UTF-8", "SHELL": "/bin/zsh", **extra}
            readable = (binary.parent, Path(sys.base_prefix))
            argv = confine.command([str(binary), *arguments], run, readable, port)
            started = time.monotonic()
            stop = _supervise(argv, workspace, environment, run, case, recording)
            seconds = round(time.monotonic() - started)
        output, errors = ((run / name).read_text(errors="replace") for name in ("out", "err"))
        stream = claude.events(output)
        store = home / BRIEFS
        result = case.evidence(
            files=read_tree(workspace),
            answer=claude.answer(stream),
            briefs=read_tree(store, "*.md") if store.is_dir() else {},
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
            home=home,
            installed=bool(arm.commit),
            first_request=recording.first_request,
            stream=stream,
            stop=stop,
            errors=errors,
            exchanges=recording.exchanges,
        )
        return result, faults
    finally:
        shutil.rmtree(run, ignore_errors=True)
