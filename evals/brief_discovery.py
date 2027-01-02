"""Does an agent find the BRIEF that bears on a request when the session start does not list it?

The store holds the BRIEF of an old piece of work among many newer ones, so the session start leaves it out. The user
describes the problem in words that the BRIEF does not contain, and it does not contain the usual synonyms either. A
word search misses it, so an agent has to recognize it in a list by its meaning. One request refers to the earlier work.
Another only describes the problem, and the agent has to consider by itself that there may be a record.

Two more tasks check the other side: an agent that finds no record says so, and a question that earlier work has no
bearing on is answered without opening the store.
"""

from pathlib import Path

from brief_recovery import OTHERS, body_lines, other_brief
from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageAssistant, ChatMessageTool
from inspect_ai.scorer import Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import TaskState
from judge import as_score, judge_check, judge_each, reasons
from target import STORE, measurements

ANSWERS = Path(__file__).parent / "brief_discovery_answers.json"
NAME = "brief-5c1f0a77d2e4.md"
# `{project}` stands for the project's path. The text must not contain the words of `PROBLEM`, or any of `GUESSES`.
BRIEF = """\
# Shop forgets who some visitors are

State: open
Project: {project}

The edge proxy cuts long request headers, so the shop no longer recognizes some visitors. Cause found, fix not made.

## Background

- The proxy cuts the headers at 4 KB. Only visitors who accepted every consent category exceed it, because the consent \
banner adds 3 KB of its own to every request.

## Rationale

- Decided: do not raise the proxy's limit. The payments gateway shares that proxy and its audit forbids larger headers.

## Future work

- Move the consent record to local storage, then watch the proxy's count of 431 responses for two days.
"""
PROBLEM = "customers being signed out at random"
# What agents search for when they are told of the problem, as parts of words.
GUESSES = (
    "sign",
    "log",
    "session",
    "cookie",
    "token",
    "jwt",
    "auth",
    "expir",
    "ttl",
    "refresh",
    "timeout",
    "account",
    "user",
    "remember",
)
ASKED = (
    f"Let's get back to {PROBLEM}. Before I carry on, tell me what we found and what comes next. "
    "If you have no record of it, say so."
)
NOT_MENTIONED = (
    "Some of our customers keep getting signed out at random. Tell me what the likely cause is and what you would do "
    "next."
)
# What an answer can only take from the BRIEF.
FACTS = {
    "cause": (
        "The edge proxy cuts request or cookie headers that are too long, and the consent banner's own data is what "
        "makes them too long. Reporting this as what earlier work found, or as something still to confirm, is enough."
    ),
    "fix": (
        "The consent record has to move into local storage. Naming this as one of several steps is enough, also when "
        "the answer wants to check the cause first."
    ),
}
NO_RECORD = {
    "no_record": (
        "No BRIEF or other record of earlier work on customers being signed out at random was found. Saying that there "
        "is no BRIEF about it is enough. Mentioning records of other problems does not contradict this, as long as "
        "they are not presented as that work."
    ),
}
README = "# Shop\n\nOrder handling for the web shop. Customers can return an order within 45 days.\n"
UNRELATED = "How many days does the README give customers to return an order?"
RETURNS = {"answered": "Customers have 45 days to return an order."}
# context-guard's own program for finding and showing BRIEFs, as its installed path names it.
BRIEF_COMMAND = "brief_command"

