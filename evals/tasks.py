"""The Inspect tasks. Inspect supplies execution, logs, the viewer, retries and rescoring.

Infrastructure faults are sample errors and never verdicts, so `inspect eval-retry` repeats them and no
count includes them.
"""

import asyncio
import dataclasses
import hashlib
import json
from collections import Counter
from typing import Any

import catalog
from arms import RELEASE, Arm
from evidence import Evidence
from inspect_ai import Task, task
from inspect_ai.dataset import MemoryDataset, Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import Metric, SampleScore, Score, Scorer, Target as Expected, metric, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import concurrency
from run import credential, execute

EVIDENCE = "evidence"


class EnvironmentFaultError(RuntimeError):
    """The run says nothing about behaviour."""


def listed(value: str | list[str]) -> list[str]:
    """Read a task argument that Inspect passes as text or, with commas, as a list.

    Args:
        value: The argument.

    Returns:
        Its values.
    """
    return [item for item in (value.split(",") if isinstance(value, str) else value) if item]


def judgeable(stored: dict[str, Any] | None, known: catalog.Catalog) -> tuple[catalog.Case, Evidence]:
    """Read stored evidence that may still receive a verdict.

    Args:
        stored: What the log holds, or None when the run failed before there was any.
        known: The current catalogue.

    Returns:
        The case and the evidence.

    Raises:
        CatalogError: If the run says nothing about behaviour, or answered an earlier version of the case.
    """
    if stored is None:
        msg = "the run left no evidence"
        raise catalog.CatalogError(msg)
    run = Evidence.load(stored)
    if run.faults:
        raise catalog.CatalogError("; ".join(run.faults))
    case = known.cases.get(run.case_id)
    if case is None or case.digest != run.case_digest:
        msg = f"{run.case_id} changed since this run; run it again"
        raise catalog.CatalogError(msg)
    return case, run


def identity(case: catalog.Case, arm: Arm, target: catalog.Target) -> str:
    """Name a sample after everything it depends on.

    Inspect reuses finished samples by this name when it retries an evaluation. A moved branch, an edited case or
    another endpoint setting changes the name, so runs of different inputs never end up in one comparison.

    Args:
        case: The case.
        arm: The version.
        target: The model target.

    Returns:
        The name.
    """
    inputs = json.dumps([case.digest, arm.commit, dataclasses.asdict(target)], sort_keys=True)
    return f"{case.id}/{arm.label}#{hashlib.sha256(inputs.encode()).hexdigest()[:8]}"


@metric(scores="unreduced")
def tally() -> Metric:
    """Count each outcome per arm. Counts, because a few runs do not support rates.

    Returns:
        The metric.
    """

    def count(scores: list[SampleScore]) -> dict[str, float]:
        found = Counter(f"{(item.sample_metadata or {}).get('arm')}: {item.score.value}" for item in scores)
        return {name: float(number) for name, number in sorted(found.items())}

    return count


@scorer(metrics=[tally()])
def outcome() -> Scorer:
    """Judge stored evidence with the case's check. Needs no model and no runtime.

    Returns:
        The scorer.
    """
    known = catalog.load()

    async def score(state: TaskState, target: Expected) -> Score:  # noqa: ARG001
        try:
            case, run = judgeable(state.store.get(EVIDENCE), known)
        except catalog.CatalogError as error:
            return Score.unscored(reason=str(error))
        finding = await asyncio.to_thread(case.judge, run)
        return Score(
            value=finding.outcome,
            answer=run.answer,
            explanation=f"{finding.reason}\n\n{run.diff()}",
            metadata=run.details.get("diagnostics"),
        )

    return score


@solver
def native(target: str) -> Solver:
    """Run each sample's case in the real CLI.

    Args:
        target: Name of the model target.

    Returns:
        The solver.
    """
    known = catalog.load()
    place = known.targets[target]

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        case = known.cases[state.metadata["case"]]
        arm = Arm(state.metadata["arm"], state.metadata["arm_commit"])
        async with concurrency(f"target-{place.name}", place.parallel):
            run = await asyncio.to_thread(execute, case, arm, place, credential(place))
        state.store.set(EVIDENCE, run.stored())
        state.output = ModelOutput.from_content(place.model, run.answer)
        if run.faults:
            raise EnvironmentFaultError("; ".join(run.faults))
        return state

    return solve


@solver
def replay() -> Solver:
    """Take each sample's evidence from its metadata instead of a run.

    Returns:
        The solver.
    """

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        state.store.set(EVIDENCE, state.metadata[EVIDENCE])
        return state

    return solve


@task
def behaviour(
    case: str | list[str] = "",
    behaviour: str | list[str] = "",
    capability: str | list[str] = "",
    changed: str = "",
    arms: str | list[str] = RELEASE,
    target: str = "local",
) -> Task:
    """Run selected cases once per arm; Inspect's `--epochs` repeats them.

    Args:
        case: Case ids; several widen the selection.
        behaviour: Behaviour ids.
        capability: Capabilities.
        changed: A git revision: only cases affected since then.
        arms: Versions to compare: `none` or a git revision.
        target: Name of a target in `targets.toml`.

    Returns:
        The task.

    Raises:
        CatalogError: If the catalogue is broken, the selection is empty or the target is not usable.
    """
    known = catalog.load()
    if broken := catalog.problems(known):
        raise catalog.CatalogError("\n".join(broken))
    if target not in known.targets:
        msg = f"unknown target {target!r} (known: {', '.join(known.targets)})"
        raise catalog.CatalogError(msg)
    place = known.targets[target]
    credential(place)
    chosen = catalog.select(
        known,
        cases=listed(case),
        behaviours=listed(behaviour),
        capabilities=listed(capability),
        changed=catalog.changed_since(changed) if changed else None,
    )
    if not chosen.cases:
        msg = "the change affects no case"
        raise catalog.CatalogError(msg)
    versions = [Arm.parse(label) for label in listed(arms)]
    samples = [
        Sample(
            id=identity(known.cases[name], arm, place),
            input=known.cases[name].prompt,
            metadata={
                "case": name,
                "case_digest": known.cases[name].digest,
                "arm": arm.label,
                "arm_commit": arm.commit,
                "selected_because": reasons,
            },
        )
        for name, reasons in chosen.cases.items()
        for arm in versions
    ]
    return Task(
        dataset=MemoryDataset(samples),
        solver=native(target),
        scorer=outcome(),
        fail_on_error=False,
        metadata={"model": place.model, "endpoint": place.base_url, "gaps": chosen.gaps},
    )


@task
def calibration() -> Task:
    """Judge the hand-written examples of every case. Needs no model and no runtime.

    Returns:
        The task.
    """
    samples = [
        Sample(
            id=f"{case.id}/{name}",
            input=case.prompt,
            target=expected,
            metadata={"arm": "example", "case": case.id, EVIDENCE: run.stored()},
        )
        for case in catalog.load().cases.values()
        for name, (expected, run) in case.examples().items()
    ]
    return Task(dataset=MemoryDataset(samples), solver=replay(), scorer=outcome())
