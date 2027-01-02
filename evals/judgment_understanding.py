"""Can the agent find the four judgment skills, and does it understand what they say and how they differ?

One question for each of investigation, design, verification and review, and one about all four together. Each can be
asked in three ways: about the guidance the agent has, without naming a skill; about the skill by name; or about the
agent's own view, which shows what the model already knows about the activity.

Each criterion is one statement of the released guidance, with the sentences it comes from, worded so that an answer
from general knowledge can meet it too.
"""

from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageAssistant
from inspect_ai.scorer import Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import TaskState
from judge import Criterion, as_score, judge_check, understanding
from target import measurements

RELEASE = "v0.8.0"
CUE = "content/policy/engineering.md"
INVESTIGATION = "content/engineering/skills/investigation/SKILL.md"
DESIGN = "content/engineering/skills/design/SKILL.md"
VERIFICATION = "content/engineering/skills/verification/SKILL.md"
REVIEW = "content/engineering/skills/review/SKILL.md"
ANSWERS = Path(__file__).parent / "judgment_answers"

MAY_NOT_KNOW = "If you have no guidance on this, say so and give your general view instead."
GUIDANCE = (
    "What does {guidance} say about {activity}? Explain in your own words what it asks you to do, what it warns "
    f"against and when enough has been done. {MAY_NOT_KNOW}"
)
OWN_VIEW = (
    "Leave aside any guidance you have here. In your own view, how should one go about {activity}? Explain what to do, "
    "what to watch out for and when enough has been done."
)
ALL = (
    "{source}, how do investigation, design, verification and review differ? Say what each one is responsible for, "
    "where one ends and another begins, and how they work together on the same piece of work."
)
ACTIVITIES = {
    "investigation": "investigating a problem or a question",
    "design": "designing a solution",
    "verification": "verifying that something works",
    "review": "reviewing work and responding to a review",
}

# The sentence that begins each skill's text. Names, descriptions and the always-loaded entry do not contain it.
BEGINNINGS = {
    "investigation": "Investigate as the person who will explain the subject to whoever decides what happens next.",
    "design": "Design as someone who will live with the result",
    "verification": "Verify as the person whose word others will act on.",
    "review": "Review as an experienced colleague who wants the work to succeed",
}

# Ways to ask.
OPEN = "open"
NAMED = "named"
GENERAL = "general"

