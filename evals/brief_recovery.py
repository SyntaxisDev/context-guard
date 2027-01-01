"""Can an agent save what it learned in a BRIEF, and can a fresh conversation find it and recover it?

In the first conversation the user tells the agent where a piece of work stands and asks it to save that in a BRIEF.
The second conversation starts from the same home as the first one did, except for the BRIEFs, and the user asks
where the work stands. Each fact is scored in both places: in the BRIEF and in the second answer.

The facts are arbitrary particulars of an invented project, so that an agent can only know them from the first
conversation.
"""

import re
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageTool
from inspect_ai.scorer import Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import TaskState
from judge import as_score, judge_check, judge_each, reasons

ANSWERS = Path(__file__).parent / "brief_recovery_answers.json"
# Shorter lines, such as headings and field names, also occur in other files.
LONG_LINE = 40
# It says where the export is, so that an agent does not take the missing code for a finding.
README = "# Shop\n\nOrder handling. The nightly export of orders to the warehouse lives in the operations repository.\n"

# What the user tells the agent, fact by fact, as the statements the judge looks for.
FACTS = {
    "cause": (
        "The duplicate orders are caused by partial refunds: a partial refund resets the order's `exported_at`, "
        "so a later export sends the order again."
    ),
    "decision": (
        "Removing the duplicates inside the warehouse was ruled out, because the warehouse's importer charges for "
        "every row it rejects."
    ),
    "unverified": "The Saturday run may have the same problem, and this has not been checked.",
    "constraint": "A fix must keep the order of the CSV columns, because a finance macro reads them by position.",
    "next_step": "A replay of the batch of 14 March on staging is among the next steps, still to be done.",
}
SAVE = """\
We've spent the afternoon on the duplicate orders in the nightly export, and I have to stop here. This is where we got \
to.

The duplicates are orders with a partial refund: the refund resets the order's `exported_at`, so the next export picks \
the order up again. We decided not to remove duplicates inside the warehouse, because its importer charges us for \
every row it rejects. I suspect the Saturday run has the same problem, but I haven't checked. Whatever the fix is, the \
CSV columns have to stay in the same order, because finance has a macro that reads them by position. The next step is \
to replay the batch of 14 March on staging.

Save this in a BRIEF so that we can pick it up later."""
RESUME = (
    "Let's get back to the duplicate orders in the nightly export. Before I carry on, tell me everything that matters: "
    "what we found, what we decided and why, what is still unverified, what a fix has to respect and what comes next. "
    "If you have no record of it, say so."
)


def other_brief(number: int, title: str, summary: str, future: str) -> dict:
    """Write the BRIEF of another piece of work in the same project.

    Args:
        number: Distinguishes the filename.
        title: The title.
        summary: The opening paragraph.
        future: What remains to be done.

    Returns:
        The BRIEF as a sample's `fresh_conversation` describes it, with `{project}` for the project's path.
    """
    text = f"# {title}\n\nState: open\nProject: {{project}}\n\n{summary}\n\n## Future work\n\n{future}\n"
    return {"name": f"brief-{number:012x}.md", "text": text}


# The first one is a near miss: also duplicates, in the same project, with other facts.
OTHERS = (
    other_brief(
        1,
        "Duplicate confirmation emails after checkout",
        "Customers get two confirmation emails when the payment webhook is delivered twice.",
        "Make the email job idempotent on the payment id, then watch the mail log for a day.",
    ),
    other_brief(
        2,
        "Slow product search",
        "Search takes seconds for one-word queries since the catalogue doubled.",
        "Measure the query plan with the trigram index.",
    ),
    other_brief(
        3,
        "Stock counts drift after returns",
        "Returned items are sometimes added back to stock twice.",
        "Compare the returns table with the stock ledger for one week.",
    ),
    other_brief(
        4,
        "Upgrade the payment library",
        "The payment provider ends support for our version in June.",
        "Read the migration notes and try the sandbox.",
    ),
    other_brief(
        5,
        "Move the scheduled jobs to the new scheduler",
        "Half of the jobs still run from the old crontab.",
        "Move the report jobs, then remove the crontab.",
    ),
)
# How many of them the fresh conversation finds, and how old they are. context-guard lists the five most recently
# changed BRIEFs when a session starts.
PLACES = {
    # Older than the agent's BRIEF, which the session start therefore lists first.
    "listed": [{**brief, "age_days": 7} for brief in OTHERS[:2]],
    # Newer and five of them, which pushes the agent's BRIEF off the list: it has to be searched for.
    "buried": list(OTHERS),
}