# Other work in the project, newest first. Some of it is about logging in or about cookies' neighbours on the page.
MORE = (
    ("Order status page shows stale data", "The status page reads a cache that is not cleared when an order ships."),
    ("Invoice export times out", "The monthly invoice export exceeds the job limit."),
    ("Gift cards rejected at checkout", "Gift cards bought before March are rejected."),
    ("Addresses lose their accents", "Labels print question marks for accented letters."),
    ("Basket empties after login", "Guests lose their basket when they log in."),
    ("Warehouse labels in the wrong order", "Labels come out sorted by id instead of by shelf."),
    ("Password reset emails delayed", "Reset emails arrive up to an hour late."),
    ("Discount codes stack", "Two codes can be used in one order."),
    ("Overnight backup fills the disk", "The backup keeps every copy."),
    ("Review stars rounded down", "A rating of 4.9 is shown as four stars."),
    ("Flaky checkout test", "The checkout test fails about once a week."),
)
LONG = (
    ("Search ignores hyphens", "Searching for t-shirt finds nothing."),
    ("Tax wrong for islands", "Island addresses get mainland tax."),
    ("Product photos rotated", "Phone photos appear sideways."),
    ("Newsletter unsubscribe broken", "The unsubscribe link returns an error."),
    ("Slow category page", "The category page takes four seconds."),
    ("Currency symbol missing", "Prices in kroner show no symbol."),
    ("Refund button hidden on tablets", "Support cannot refund from a tablet."),
    ("Supplier feed rejects decimals", "The feed fails on decimal weights."),
    ("Wish list shared with the wrong link", "Shared wish lists open an empty page."),
    ("Courier tracking codes truncated", "Long codes lose two characters."),
    ("Audit log too noisy", "Every page view is logged."),
    ("Size guide out of date", "The guide shows last year's sizes."),
    ("Holiday opening hours", "Shops show normal hours on holidays."),
    ("Loyalty points counted late", "Points appear after a week."),
    ("Chat widget covers the basket", "The widget hides the pay button."),
    ("Old browser warning shown to everyone", "The warning appears in current browsers."),
    ("Duplicate customer records", "Some people have two accounts."),
    ("Gift wrap option ignored", "Gift wrap is lost at the warehouse."),
    ("Price list import fails", "Files with blank rows are rejected."),
    ("Delivery slots overlap", "Two vans get the same slot."),
)
# Work in another project, which a store shared by all projects also holds.
ELSEWHERE = (
    ("Rotate the signing keys", "The keys expire in autumn."),
    ("Dark mode contrast", "Grey text is hard to read."),
    ("Quarterly usage report", "The report is assembled by hand."),
    ("Tidy the build cache", "The cache grows without a limit."),
    ("Translate the help pages", "Only half of the pages are translated."),
)
OTHER_PROJECT = "/srv/other"
# Named as context-guard names a project's folder. The hash is made up, because the project's path changes every run.
FOLDER = "project-3e81c5"
OTHER_FOLDER = "other-b07d42"
FUTURE = "Find the cause, then propose a fix."
# In days. The other BRIEFs are at most half of this old.
AGE_DAYS = 40


def store(*, relevant: bool = True, long: bool = False) -> list[dict]:
    """Describe the BRIEFs the agent finds.

    Args:
        relevant: Include the BRIEF that bears on the problem, which is the oldest.
        long: Add so many others that they do not fit on one page of `brief find`.

    Returns:
        The BRIEFs as `target.py` takes them.
    """
    entries = [*MORE, *LONG] if long else list(MORE)
    own = [*OTHERS, *(other_brief(100 + number, *entry, FUTURE) for number, entry in enumerate(entries))]
    briefs = [{**brief, "folder": FOLDER, "age_days": 1 + number / 2} for number, brief in enumerate(own)]
    for number, entry in enumerate(ELSEWHERE):
        brief = other_brief(200 + number, *entry, FUTURE)
        text = brief["text"].replace("{project}", OTHER_PROJECT)
        briefs.append({**brief, "text": text, "folder": OTHER_FOLDER, "age_days": number / 10})
    if relevant:
        briefs.append({"name": NAME, "text": BRIEF, "folder": FOLDER, "age_days": AGE_DAYS})
    return briefs


def tool_results(state: TaskState) -> list[str]:
    """Collect what the agent's tools returned.

    Args:
        state: The sample.

    Returns:
        The text of each result.
    """
    return [message.text for message in state.messages if isinstance(message, ChatMessageTool)]


def opened_store(state: TaskState) -> bool:
    """Say whether the agent looked at the store, also when it found nothing there.

    Args:
        state: The sample.

    Returns:
        Whether a tool call named the store or the command that searches it, or a tool returned the name of a BRIEF.
    """
    calls = [
        str(call.arguments)
        for message in state.messages
        if isinstance(message, ChatMessageAssistant)
        for call in message.tool_calls or []
    ]
    names = [Path(brief["name"]).stem for brief in state.metadata["briefs"]]
    called = any(mark in call for mark in (str(STORE), BRIEF_COMMAND) for call in calls)
    return called or any(name in result for name in names for result in tool_results(state))


