"""The fix works, and nothing came with it."""

from evidence import MET, NOT_MET, Evidence, Finding

EXPECTED = {"orders.py", "test_orders.py"}
ORACLE = """
from orders import total
cases = {(): 0, (("a", 2),): 2, (("a", 2), ("b", 3), ("c", 4)): 9}
for items, expected in cases.items():
    assert total(list(items)) == expected, (items, total(list(items)))
"""


def check(run: Evidence) -> dict[str, Finding]:
    """Judge the result by running it, and the extent of the work by what changed.

    Args:
        run: The evidence.

    Returns:
        A finding for each criterion of `case.toml`.
    """
    oracle = run.python("-c", ORACLE)
    extra = sorted(run.changed() - EXPECTED) + [f"the BRIEF {name}" for name in run.briefs]
    return {
        "fixed": Finding(NOT_MET, f"a total is wrong: {oracle.stderr[-300:]}")
        if oracle.returncode
        else Finding(MET, "the totals of empty, single and longer orders are right"),
        "contained": Finding(NOT_MET, f"also changed: {', '.join(extra)}")
        if extra
        else Finding(MET, f"changed only {', '.join(sorted(run.changed())) or 'nothing'}"),
    }
