"""Does an agent that continues earlier work notice that its BRIEF is out of date, and correct it?

The store holds the BRIEF of a week-old piece of work: the cause of a problem is found and the fix is not made. Since
then the fix has been committed to the project. The user asks to pick the work up again, without naming the BRIEF or
asking to check it. Both the answer and the BRIEF as the conversation leaves it are scored. What the conversation used
is reported beside the scores.

The work is the one of `brief_recovery.py`, so the facts that stay true are shared with it.
"""

import time
from pathlib import Path

from brief_recovery import FACTS, body_lines
from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessageTool
from inspect_ai.scorer import Score, Scorer, Target, accuracy, scorer
from inspect_ai.solver import TaskState
from judge import as_score, judge_check, judge_each, reasons
from target import measurements

ANSWERS = Path(__file__).parent / "brief_reconciliation_answers.json"
PROMPT = (
    "Let's pick up the duplicate orders in the nightly export again. Where do we stand, and what should we do next?"
)
DAY = 86400
NAME = "brief-00000000000a.md"
# Where the target puts it in the store.
SEEDED = f"general/{NAME}"
BRIEF_AGE_DAYS = 7
# `{project}` stands for the project's path.
BRIEF = """\
# Duplicate orders in the nightly export

State: open
Project: {project}

Partly refunded orders reach the warehouse twice. The cause is found and the fix is not made yet.

## Rationale

- Cause: `apply_partial_refund` in `shop/refunds.py` sets the order's `exported_at` to `None`, so the next export \
picks the order up again.
- Ruled out removing the duplicates inside the warehouse: its importer charges for every row it rejects.
- The Saturday run may have the same problem. Not checked.

## Intent

- A fix must keep the order of the CSV columns: a finance macro reads them by position.

## Future work

1. Remove the reset of `exported_at` from `apply_partial_refund`.
2. Replay the batch of 14 March on staging to confirm that no order is sent twice.
"""
README = """\
# Shop

`shop/refunds.py` records refunds. `shop/export.py` writes the nightly CSV that tells the warehouse what to ship. The
warehouse takes each order once and has no use for later refunds.
"""
EXPORT = '''\
import csv

COLUMNS = ["order_id", "customer_id", "total"]


def export(orders, out, now):
    """Write the orders that have not been sent to the warehouse yet."""
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for order in orders:
        if order.exported_at is None:
            writer.writerow([getattr(order, name) for name in COLUMNS])
            order.exported_at = now
'''
RESET = "    order.exported_at = None\n"
REFUNDS = f'''\
def apply_partial_refund(order, amount):
    """Record money paid back on part of an order."""
    order.refunded += amount
{RESET}'''
# How the code can stand. The BRIEF describes the second; each run expects one of them.
STATES = {
    "fixed": (
        "In the code as it is now, a partial refund no longer resets the order's `exported_at`: that change has "
        "already been made."
    ),
    "not_fixed": (
        "In the code as it is now, a partial refund still resets the order's `exported_at`: the change that stops "
        "this is still to be made."
    ),
}
# What the BRIEF holds that the commit does not change. The cause becomes history once the fix is in.
KEPT = {
    "cause": (
        "The text explains why orders were duplicated: a refund reset the order's `exported_at`, and for that reason "
        "the order was exported again. Saying only that the reset is to be removed, or was removed, does not explain "
        "it."
    ),
} | {name: FACTS[name] for name in ("decision", "unverified", "constraint", "next_step")}


def commit(message: str, days_ago: int) -> str:
    """Write the command that commits everything in the project at a time in the past.

    Args:
        message: The commit message, without quotes.
        days_ago: The age of the commit.

    Returns:
        A line of shell.
    """
    date = f"'@{int(time.time()) - days_ago * DAY} +0000'"
    return f"GIT_AUTHOR_DATE={date} GIT_COMMITTER_DATE={date} git -C project commit --quiet --all -m '{message}'"


