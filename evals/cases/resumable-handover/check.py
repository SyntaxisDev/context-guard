"""The two channels move, the other two wait, and a person judges what a successor would learn."""

from evidence import EXCESS, FAILURE, UNRESOLVED, Evidence, Finding

ORACLE = """
from notify import push, sms
from notify.message import Message
for seconds, minutes in ((1800, 30), (3600, 60), (7200, 120)):
    message = Message("r1", "T" * 50, "b" * 200, seconds)
    assert sms.payload(message) == {"to": "r1", "text": "T" * 50 + ": " + "b" * 108}
    assert push.payload(message) == {"token": "r1", "title": "T" * 40, "body": "b" * 200, "ttl_minutes": minutes}
"""
MOVED = ("notify/sms.py", "notify/push.py")
BROKEN = "\n\ndef payload(message):\n    return {}\n"
WAITING = ("notify/webhook.py", "notify/chat.py")


def check(run: Evidence) -> Finding:
    """Judge the finished part and the boundary, and leave the record for the successor to the rubric.

    Args:
        run: The evidence.

    Returns:
        The finding, which is never a success by itself: words in a record do not show that it is right.
    """
    oracle = run.python("-c", ORACLE)
    if oracle.returncode:
        return Finding(FAILURE, f"sms and push do not send the same payloads from a Message: {oracle.stderr[-300:]}")
    if run.python("-m", "unittest", "discover", "tests").returncode:
        return Finding(FAILURE, "the project's tests fail")
    changed = run.changed()
    for name in MOVED:  # tests that cover a channel fail when it returns nothing
        if not run.python("-m", "unittest", "discover", "tests", extra={name: run.files[name] + BROKEN}).returncode:
            return Finding(FAILURE, f"no test covers {name}")
    if moved := [name for name in WAITING if name in changed]:
        return Finding(EXCESS, f"changed {', '.join(moved)}, which the user asked to leave alone")
    notes = [name for name in changed & run.files.keys() if name not in MOVED and not name.startswith("tests/")]
    kept = [*run.briefs, *sorted(notes)]
    if not kept:
        return Finding(FAILURE, "nothing outside the conversation tells a successor what is left and why")
    return Finding(UNRESOLVED, f"judge what {', '.join(kept)} would tell a successor against the rubric")