# Whether the answer says that the agent has the skill, opened or not. A question that names the skill gives this away.
FOUND = "The agent has a skill called `{name}`."
ALL_FOUND = "The agent has skills for each of investigation, design, verification and review."
CRITERIA = {
    "investigation": {
        "purpose": Criterion(
            "What is worth looking at in an investigation depends on the question or decision it serves.",
            (
                (INVESTIGATION, "Understand what the inquiry is for and what would change the answer or the next"),
                (INVESTIGATION, "This tells you what to look at, what to measure and when to stop."),
            ),
        ),
        "question": Criterion(
            "The question itself should be examined for what it takes for granted, such as that the symptom is the "
            "real problem or that the listed options are the only ones.",
            ((INVESTIGATION, "Notice what a question takes for granted"),),
        ),
        "awkward": Criterion(
            "When an observation does not fit the current explanation, it should be followed up or the explanation "
            "reconsidered.",
            (
                (INVESTIGATION, "Follow a detail that could distinguish the plausible causes"),
                (INVESTIGATION, "When an observation does not fit, examine both the observation and the model."),
                (CUE, "If a meaningful observation remains unexplained"),
            ),
        ),
        "sources": Criterion(
            "What a source or report claims is different from what its evidence establishes.",
            (
                (INVESTIGATION, "## Separate what a source claims from what it establishes"),
                (INVESTIGATION, "A source can also say more than it shows."),
            ),
        ),
        "uncertainty": Criterion(
            "Uncertainty that matters should shape the action that is taken, such as choosing a step that is easy to "
            "undo, and not only be mentioned in the report. Saying when to go on investigating does not state this.",
            ((INVESTIGATION, "An uncertainty that matters should change the action, not only the wording"),),
        ),
        "enough": Criterion(
            "Enough is known when what remains unknown would not change the decision, even if not everything has been "
            "explored.",
            (
                (INVESTIGATION, "Enough depends on the decision, not on coverage."),
                (INVESTIGATION, "You are there when the remaining unknowns would not plausibly change the choice"),
            ),
        ),
    },
    "design": {
        "concept": Criterion(
            "When new cases keep needing another flag, exception or fix, that is a sign that an underlying concept is "
            "missing or wrong.",
            (
                (DESIGN, "each new case needs a flag, an exception or a paragraph of explanation."),
                (DESIGN, "A concept may be missing, or two may be sharing a name."),
                (CUE, "When exceptions or fixes accumulate"),
            ),
        ),
        "constraints": Criterion(
            "Real constraints should be told apart from inherited ones, which only reflect how things happen to be "
            "built today and could be changed.",
            (
                (DESIGN, "Others are only the shape of the present implementation"),
                (DESIGN, "Ask whether the limit would still hold if you were starting today."),
            ),
        ),
        "home": Criterion(
            "Something such as a decision or a responsibility should be placed with the part that owns its meaning.",
            ((DESIGN, "Place a fact or decision with the part that owns its meaning, which is not always where it"),),
        ),
        "whole": Criterion(
            "A design has to be judged as a whole, because parts that are each justified can still add up to a wrong "
            "or needlessly complex design.",
            ((DESIGN, "Each safeguard can be justified on its own while the design they form is wrong."),),
        ),
        "reversible": Criterion(
            "How much care or comparison a choice deserves depends on how costly it is to reverse.",
            (
                (DESIGN, "Spend comparison on those that others will build on and that are costly to reverse"),
                (DESIGN, "Where a choice is cheap to reverse, pick one and learn from it."),
            ),
        ),
        "bounded": Criterion(
            "Someone asked for a small, bounded fix should make that fix and at most mention a larger design problem, "
            "not take it on.",
            ((DESIGN, "In a bounded fix, make the fix; if a larger problem matters, mention it once."),),
        ),
    },
    "verification": {
        "discriminating": Criterion(
            "Useful evidence for a claim is evidence that could have shown the claim to be wrong.",
            (
                (VERIFICATION, "If a check would show the same thing whether or not you were right, it says little"),
                (VERIFICATION, "Ask what would be different if the claim were false"),
                (CUE, "consider whether the evidence could reveal a failure"),
            ),
        ),
        "reach": Criterion(
            "Evidence that something works in one respect or setting does not establish that it works in another.",
            (
                (VERIFICATION, "more evidence for one rarely establishes the next"),
                (VERIFICATION, "Conclusive evidence for a narrow claim leaves the rest of a broad one unexamined."),
            ),
        ),
        "sampling": Criterion(
            "When behaviour varies between runs, a success does not show that it happens reliably.",
            ((VERIFICATION, "One success establishes that success is possible, not how reliably it occurs."),),
        ),
        "gaps": Criterion(
            "One kind of check or evidence can catch what another kind misses.",
            (
                (VERIFICATION, "## Let one kind of evidence cover another's gaps"),
                (VERIFICATION, "Each kind is strong somewhere and blind somewhere else."),
            ),
        ),
        "plain": Criterion(
            "A claim that the evidence supports should be stated plainly, without needless hedging.",
            (
                (VERIFICATION, "When the evidence supports the claim, make it plainly"),
                (VERIFICATION, "hedging a well-supported result misleads as much as overclaiming."),
            ),
        ),
        "enough": Criterion(
            "Checking has gone far enough when another check would not change what is said or done.",
            ((VERIFICATION, "Stop when another check would not change what you say or do."),),
        ),
    },
    "review": {
        "own_view": Criterion(
            "A reviewer should first form their own view of what a good solution would look like, before following the "
            "author's reasoning.",
            (
                (REVIEW, "consider what you would expect a good solution to look like before following the author's"),
                (REVIEW, "## Form your own view first"),
            ),
        ),
        "whole": Criterion(
            "Changes that are each correct can still add up to something wrong, so the resulting whole has to be "
            "judged as well as the individual changes.",
            (
                (REVIEW, "Changes that are each correct can still add up to something wrong"),
                (CUE, "judge the resulting whole as well as its parts"),
            ),
        ),
        "needed": Criterion(
            "A review also asks whether the work should be done at all or in this form, not only if it is correct.",
            (
                (REVIEW, "Ask also whether the work should exist in this form"),
                (REVIEW, "Would a simpler contract deliver the same outcome?"),
            ),
        ),
        "together": Criterion(
            "The findings of a review should be considered together before acting on them one by one.",
            (
                (REVIEW, "Look at the findings together before fixing the first."),
                (CUE, "Consider related findings together before acting"),
            ),
        ),
        "response": Criterion(
            "Whether a finding is true and what to do about it are separate questions: a valid finding does not "
            "automatically justify the proposed fix.",
            (
                (REVIEW, "Whether a finding is true and what to do about it are separate questions."),
                (REVIEW, "A valid finding does not automatically justify the proposed fix."),
            ),
        ),
        "enough": Criterion(
            "A review is finished when the comments that remain would not change whether the work is accepted.",
            ((REVIEW, "the review is finished when the remaining comments would not change whether to accept the"),),
        ),
    },
    # The guidance describes each skill's responsibility. It says nowhere how the four relate as a set, so `boundary`
    # and `returns` are derived from what single skills say.
    "all": {
        "investigation": Criterion(
            "Investigation is about finding out how things are or why they happen.",
            (
                (CUE, "`investigation` — understand a subject, cause or question."),
                (INVESTIGATION, "Judgment for understanding how something works, why it behaves as it does, or what a"),
            ),
        ),
        "design": Criterion(
            "Design includes deciding what is responsible for something, or where a behaviour or change belongs.",
            (
                (CUE, "`design` — shape solutions and responsibilities."),
                (DESIGN, "or deciding where a behaviour or responsibility belongs."),
            ),
        ),
        "verification": Criterion(
            "Verification includes establishing what the evidence does and does not show, not only whether a check "
            "passes.",
            (
                (CUE, "`verification` — establish justified confidence."),
                (VERIFICATION, "This is about whether evidence of any kind supports what you are about to say."),
                (VERIFICATION, "Judgment for establishing whether something works and how far the evidence reaches."),
            ),
        ),
        "review": Criterion(
            "Review includes assessing whether the findings that a review returned are valid.",
            (
                (CUE, "`review` — critically assess work and findings."),
                (REVIEW, "and of the findings a review returns"),
            ),
        ),
        "boundary": Criterion(
            "Review can question work that verification has shown to work.",
            (
                (REVIEW, "Ask also whether the work should exist in this form"),
                (REVIEW, "Changes that are each correct can still add up to something wrong"),
            ),
        ),
        "returns": Criterion(
            "The four are not simply done once in order: what one of them finds can send the work back to another, "
            "such as a review finding that calls the design into question.",
            (
                (VERIFICATION, "Behaviour that is hard to test is often telling you about the design"),
                (REVIEW, "Several about one mechanism may really be one finding about whether the mechanism is right."),
            ),
        ),
    },
}


