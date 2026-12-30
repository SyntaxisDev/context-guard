"""Let a person judge the runs a check could not, without seeing which arm produced them."""

import argparse
import contextlib
import random
import sys
from pathlib import Path

import catalog
import tasks
from evidence import FAILURE, SUCCESS, UNRESOLVED
from inspect_ai.log import EvalLog, EvalSample, ProvenanceData, edit_score, read_eval_log, write_eval_log
from inspect_ai.scorer import ScoreEdit

SCORE = "outcome"
VERDICTS = {"s": SUCCESS, "f": FAILURE}


def latest(sample: EvalSample) -> str:
    """Name the score that counts, which after rescoring with `append` is the last one.

    Args:
        sample: A run.

    Returns:
        The score's name, or an empty string without one.
    """
    names = [name for name in sample.scores or {} if name.rstrip("0123456789") == SCORE]
    return names[-1] if names else ""


def pending(log: EvalLog, known: catalog.Catalog) -> list[EvalSample]:
    """List the runs that wait for a person.

    Args:
        log: An evaluation log with samples.
        known: The catalogue.

    Returns:
        Unresolved samples in random order, so their position says nothing about the arm. Runs of an earlier
        version of their case are left out.
    """
    found = []
    for sample in log.samples or []:
        if (name := latest(sample)) and sample.scores[name].value == UNRESOLVED:
            with contextlib.suppress(catalog.CatalogError):
                tasks.judgeable(sample.store.get(tasks.EVIDENCE), known)
                found.append(sample)
    random.shuffle(found)
    return found


def presentation(sample: EvalSample, known: catalog.Catalog) -> str:
    """Show what the verdict needs and leave out the arm.

    Args:
        sample: The run.
        known: The catalogue.

    Returns:
        The request, the rubric, the changes, the BRIEFs and the answer.
    """
    case, run = tasks.judgeable(sample.store.get(tasks.EVIDENCE), known)
    parts = {
        "Request": case.prompt,
        "What to judge": case.rubric,
        "What the check found": sample.scores[latest(sample)].explanation.partition("\n")[0],
        "Changes": run.diff() or "none",
        **{f"BRIEF {name}": text for name, text in run.briefs.items()},
        "Answer": run.answer,
    }
    return "\n\n".join(f"## {title}\n\n{text.strip()}" for title, text in parts.items())


def record(log: EvalLog, sample: EvalSample, verdict: str, author: str, reason: str) -> None:
    """Replace the unresolved outcome; Inspect keeps the earlier one in the score's history.

    Args:
        log: The log, changed in place.
        sample: The run.
        verdict: The outcome.
        author: Who judged it.
        reason: What in the evidence supports it.
    """
    edit = ScoreEdit(value=verdict, provenance=ProvenanceData(author=author, reason=reason))
    edit_score(log, sample.id, latest(sample), edit, epoch=sample.epoch)


def main() -> int:
    """Ask for a verdict on each unresolved run of a log.

    Returns:
        The exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--author", required=True, help="recorded with each verdict")
    args = parser.parse_args()
    log, known = read_eval_log(str(args.log)), catalog.load()
    for sample in pending(log, known):
        print(presentation(sample, known))
        try:
            verdict = VERDICTS.get(input("\n[s]uccess, [f]ailure, anything else to skip: ").strip().lower())
            reason = input("What in the evidence shows it: ").strip() if verdict else ""
        except EOFError:
            break
        if verdict and reason:
            record(log, sample, verdict, args.author, reason)
            write_eval_log(log, str(args.log))
    print(f"{len(pending(log, known))} unresolved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
