"""The Inspect task: selected cases, once per version of context-guard.

Inspect runs the samples and keeps the logs, the viewer, repeats, retries and rescoring. A fault of the
environment is a sample error and never a verdict, so `inspect eval-retry` repeats it.
"""

import asyncio
import dataclasses
import threading

import cases as catalogue
import targets
from arms import Arm
from evidence import Evidence
from inspect_ai import Epochs, Task, task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Score, Scorer, Target, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import concurrency
from run import conditions, execute

EVIDENCE = "evidence"


class EnvironmentFaultError(RuntimeError):
    """The run says nothing about behaviour."""


def _listed(value: str | list[str]) -> list[str]:
    """Read a task argument that Inspect passes as text or, with commas, as a list.

    Args:
        value: The argument.

    Returns:
        Its values.
    """
    return [item for item in (value.split(",") if isinstance(value, str) else value) if item]


@solver
def session(target: str) -> Solver:
    """Run each sample's case in the real CLI.

    Args:
        target: Name of the model target.

    Returns:
        The solver.
    """
    known, place = catalogue.load(), targets.load(target)

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        case, arm = known[state.metadata["case"]], Arm(state.metadata["arm"], state.metadata["commit"])
        cancel = threading.Event()
        async with concurrency(f"target-{place.name}", place.parallel):
            try:
                run = await asyncio.to_thread(execute, case, arm, place, cancel)
            finally:
                cancel.set()  # an interrupted evaluation does not wait for the time limit
        state.store.set(EVIDENCE, dataclasses.asdict(run))
        state.output = ModelOutput.from_content(place.model, run.answer)
        if run.faults:
            raise EnvironmentFaultError("; ".join(run.faults))
        return state

    return solve


@scorer(metrics=[])
def check() -> Scorer:
    """Judge stored evidence with the case's current check. Needs no model and no runtime.

    Returns:
        The scorer.
    """
    known = catalogue.load()

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        stored = state.store.get(EVIDENCE)
        if stored is None or stored["faults"]:
            return Score.unscored(reason="the run failed before it could say anything about behaviour")
        run = Evidence(**stored)
        case = known.get(run.case)
        if case is None or case.inputs != run.inputs:
            return Score.unscored(reason=f"the case {run.case} changed since this run; run it again")
        found = await asyncio.to_thread(case.judge, run)
        reasons = "\n".join(f"{name}: {item.verdict}, {item.reason}" for name, item in found.items())
        return Score(
            value={name: item.verdict for name, item in found.items()},
            answer=run.answer,
            explanation=f"{reasons}\n\n{run.diff()}",
            metadata={"check": case.check, "criteria": case.criteria},
        )

    return score


@task
def behaviour(
    cases: str | list[str] = "",
    changed: str = "",
    arms: str | list[str] = "none,HEAD",
    target: str = "local",
) -> Task:
    """Run selected cases once per arm; Inspect's `--epochs` repeats them.

    Args:
        cases: Case names or globs; required unless `changed` is given.
        changed: A git revision, to keep only the cases that changes since then concern.
        arms: Versions to compare: `none` for no context-guard, or a git revision.
        target: Name of a target in `targets.toml`.

    Returns:
        The task.
    """
    place = targets.load(target)
    place.credential()  # refuse before anything starts
    patterns = _listed(cases) or (["*"] if changed else [])
    chosen = catalogue.select(catalogue.load(), patterns, catalogue.changed_since(changed) if changed else None)
    versions = [Arm.parse(label) for label in _listed(arms)]
    samples = [
        Sample(
            id=f"{case.name}/{arm.name}",
            input=case.prompt,
            metadata={
                "case": case.name,
                "arm": arm.label,
                "commit": arm.commit,
                "criteria": case.criteria,
                "conditions": conditions(case, place),
            },
        )
        for case in chosen
        for arm in versions
    ]
    return Task(
        dataset=MemoryDataset(samples),
        solver=session(target),
        scorer=check(),
        epochs=Epochs(1, "mode"),
        fail_on_error=False,
    )
