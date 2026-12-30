"""The Inspect tasks. Inspect supplies execution, logs, the viewer, retries and rescoring.

Infrastructure faults are sample errors and never verdicts, so `inspect eval-retry` repeats them and no
count includes them.
"""

import asyncio
from collections import Counter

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
        run = Evidence.load(state.store.get(EVIDENCE))
        case = known.cases.get(run.case_id)
        if case is None or case.digest != run.case_digest:
            return Score.unscored(reason=f"{run.case_id} changed since this run; run it again")
        finding = await asyncio.to_thread(case.judge, run)
        return Score(
            value=finding.outcome,
            answer=run.answer,
            explanation=f"{finding.reason}\n\n{run.diff()}",
            metadata=run.details.get("diagnostics"),
        )

    return score


@solver
def native(target: str, *, allow_paid: bool) -> Solver:
    """Run each sample's case in the real CLI.

    Args:
        target: Name of the model target.
        allow_paid: Whether inference that costs money is authorized.

    Returns:
        The solver.
    """
    known = catalog.load()
    place = known.targets[target]

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        case, arm = known.cases[state.metadata["case"]], Arm.parse(state.metadata["arm"])
        async with concurrency(f"target-{place.name}", place.parallel):
            key = credential(place, allow_paid=allow_paid)
            run, faults = await asyncio.to_thread(execute, case, arm, place, key)
        state.store.set(EVIDENCE, run.stored())
        state.output = ModelOutput.from_content(place.model, run.answer)
        if faults:
            raise EnvironmentFaultError("; ".join(faults))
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
    allow_paid: bool = False,  # noqa: FBT001, FBT002 - Inspect passes task arguments by name
) -> Task:
    """Run selected cases once per arm; Inspect's `--epochs` repeats them.

    Args:
        case: Case ids; several widen the selection.
        behaviour: Behaviour ids.
        capability: Capabilities.
        changed: A git revision: only cases affected since then.
        arms: Versions to compare: `none` or a git revision.
        target: Name of a target in `targets.toml`.
        allow_paid: Authorize inference that costs money.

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
    credential(known.targets[target], allow_paid=allow_paid)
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
            id=f"{name}/{arm.label}",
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
    place = known.targets[target]
    return Task(
        dataset=MemoryDataset(samples),
        solver=native(target, allow_paid=allow_paid),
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