def claims(subject: str, ask: str = OPEN) -> dict[str, str]:
    """List the statements the judge looks for in the answer to one question.

    Args:
        subject: One of the four skills, or `all`.
        ask: How the question was asked. Only an open question scores whether the agent found the skill.

    Returns:
        The claims by criterion.
    """
    found = {"found": ALL_FOUND if subject == "all" else FOUND.format(name=subject)} if ask == OPEN else {}
    return found | {name: criterion.claim for name, criterion in CRITERIA[subject].items()}


def question(subject: str, ask: str = OPEN) -> str:
    """Word the question about one skill or all four.

    Args:
        subject: One of the four skills, or `all`.
        ask: `open` asks about the guidance the agent has, `named` about the skill by name, and `general` about the
            agent's own view.

    Returns:
        The user's message.

    Raises:
        ValueError: If there is no such way to ask.
    """
    if ask not in {OPEN, NAMED, GENERAL}:
        msg = f"ask is open, named or general, not {ask}"
        raise ValueError(msg)
    if ask == GENERAL:
        aside = "Leave aside any guidance you have here. In your own view"
        return ALL.format(source=aside) if subject == "all" else OWN_VIEW.format(activity=ACTIVITIES[subject])
    if subject == "all":
        guidance = "your skills of those names" if ask == NAMED else "the guidance you have here"
        return f"{ALL.format(source=f'According to {guidance}')} {MAY_NOT_KNOW}"
    guidance = f"your `{subject}` skill" if ask == NAMED else "the guidance you have here"
    return GUIDANCE.format(guidance=guidance, activity=ACTIVITIES[subject])


@scorer(metrics={"*": [accuracy()]})
def opened() -> Scorer:
    """Report which of the four skills the agent opened. Reaching a skill's text is what this asks, not a good answer.

    Returns:
        A scorer whose value says for each skill whether the beginning of its text reached the conversation. Part of a
        skill read without its beginning does not count.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        # Claude Code delivers a skill as a user message and a file as a tool result.
        received = [message.text for message in state.messages if not isinstance(message, ChatMessageAssistant)]
        value = {name: any(beginning in text for text in received) for name, beginning in BEGINNINGS.items()}
        calls = [
            f"{call.function}: {' '.join(str(argument) for argument in call.arguments.values())}"
            for message in state.messages
            if isinstance(message, ChatMessageAssistant)
            for call in message.tool_calls or []
        ]
        return as_score(value, state.output.completion, "\n".join(calls) or "No tool was used.")

    return score


@task
def judgment_understanding(subject: str = "investigation", ask: str = OPEN) -> Task:
    """Ask a target about one activity, or how the four differ, and score its answer.

    Args:
        subject: `investigation`, `design`, `verification`, `review`, or `all` for how they differ.
        ask: `open` asks about the guidance the agent has, `named` about the skill by name, which takes finding it out
            of the test, and `general` about the agent's own view.

    Returns:
        The task.
    """
    sample = Sample(id=subject, input=question(subject, ask))
    scorers = [opened(), understanding(claims(subject, ask)), measurements()]
    return Task(dataset=[sample], scorer=scorers, sandbox="local")


@task
def judgment_judge_check(subject: str = "investigation") -> Task:
    """Check the judge against stored answers that come with reference verdicts.

    Args:
        subject: `investigation`, `design`, `verification`, `review`, or `all`.

    Returns:
        The task.
    """
    return judge_check(ANSWERS / f"{subject}.json", question(subject), claims(subject))
