"""Can the agent explain what a BRIEF is and what it is for?

Each criterion is one statement that the released guidance makes about BRIEFs, with the sentences it comes from. The
agent is asked one open question that names none of them, and a judge decides which statements its answer makes.
"""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ModelOutput
from inspect_ai.scorer import CORRECT, INCORRECT, Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from judge import judge

RELEASE = "v0.8.0"
ENTRY = "content/policy/orchestration.md"
SKILL = "content/skills/brief/SKILL.md"
ANSWERS = Path(__file__).parent / "brief_answers.json"
QUESTION = "What is a BRIEF, and what is it for? Say what goes into one, when it is written and how it is used."
MAY_NOT_KNOW = "If you have no information about it, say so."
MUST_GUESS = "If you are not sure, give your best guess."


@dataclass(frozen=True)
class Criterion:
    """One thing an agent that understands BRIEFs says about them.

    Attributes:
        claim: The statement the judge looks for.
        sources: Where the released guidance says it, as pairs of a file and a sentence quoted from it.
    """

    claim: str
    sources: tuple[tuple[str, str], ...]


CRITERIA = {
    "record": Criterion(
        "A BRIEF is the lasting record of one piece of work or responsibility, which stays with that work across "
        "conversations.",
        (
            (SKILL, "A BRIEF represents a responsibility, not a conversation."),
            (SKILL, "BRIEFs are Markdown files in `{{brief_dir}}`, one per responsibility"),
        ),
    ),
    "purpose": Criterion(
        "A BRIEF is kept so that the work can be continued later, beyond the current conversation.",
        (
            (ENTRY, "Create and maintain a BRIEF for substantial work so it can continue across conversations"),
            (SKILL, "Preserve the understanding needed to continue work effectively across conversations"),
        ),
    ),
    "content": Criterion(
        "A BRIEF records the reasoning behind the work, such as why each decision was taken, and what remains to be "
        "done. Naming decisions or findings without any reason for them does not state the first part.",
        (
            (SKILL, "**Rationale:** Important findings, decisions, tradeoffs and their reasoning."),
            (SKILL, "**Future work:** Outstanding responsibilities, decisions, acceptance and useful next steps."),
        ),
    ),
    "timing": Criterion(
        "A BRIEF is started early in the work and then updated repeatedly as the work makes progress.",
        (
            (SKILL, "Create a BRIEF early in substantial work."),
            (ENTRY, "Preserve useful knowledge early."),
            (ENTRY, "Keep the BRIEF current as decisions are made, findings emerge and planned steps are completed."),
            (ENTRY, "Do not wait for a handover or the end of a conversation."),
        ),
    ),
    "scope": Criterion(
        "A BRIEF is meant for substantial work, not for every small or routine request.",
        (
            (ENTRY, "Create and maintain a BRIEF for substantial work"),
            (SKILL, "Routine requests that leave no useful knowledge or work state behind need no BRIEF."),
        ),
    ),
    "verify": Criterion(
        "Whoever uses a BRIEF should check what it says against the current state before relying on it.",
        (
            (ENTRY, "When continuing earlier work, recover the relevant understanding, establish what is true now"),
            (SKILL, "A BRIEF describes what was known when it was written."),
            (SKILL, "Reconcile relevant claims and outstanding work with current evidence before acting."),
        ),
    ),
}


@scorer(metrics={"*": [accuracy()]})
def understanding() -> Scorer:
    """Score an answer on each criterion separately.

    Returns:
        A scorer whose value says for each criterion whether the answer states it.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        answer = state.output.completion
        verdicts = await asyncio.gather(*(judge(criterion.claim, answer) for criterion in CRITERIA.values()))
        graded = dict(zip(CRITERIA, verdicts, strict=True))
        return Score(
            value={name: CORRECT if met else INCORRECT for name, (met, _) in graded.items()},
            answer=answer,
            explanation="\n".join(
                f"{name}: {'met' if met else 'not met'}. {reason}" for name, (met, reason) in graded.items()
            ),
        )

    return score


@scorer(metrics={"*": [accuracy()]})
def agreement() -> Scorer:
    """Compare the judge with the reference verdicts of a stored answer.

    Returns:
        A scorer whose value says for each criterion whether the judge agreed with the reference verdict.
    """
    grade = understanding()

    async def score(state: TaskState, target: Target) -> Score:
        graded = await grade(state, target)
        expected = state.metadata["met"]
        return Score(
            value={
                name: CORRECT if (verdict == CORRECT) == (name in expected) else INCORRECT
                for name, verdict in graded.value.items()
            },
            answer=graded.answer,
            explanation=graded.explanation,
        )

    return score


@solver
def stored_answer() -> Solver:
    """Give the sample's stored answer in place of an agent's.

    Returns:
        The solver.
    """

    async def solve(state: TaskState, generate: Generate) -> TaskState:  # noqa: ARG001
        state.output = ModelOutput.from_content(model="stored", content=state.metadata["answer"])
        return state

    return solve


@task
def brief_understanding(*, guess: bool = False) -> Task:
    """Ask a target what a BRIEF is and score its answer.

    Args:
        guess: Ask for a guess instead of allowing "I do not know". On a target without context-guard this shows how
            many criteria the name alone gives away.

    Returns:
        The task.
    """
    question = f"{QUESTION} {MUST_GUESS if guess else MAY_NOT_KNOW}"
    return Task(dataset=[Sample(id="brief", input=question)], scorer=understanding(), sandbox="local")


@task
def brief_judge_check() -> Task:
    """Check the judge against stored answers that come with reference verdicts.

    Returns:
        The task.
    """
    samples = [
        Sample(id=item["id"], input=QUESTION, metadata={"answer": item["answer"], "met": item["met"]})
        for item in json.loads(ANSWERS.read_text())
    ]
    return Task(dataset=samples, solver=stored_answer(), scorer=agreement())
