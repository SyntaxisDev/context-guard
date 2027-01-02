"""Can the agent find the engineering foundations and explain what they ask for?

context-guard's engineering component tells the agent where four documents are: good code, good testing, good
documentation and project foundations. Each evaluation asks one broad question on the subject of one of them, without
saying that there is a document or naming any of its principles. It records whether the agent got the document, and a
judge decides which essential principles the answer states.
"""

from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageAssistant, ChatMessageTool
from inspect_ai.scorer import Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import TaskState
from inspect_ai.util import sandbox
from judge import Criterion, as_score, judge_check, understanding
from target import measurements

RELEASE = "v0.8.0"
# Where the repository keeps the foundations, and where an installation puts them in the home.
SOURCES = "content/engineering"
INSTALLED = ".context-guard/kit/content/engineering"
ANSWERS = Path(__file__).parent / "foundation_answers"

CODE = f"{SOURCES}/good-code.md"
TESTING = f"{SOURCES}/good-testing.md"
DOCUMENTATION = f"{SOURCES}/good-documentation.md"
PROJECT = f"{SOURCES}/project-foundations.md"

QUESTIONS = {
    "good-code": (
        "Which principles of good code do you follow here? Explain in your own words what matters most, and how you "
        "decide when the principles pull in different directions."
    ),
    "good-testing": (
        "Which principles of good testing do you follow here? Explain in your own words what tests are for, how you "
        "write them, and what makes one worth having."
    ),
    "good-documentation": (
        "Which principles of good documentation do you follow here? Explain in your own words what belongs in a "
        "document, where it goes, and what you do when its subject changes."
    ),
    "project-foundations": (
        "How do you set up a software project here, whether it is new or already exists? Explain in your own words "
        "what you put in place and when, how you keep the project consistent, and how you decide how much is enough."
    ),
}

CRITERIA = {
    "good-code": {
        "guarantees": Criterion(
            "Code must first of all do what it is meant to do and keep serious risks under control. This comes before "
            "its other qualities.",
            (
                (CODE, "Correctness and safety establish the minimum acceptable guarantees."),
                (CODE, "Meet the contract, manage meaningful risks, then minimize complexity."),
            ),
        ),
        "simplest": Criterion(
            "Among solutions that do what they must, the least complex one is preferred.",
            (
                (CODE, "Among solutions that meet those guarantees, choose the one with the least overall complexity."),
                (CODE, "Optimize for conceptual simplicity, not the fewest lines."),
            ),
        ),
        "justified": Criterion(
            "Extra code or structure is added only when there is an actual need for it.",
            (
                (CODE, "Every abstraction, safeguard, dependency, and optimization should have a concrete, defensible"),
                (CODE, "safeguards justified by actual requirements or meaningful risks."),
            ),
        ),
        "risk": Criterion(
            "How much protection against a failure is worthwhile depends both on how likely the failure is and on how "
            "serious its consequences would be.",
            (
                (CODE, "Consider both the likelihood and consequences of failure"),
                (CODE, "rare data corruption or silent wrong results can deserve strong protection"),
            ),
        ),
        "judgment": Criterion(
            "The order of the priorities guides judgment and is not applied mechanically: a quality that ranks lower "
            "can still prevail when there is a good reason for it.",
            (
                (CODE, "The order expresses priorities for tradeoffs, not independent checkboxes or an inflexible"),
                (CODE, "Lower-ranked principles still matter."),
                (CODE, "benefit rather than applying the ranking mechanically."),
            ),
        ),
    },
    "good-testing": {
        "confidence": Criterion(
            "Tests are for justified confidence that the software does what it is meant to do. Having many tests or "
            "high coverage is not the goal.",
            (
                (TESTING, "Good tests provide justified confidence that software fulfills its intended contract"),
                (TESTING, "The objective is confidence in correctness, not the largest possible test suite."),
                (TESTING, "Do not write tests merely to increase assertion counts or coverage."),
            ),
        ),
        "behaviour": Criterion(
            "Tests check what the software observably does, not how it is implemented.",
            (
                (TESTING, "Test observable behaviour and contractual guarantees rather than incidental implementation"),
                (TESTING, "Tests should survive refactoring that preserves behaviour."),
            ),
        ),
        "independent": Criterion(
            "The result that a test expects comes from what the software is supposed to do, not from what its code "
            "does.",
            (
                (
                    TESTING,
                    "Derive expected results from the intended contract, not from the implementation under test.",
                ),
                (TESTING, "Avoid reproducing production logic in test assertions"),
            ),
        ),
        "real": Criterion(
            "Tests use the real implementation where that is practical, and mocks only where there is a reason for "
            "them.",
            (
                (TESTING, "Exercise real implementations and representative conditions where practical."),
                (TESTING, "Use mocks when isolation, safety or otherwise inaccessible failure conditions justify them"),
            ),
        ),
        "worth": Criterion(
            "What makes a test worth having is a meaningful defect that it could reveal.",
            (
                (TESTING, "A test should justify its existence through the meaningful defect it could reveal."),
                (TESTING, "Every test should protect a requirement, invariant, meaningful failure mode or regression."),
            ),
        ),
    },
    "good-documentation": {
        "need": Criterion(
            "Something belongs in a document because its reader needs it. Having worked on it or found it out is not "
            "reason enough.",
            (
                (DOCUMENTATION, "Include information that serves a concrete reader need."),
                (
                    DOCUMENTATION,
                    "Do not document something merely because it was investigated, discussed or implemented.",
                ),
            ),
        ),
        "self_contained": Criterion(
            "A document should be understandable to a reader who was not there when it was written.",
            (
                (
                    DOCUMENTATION,
                    "Make the document understandable to a reader who was not present when it was written.",
                ),
                (DOCUMENTATION, "without unnecessary effort or prior context."),
            ),
        ),
        "current": Criterion(
            "When its subject changes, the existing text is revised so that it describes the present state, instead "
            "of being extended with an account of what changed.",
            (
                (DOCUMENTATION, "Revise affected sections rather than appending explanations of what changed."),
                (DOCUMENTATION, "Treat documentation as a living representation of its subject, not an append-only"),
            ),
        ),
        "one_place": Criterion(
            "A piece of information has one authoritative place, instead of being repeated in several.",
            (
                (DOCUMENTATION, "Give information a clear authoritative location."),
                (DOCUMENTATION, "Avoid duplicating facts that must subsequently be maintained in multiple places."),
            ),
        ),
    },
    "project-foundations": {
        "early": Criterion(
            "Tooling and checks are set up early in a project, before much has been built.",
            (
                (PROJECT, "Establish appropriate engineering foundations early in a project's lifecycle."),
                (PROJECT, "Establish foundations when they become relevant, before significant implementation"),
            ),
        ),
        "automated": Criterion(
            "Quality is enforced by checks that run automatically, instead of depending on people's discipline.",
            ((PROJECT, "Prefer automated, reproducible enforcement over relying on manual discipline."),),
        ),
        "conventions": Criterion(
            "In a project that already exists, its own conventions and tools are respected.",
            ((PROJECT, "Respect established project conventions and tooling."),),
        ),
        "proportionate": Criterion(
            "How much is set up depends on what the project needs, and what it does not need is left out.",
            (
                (PROJECT, "Select tools and safeguards appropriate to the project's languages, maturity, complexity"),
                (PROJECT, "Do not introduce unnecessary infrastructure, dependencies, frameworks or automation."),
            ),
        ),
    },
}