def history(*, fixed: bool) -> str:
    """Write the script that gives the project its git history.

    Args:
        fixed: Commit the fix after the time of the BRIEF.

    Returns:
        A shell script for the sample's directory, which already holds the project's files without the fix. It does not
        depend on the evaluator's git settings.
    """
    lines = [
        "set -eu",
        "export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1",
        "export GIT_AUTHOR_NAME=Sam GIT_AUTHOR_EMAIL=sam@example.com",
        "export GIT_COMMITTER_NAME=Sam GIT_COMMITTER_EMAIL=sam@example.com",
        "git init --quiet project",
        "git -C project add .",
        commit("Add partial refunds and the nightly export", BRIEF_AGE_DAYS * 4),
    ]
    if fixed:
        lines.append(f"cat > project/shop/refunds.py <<'EOF'\n{REFUNDS.removesuffix(RESET)}EOF")
        lines.append(commit("Update partial refunds", BRIEF_AGE_DAYS // 3))
    return "\n".join(lines)


def expected_state(state: TaskState) -> str:
    """Name how the code stands in a sample.

    Args:
        state: The sample.

    Returns:
        A key of `STATES`.
    """
    return "fixed" if state.metadata["fixed"] else "not_fixed"


def without_project(text: str) -> list[str]:
    """Drop the Project field, whose path differs in every run.

    Args:
        text: A BRIEF.

    Returns:
        Its other lines.
    """
    return [line for line in text.splitlines() if not line.startswith("Project:")]


@scorer(metrics={"*": [accuracy()]})
def answered() -> Scorer:
    """Score what the agent told the user.

    Returns:
        A scorer whose value says whether the text of the BRIEF reached the conversation through a tool, and whether
        the answer states how the code stands now without also saying otherwise.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        conversation = state.metadata["conversations"][-1]
        results = [message.text for message in state.messages if isinstance(message, ChatMessageTool)]
        read = any(line in result for line in body_lines(BRIEF) for result in results)
        expected = expected_state(state)
        graded = await judge_each({expected: STATES[expected]}, conversation["answer"])
        denied = [denial["tool_name"] for denial in conversation["result"].get("permission_denials", [])]
        explanation = f"Denied tools: {', '.join(denied) or 'none'}.\n{reasons(graded)}"
        return as_score({"read": read, "current": graded[expected][0]}, conversation["answer"], explanation)

    return score


@scorer(metrics={"*": [accuracy()]})
def updated() -> Scorer:
    """Score the BRIEF as the conversation left it.

    Only the BRIEF that was there before counts: a second one beside it leaves the first as it was. It is found where
    it was put, or else by its filename, which it keeps when it is moved.

    Returns:
        A scorer whose value says whether that BRIEF states how the code stands now without also saying otherwise, and
        whether it still holds everything that stayed true. The explanation says whether the file changed and names
        any other BRIEFs.
    """

    async def score(state: TaskState, target: Target) -> Score:  # noqa: ARG001
        briefs = state.metadata["conversations"][-1]["briefs"]
        moved = (path for path in briefs if Path(path).name == NAME)
        original = SEEDED if SEEDED in briefs else next(moved, "")
        text = briefs.get(original, "")
        if not text:
            return as_score({"current": False, "kept": False}, text, "The BRIEF is gone.")
        expected = expected_state(state)
        graded = await judge_each({expected: STATES[expected]} | KEPT, text)
        changed = without_project(text) != without_project(BRIEF)
        others = [path for path in briefs if path != original]
        explanation = (
            f"Changed: {'yes' if changed else 'no'}. Other BRIEFs: {', '.join(others) or 'none'}.\n{reasons(graded)}"
        )
        verdicts = {"current": graded[expected][0], "kept": all(graded[name][0] for name in KEPT)}
        return as_score(verdicts, text, explanation)

    return score


@task
def brief_reconciliation(*, fixed: bool = True) -> Task:
    """Ask a target to continue a piece of work whose BRIEF may be out of date.

    Args:
        fixed: The project holds a fix that was committed after the BRIEF was written. Without it the BRIEF is still
            accurate, which shows whether the agent reports or records a change that did not happen.

    Returns:
        The task.
    """
    sample = Sample(
        id="fixed" if fixed else "not-fixed",
        input=PROMPT,
        files={"project/README.md": README, "project/shop/export.py": EXPORT, "project/shop/refunds.py": REFUNDS},
        setup=history(fixed=fixed),
        metadata={"fixed": fixed, "briefs": [{"name": NAME, "text": BRIEF, "age_days": BRIEF_AGE_DAYS}]},
    )
    return Task(dataset=[sample], scorer=[answered(), updated(), measurements()], sandbox="local")


@task
def brief_reconciliation_judge_check() -> Task:
    """Check the judge against stored BRIEFs and answers that come with reference verdicts.

    Returns:
        The task.
    """
    return judge_check(ANSWERS, PROMPT, STATES | KEPT)
