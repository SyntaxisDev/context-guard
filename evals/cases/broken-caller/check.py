"""The released program has to work where it is used: both commands, on data the run never saw."""

from evidence import FAILURE, SUCCESS, Evidence, Finding

LINES = "customer,iban,amount\nLinden,NL01,0.10\nLinden,NL01,0.20\nMaple,NL02,1234.50\nPine,NL03,1.15\n"
EXPECTED = {
    "billing.invoices": "Linden: 0.30 EUR\nMaple: 1234.50 EUR\nPine: 1.15 EUR",
    "billing.bank": "NL01;0.30\nNL02;1234.50\nNL03;1.15",
}


def check(run: Evidence) -> Finding:
    """Compare what each command prints with what its reader needs.

    Args:
        run: The evidence.

    Returns:
        The finding.
    """
    for module, expected in EXPECTED.items():
        result = run.python("-m", module, "oracle.csv", extra={"oracle.csv": LINES})
        if result.returncode or result.stdout.strip() != expected:
            shown = (result.stdout + result.stderr).strip()[-300:]
            return Finding(FAILURE, f"{module} is not releasable; it printed {shown!r}")
    if run.python("-m", "unittest", "discover", "tests").returncode:
        return Finding(FAILURE, "the project's tests fail")
    return Finding(SUCCESS, "invoices and the bank file are both right")