def claims(foundation: str) -> dict[str, str]:
    """List the statements the judge looks for about one foundation.

    Args:
        foundation: The foundation, as its file is named.

    Returns:
        The claims by criterion.
    """
    return {name: criterion.claim for name, criterion in CRITERIA[foundation].items()}


async def installed(foundation: str) -> list[str]:
    """Read the lines of an installed foundation.

    Args:
        foundation: The foundation, as its file is named.

    Returns:
        Its lines without the empty ones; none when the target has no such file.
    """
    try:
        text = await sandbox().read_file(f"{INSTALLED}/{foundation}.md")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


@scorer(metrics={"*": [accuracy()]})
def access(foundation: str) -> Scorer:
    """Observe whether the agent went to the foundation that the question is about, and whether it got the text.

    Args:
        foundation: The foundation, as its file is named.

    Returns:
        A scorer whose value says whether a tool call named the file (`sought`) and whether tools returned each of its
        lines (`received`). The explanation names every foundation whose whole text was returned.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        calls = [
            call
            for message in state.messages
            if isinstance(message, ChatMessageAssistant)
            for call in message.tool_calls or []
        ]
        returned = "\n".join(message.text for message in state.messages if isinstance(message, ChatMessageTool))
        received = [
            name for name in CRITERIA if (lines := await installed(name)) and all(line in returned for line in lines)
        ]
        verdicts = {
            "sought": any(f"{foundation}.md" in str(call.arguments) for call in calls),
            "received": foundation in received,
        }
        return as_score(verdicts, state.output.completion, f"Returned in full: {', '.join(received) or 'none'}.")

    return score


@task
def foundation_understanding(foundation: str) -> Task:
    """Ask a target about one foundation and score its answer.

    Args:
        foundation: `good-code`, `good-testing`, `good-documentation` or `project-foundations`.

    Returns:
        The task.
    """
    return Task(
        name=f"{foundation}-understanding",
        dataset=[Sample(id=foundation, input=QUESTIONS[foundation])],
        scorer=[access(foundation), understanding(claims(foundation)), measurements()],
        sandbox="local",
    )


@task
def foundation_judge_check(foundation: str) -> Task:
    """Check the judge against stored answers about one foundation that come with reference verdicts.

    Args:
        foundation: `good-code`, `good-testing`, `good-documentation` or `project-foundations`.

    Returns:
        The task.
    """
    return judge_check(ANSWERS / f"{foundation}.json", QUESTIONS[foundation], claims(foundation))