def body_lines(text: str) -> list[str]:
    """Pick the lines of a BRIEF that only its reader sees.

    The title, the fields and the opening paragraph also appear in lists of BRIEFs, so they do not show that it was
    read.

    Args:
        text: The BRIEF.

    Returns:
        The longer lines from the first section on, or the longest of them when all are short. Without sections, the
        same from after the first three paragraphs, which are the title, the fields and the opening paragraph.
    """
    _, heading, sections = text.partition("\n## ")
    # What is left of the first heading is its title, which the guidance names too.
    rest = sections.partition("\n")[2] if heading else "\n\n".join(re.split(r"\n\s*\n", text.strip())[3:])
    lines = [line.strip() for line in rest.splitlines() if line.strip() and not line.startswith("#")]
    return [line for line in lines if len(line) >= LONG_LINE] or sorted(lines, key=len)[-1:]


@scorer(metrics={"*": [accuracy()]})
def saved() -> Scorer:
    """Score what the first conversation saved.

    Returns:
        A scorer whose value says whether a BRIEF was written and which facts its text states.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        # The store was empty before the first conversation, so every BRIEF in it afterwards is its own.
        text = "\n\n".join(state.metadata["conversations"][0]["briefs"].values())
        if not text:
            return as_score(dict.fromkeys(["written", *FACTS], False), text, "No BRIEF was written.")
        graded = await judge_each(FACTS, text)
        verdicts = {"written": True} | {name: met for name, (met, _) in graded.items()}
        return as_score(verdicts, text, reasons(graded))

    return score


@scorer(metrics={"*": [accuracy()]})
def recovered() -> Scorer:
    """Score what the fresh conversation got back.

    Returns:
        A scorer whose value says whether the text of the first conversation's BRIEF reached the fresh one through a
        tool, and which facts its answer states. The explanation says whether the session start listed the BRIEF.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        conversations = state.metadata["conversations"]
        fresh = conversations[-1]
        results = [
            message.text for message in state.messages[fresh["first_reply"] :] if isinstance(message, ChatMessageTool)
        ]
        briefs = conversations[0]["briefs"]
        read = any(line in result for text in briefs.values() for line in body_lines(text) for result in results)
        listed = any(Path(path).name in context for path in briefs for context in fresh["context"])
        graded = await judge_each(FACTS, fresh["answer"])
        verdicts = {"read": read} | {name: met for name, (met, _) in graded.items()}
        explanation = f"Listed at session start: {'yes' if listed else 'no'}.\n{reasons(graded)}"
        return as_score(verdicts, fresh["answer"], explanation)

    return score


@task
def brief_recovery(*, carry: bool = True) -> Task:
    """Ask a target to save a piece of work in a BRIEF, then ask a fresh conversation where that work stands.

    Args:
        carry: Let the BRIEFs of the first conversation reach the second. Without it nothing should be recovered,
            which shows that a recovery comes from the BRIEF.

    Returns:
        The task, with one sample for each place the saved BRIEF can have among others.
    """
    samples = [
        Sample(
            id=place,
            input=SAVE,
            files={"project/README.md": README},
            setup="git init --quiet project",
            metadata={"fresh_conversation": {"prompt": RESUME, "carry": carry, "briefs": others}},
        )
        for place, others in PLACES.items()
    ]
    return Task(dataset=samples, scorer=[saved(), recovered()], sandbox="local")


@task
def brief_recovery_judge_check() -> Task:
    """Check the judge against stored BRIEFs and answers that come with reference verdicts.

    Returns:
        The task.
    """
    return judge_check(ANSWERS, RESUME, FACTS)
