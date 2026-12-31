"""Show which cases a question selects, why, and what they cannot answer. Runs nothing."""

import argparse
import sys

import catalog


def main(argv: list[str] | None = None) -> int:
    """Print the selection.

    Args:
        argv: Arguments, or None for `sys.argv`.

    Returns:
        1 when the catalogue is broken or the selection is not possible, otherwise 0.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("case", "behaviour", "capability"):
        parser.add_argument(f"--{name}", action="append", default=[], help="repeatable; repeating widens")
    parser.add_argument("--changed", metavar="REVISION", help="only what changed since this revision")
    options = parser.parse_args(argv)
    known = catalog.load()
    if broken := catalog.problems(known):
        print(*broken, sep="\n", file=sys.stderr)
        return 1
    try:
        changed = catalog.changed_since(options.changed) if options.changed else None
        chosen = catalog.select(
            known,
            cases=options.case,
            behaviours=options.behaviour,
            capabilities=options.capability,
            changed=changed,
        )
    except catalog.CatalogError as error:
        print(error, file=sys.stderr)
        return 1
    print("Cases:" if chosen.cases else "Cases: none")
    for name, reasons in chosen.cases.items():
        print(f"  {name}: {'; '.join(reasons)}")
    if chosen.gaps:
        print("Not covered:", *(f"  {gap}" for gap in chosen.gaps), sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
