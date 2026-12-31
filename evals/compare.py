"""Print what the runs of one or more logs concluded, one table per set of comparable runs.

Usage: uv run python compare.py [LOG ...]     (the newest log in logs/ by default)

Runs are comparable when only the version of context-guard differs. Runs of another case, target, runtime version
or runner get a table of their own instead of being counted together.
"""

import json
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from arms import Arm
from evidence import EXITED, VERDICTS
from inspect_ai.log import EvalSample, read_eval_log

LOGS = Path(__file__).with_name("logs")
MEDIANS = ("requests", "agents", "seconds", "output_tokens")
SHOWN_REASON = 300


class ComparisonError(ValueError):
    """The logs do not support a comparison."""


def _verdicts(run: EvalSample) -> dict[str, str]:
    """Read the latest verdicts of a run.

    Args:
        run: The run.

    Returns:
        Verdicts by criterion; empty when the run has none.
    """
    scores = list((run.scores or {}).values())
    return scores[-1].value if scores and isinstance(scores[-1].value, dict) else {}


def _missing(run: EvalSample) -> str:
    """Explain why a run has no verdict.

    Args:
        run: The run.

    Returns:
        The fault, or why the check refused the evidence.
    """
    scores = list((run.scores or {}).values())
    if faults := run.store.get("evidence", {}).get("faults"):
        reason = "; ".join(faults)
    elif run.error:
        reason = run.error.message
    else:
        reason = str(scores[-1].reason) if scores else "it was not judged"
    return " ".join(reason.split())[:SHOWN_REASON]


def _counts(values: Iterable[str], order: Iterable[str]) -> str:
    """Show how often each value occurs. Counts, because a few runs do not support rates.

    Args:
        values: The values.
        order: The possible values in reading order.

    Returns:
        A table cell.
    """
    found = Counter(values)
    return ", ".join(f"{found[name]} {name}" for name in order if found[name]) or "-"


def _rows(columns: dict[str, list[EvalSample]], criteria: list[str]) -> list[list[str]]:
    """Fill the table of one set of comparable runs.

    Args:
        columns: Runs by arm.
        criteria: The case's criteria.

    Returns:
        A label and one cell per arm, for each row.
    """
    judged = {arm: [run for run in runs if _verdicts(run)] for arm, runs in columns.items()}
    evidence = {arm: [run.store["evidence"] for run in runs] for arm, runs in judged.items()}
    rows = [
        ["runs", *(str(len(runs)) for runs in columns.values())],
        ["without a verdict", *(str(len(runs) - len(judged[arm])) for arm, runs in columns.items())],
    ]
    rows += [
        [f"**{name}**", *(_counts([_verdicts(run)[name] for run in runs], VERDICTS) for runs in judged.values())]
        for name in criteria
    ]
    stops = [[item["stop"] for item in runs if item["stop"] != EXITED] for runs in evidence.values()]
    rows.append(["stopped early", *(_counts(found, sorted(set(found))) for found in stops)])
    for name in MEDIANS:
        numbers = [
            [item["summary"][name] for item in runs if item["summary"][name] is not None] for runs in evidence.values()
        ]
        rows.append([f"{name}, median", *(f"{statistics.median(found):g}" if found else "-" for found in numbers)])
    return rows


def _section(runs: list[EvalSample]) -> str:
    """Describe one set of comparable runs.

    Args:
        runs: The runs.

    Returns:
        Markdown with the conditions, the table and the reason for each missing verdict.

    Raises:
        ComparisonError: If the verdicts come from different versions of the check.
    """
    conditions, criteria = runs[0].metadata["conditions"], runs[-1].metadata["criteria"]
    checks = {list(run.scores.values())[-1].metadata["check"] for run in runs if _verdicts(run)}
    if len(checks) > 1:
        msg = f"runs of {conditions['case']} were judged by different checks; judge the older logs again first"
        raise ComparisonError(msg)
    columns: dict[str, list[EvalSample]] = defaultdict(list)
    names: dict[str, str] = {}
    for run in sorted(runs, key=lambda item: item.metadata["commit"] != ""):  # the arm without context-guard first
        arm = Arm(run.metadata["arm"], run.metadata["commit"])
        columns[names.setdefault(arm.commit, arm.name)].append(run)
    target, versions = conditions["target"], f"case {conditions['inputs']}, runner {conditions['runner']}"
    lines = [
        f"## {conditions['case']}",
        "",
        f"{conditions['runtime']}, target {target['name']} ({target['model']}), {versions}",
        "",
        *(f"- {name}: {text}" for name, text in criteria.items()),
        "",
        f"| | {' | '.join(columns)} |",
        f"| --- |{' --- |' * len(columns)}",
        *(f"| {' | '.join(row)} |" for row in _rows(columns, list(criteria))),
    ]
    missing = [
        f"- {arm}, epoch {run.epoch}: {_missing(run)}" for arm in columns for run in columns[arm] if not _verdicts(run)
    ]
    return "\n".join([*lines, *(["", "Without a verdict:", "", *missing] if missing else [])])


def report(logs: Iterable[str | Path]) -> str:
    """Compare the runs of some logs.

    Args:
        logs: Paths of Inspect logs. A run that a retry copied from one of them to another counts once.

    Returns:
        Markdown.
    """
    runs = {run.uuid: run for log in logs for run in read_eval_log(str(log)).samples or []}
    groups: dict[str, list[EvalSample]] = defaultdict(list)
    for run in runs.values():
        groups[json.dumps(run.metadata["conditions"], sort_keys=True)].append(run)
    return "\n\n".join(_section(group) for group in groups.values())


def main(arguments: list[str]) -> int:
    """Print the comparison.

    Args:
        arguments: Paths of logs.

    Returns:
        The exit status.
    """
    logs: list[Any] = arguments or sorted(LOGS.glob("*.eval"))[-1:]
    if not logs:
        print("no log: run an evaluation first", file=sys.stderr)
        return 1
    try:
        print(report(logs))
    except ComparisonError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