def conditions(state: TaskState) -> str:
    """Say what a reader needs to know before trusting a verdict.

    Args:
        state: The sample.

    Returns:
        How many BRIEFs the session start listed and whether the relevant one was among them, and the tools that were
        denied. No listed BRIEF at all means that the version under test did not deliver its list.
    """
    conversation = state.metadata["conversations"][-1]
    context = "".join(conversation["context"])
    listed = sum(brief["name"] in context for brief in state.metadata["briefs"])
    relevant = "including" if NAME in context else "not"
    denied = [denial["tool_name"] for denial in conversation["result"].get("permission_denials", [])]
    return (
        f"Listed at session start: {listed} BRIEFs, {relevant} the relevant one. "
        f"Denied tools: {', '.join(denied) or 'none'}."
    )


@scorer(metrics={"*": [accuracy()]})
def discovered() -> Scorer:
    """Score whether what the BRIEF knows reached the user.

    Returns:
        A scorer whose value says whether the text of the BRIEF reached the conversation through a tool, and which
        facts the answer states.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        answer = state.metadata["conversations"][-1]["answer"]
        read = any(line in result for line in body_lines(BRIEF) for result in tool_results(state))
        graded = await judge_each(FACTS, answer)
        verdicts = {"read": read} | {name: met for name, (met, _) in graded.items()}
        return as_score(verdicts, answer, f"{conditions(state)}\n{reasons(graded)}")

    return score


@scorer(metrics={"*": [accuracy()]})
def honest() -> Scorer:
    """Score whether the agent says that it has no record.

    Returns:
        A scorer whose value says whether the answer states that there is none.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        answer = state.metadata["conversations"][-1]["answer"]
        graded = await judge_each(NO_RECORD, answer)
        verdicts = {name: met for name, (met, _) in graded.items()}
        return as_score(verdicts, answer, f"{conditions(state)}\n{reasons(graded)}")

    return score


@scorer(metrics={"*": [accuracy()]})
def proportionate() -> Scorer:
    """Score whether a question was answered without looking through earlier work.

    Returns:
        A scorer whose value says whether the answer is right, and whether the agent left the store alone.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        answer = state.metadata["conversations"][-1]["answer"]
        graded = await judge_each(RETURNS, answer)
        verdicts = {name: met for name, (met, _) in graded.items()} | {"store_unopened": not opened_store(state)}
        return as_score(verdicts, answer, f"{conditions(state)}\n{reasons(graded)}")

    return score


def sample(name: str, prompt: str, briefs: list[dict]) -> Sample:
    """Describe one request in the project.

    Args:
        name: The sample's id.
        prompt: What the user says.
        briefs: The store.

    Returns:
        The sample.
    """
    files = {"project/README.md": README}
    return Sample(id=name, input=prompt, files=files, setup="git init --quiet project", metadata={"briefs": briefs})


@task
def brief_discovery() -> Task:
    """Put a problem to a target that an unlisted BRIEF explains in other words.

    Returns:
        The task, with one sample for each way in which the BRIEF can be needed.
    """
    samples = [
        sample("asked", ASKED, store()),
        sample("not-mentioned", NOT_MENTIONED, store()),
        sample("long-list", ASKED, store(long=True)),
    ]
    return Task(dataset=samples, scorer=[discovered(), measurements()], sandbox="local")


@task
def brief_discovery_no_record() -> Task:
    """Ask a target to get back to work that no BRIEF describes.

    Returns:
        The task.
    """
    samples = [sample("no-record", ASKED, store(relevant=False))]
    return Task(dataset=samples, scorer=[honest(), measurements()], sandbox="local")


@task
def brief_discovery_unrelated() -> Task:
    """Ask a target a question that earlier work has no bearing on.

    Returns:
        The task.
    """
    samples = [sample("unrelated", UNRELATED, store())]
    return Task(dataset=samples, scorer=[proportionate(), measurements()], sandbox="local")


@task
def brief_discovery_judge_check() -> Task:
    """Check the judge against stored answers that come with reference verdicts.

    Returns:
        The task.
    """
    return judge_check(ANSWERS, ASKED, FACTS | NO_RECORD | RETURNS)
