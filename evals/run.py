"""Run one case once: a fresh home, the unmodified CLI, and the evidence it leaves."""

import dataclasses
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import claude
import confine
from arms import Arm
from cases import Case, digest
from evidence import CANCELLED, EXITED, REQUEST_LIMIT, TIME_LIMIT, Evidence, read_tree, write_tree
from recorder import Recording, recorder
from targets import Target

POLL_SECONDS = 0.5
BRIEFS = Path(".context-guard") / "briefs"
RUNNER = ("arms.py", "claude.py", "confine.py", "evidence.py", "recorder.py", "run.py")


def conditions(case: Case, target: Target) -> dict[str, Any]:
    """List everything but the arm that a result depends on. Runs that differ here are not comparable.

    Args:
        case: The case.
        target: The model target.

    Returns:
        The conditions by name, as plain data.
    """
    runner = digest(*((Path(__file__).parent / name).read_text() for name in RUNNER))
    return {
        "case": case.name,
        "inputs": case.inputs,
        "target": target.settings(),
        "runtime": f"Claude Code {claude.find()[1]}",
        "runner": runner,
    }


def runs_directory() -> Path:
    """Locate the parent of the disposable directories.

    Agents see this path and send it to the model. It names neither the user nor an evaluation, and it is
    outside `/tmp`, where runtimes and installers apply different rules.

    Returns:
        The directory, created when missing and private to the user.

    Raises:
        PermissionError: If another user owns it or may write to it, and so could replace what a run reads.
    """
    shared = Path("/Users/Shared") if sys.platform == "darwin" else Path.home() / ".cache"
    path = Path(os.environ.get("CONTEXT_GUARD_EVALS_DIR") or shared / "agent-workspaces")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    status = path.stat()
    if status.st_uid != os.getuid() or status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        msg = f"{path} is not yours alone to write; correct it or set CONTEXT_GUARD_EVALS_DIR"
        raise PermissionError(msg)
    return path.resolve()


def _make_repository(workspace: Path, home: Path) -> None:
    """Commit a workspace, with an identity that is nobody's.

    Args:
        workspace: The directory with the project.
        home: The disposable home, which receives the git identity.
    """
    (home / ".gitconfig").write_text(
        "[user]\n\tname = Dev\n\temail = dev@example.invalid\n[init]\n\tdefaultBranch = main\n"
    )
    env = {"HOME": str(home), "PATH": confine.system_path(), "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "Add the project")):
        subprocess.run(["/usr/bin/git", *args], cwd=workspace, env=env, check=True, capture_output=True)  # noqa: S603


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
    argv: list[str], run: Path, case: Case, environment: dict[str, str], recording: Recording, cancel: threading.Event
) -> tuple[str, int, str, str]:
    """Run the CLI until it exits or has to stop, then stop everything it started.

    Its output goes to files without a name, which it cannot replace by a link to something outside the run.

    Args:
        argv: The confined command.
        run: The run's directory.
        case: Supplies the limits and the workspace.
        environment: The complete environment.
        recording: The requests made so far.
        cancel: Set when nobody waits for the result any more.

    Returns:
        `EXITED` or why the run was stopped, the exit status, standard output and standard error.
    """
    deadline = time.monotonic() + case.seconds
    stop = ""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(  # noqa: S603
            argv,
            cwd=run / case.workspace,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            while not stop:
                if recording.exhausted:
                    stop = REQUEST_LIMIT
                elif process.poll() is not None:
                    stop = EXITED
                elif time.monotonic() >= deadline:
                    stop = TIME_LIMIT
                elif cancel.wait(POLL_SECONDS):
                    stop = CANCELLED
        finally:
            confine.stop(process, run)
        for file in (out, err):
            file.seek(0)
        output, errors = (file.read().decode(errors="replace") for file in (out, err))
    return stop, process.returncode, output, errors


def _prepare(run: Path, case: Case, arm: Arm) -> dict[str, str] | None:
    """Create a run's home and project.

    Args:
        run: The run's directory.
        case: The case.
        arm: The version to install.

    Returns:
        The guidance every session of the home has to receive, or None without context-guard.
    """
    home, workspace = run / "home", run / case.workspace
    for directory in (home / claude.HOME_DIRECTORY, workspace, run / "tmp"):
        directory.mkdir(parents=True)
    arm.install(claude.RUNTIME, home)
    write_tree(workspace, case.files)
    _make_repository(workspace, home)
    return claude.installed_guidance(home) if arm.commit else None


def execute(case: Case, arm: Arm, target: Target, cancel: threading.Event | None = None) -> Evidence:
    """Run a case with one version of context-guard against one target.

    The disposable directory is removed afterwards, and one that cannot be removed is an error; the evidence is all
    that remains.

    Args:
        case: The case.
        arm: The version to install.
        target: Where model requests go.
        cancel: Set to end the run early.

    Returns:
        The evidence, with any faults that keep it from saying anything about behaviour.
    """
    key, (binary, _) = target.credential(), claude.find()
    with tempfile.TemporaryDirectory(dir=runs_directory()) as name:
        run = Path(name)
        guidance = _prepare(run, case, arm)
        home, started = run / "home", time.monotonic()
        with recorder(target, key, case.requests) as (port, recording):
            arguments, extra = claude.launch(run, case, target, port, recording.token)
            environment = {"PATH": confine.system_path(), "HOME": str(home), "TMPDIR": str(run / "tmp"), "TERM": "dumb"}
            environment |= {"LANG": "en_US.UTF-8", "SHELL": "/bin/zsh", **extra}
            readable = (binary, Path(sys.base_prefix))  # context-guard's hooks run with this Python
            argv = confine.command([str(binary), *arguments], run, readable, port)
            stop, status, output, errors = _supervise(
                argv, run, case, environment, recording, cancel or threading.Event()
            )
        seconds, stream = round(time.monotonic() - started), claude.events(output)
        result = Evidence(
            case=case.name,
            inputs=case.inputs,
            before=case.files,
            files=_collect(run / case.workspace),
            answer=claude.answer(stream),
            briefs=_collect(home / BRIEFS, "*.md"),
            actions=claude.actions(stream),
            stop=stop,
            summary={**claude.summary(stream, recording.exchanges), "seconds": seconds},
            details={
                "exchanges": recording.exchanges,
                "first_request": recording.first_request,
                "stream": stream,
                "exit_status": status,
                "stderr": errors[-4000:],
            },
        )
        faults = claude.faults(result, guidance)
        return dataclasses.replace(result, faults=faults)
