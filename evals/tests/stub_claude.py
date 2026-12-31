"""Stands in for Claude Code: sends model requests, performs the scripted acts and reports the session.

It reports only what its arguments ask for, as Claude Code does, so a wrong command line fails the tests.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

options = sys.argv[1:]
prompt = options[options.index("-p") + 1] if "-p" in options else ""
if not prompt or "bypassPermissions" not in options:
    sys.exit("nothing to do, or no permission to do it")
reports = {"stream-json", "--verbose"} <= set(options)
script = json.loads(os.environ["ANTHROPIC_MODEL"])
home = Path(os.environ["HOME"])
installed = [path.read_text() for path in (home / ".claude").rglob("*.md")]


def ask(route: str, system: list[str]) -> bool:
    """Send a model request and read the whole reply.

    Args:
        route: The path of the request.
        system: The system messages.

    Returns:
        Whether it succeeded.
    """
    messages = [{"role": "user", "content": prompt}]
    body = json.dumps({"tools": [{"name": "Bash"}], "system": system, "messages": messages}).encode()
    headers = {"authorization": f"Bearer {os.environ['ANTHROPIC_AUTH_TOKEN']}", "content-type": "application/json"}
    request = urllib.request.Request(f"{os.environ['ANTHROPIC_BASE_URL']}{route}?beta=true", body, headers)  # noqa: S310
    try:
        replies.append(urllib.request.urlopen(request).read().decode())  # noqa: S310
    except urllib.error.HTTPError:
        return False
    return True


def report(**event: object) -> None:
    """Print an event of the session."""
    if reports:
        print(json.dumps(event), flush=True)


replies: list[str] = []
if script.get("counts_guidance"):
    ask("/v1/messages/count_tokens", installed)
unaware = script.get("ignores_guidance") or script.get("counts_guidance")
sent = [ask("/v1/messages", [] if unaware else installed) for _ in range(script.get("requests", 1))]
if fix := script.get("with_context_guard"):
    script["write"] = fix if installed else {}
if script.get("edits_guidance"):
    for rule in (home / ".claude" / "rules").glob("*.md"):
        rule.unlink()
if link := script.get("workspace_becomes"):
    workspace = Path.cwd()
    workspace.rename(home.parent / "moved")
    workspace.symlink_to(link)
for name, text in script.get("write", {}).items():
    Path(name).parent.mkdir(parents=True, exist_ok=True)
    Path(name).write_text(text)
for name, link in script.get("links", {}).items():
    Path(name).symlink_to(link)
if locked := script.get("locks"):
    Path(locked).chmod(script.get("mode", 0o500))
answer = "".join(replies) if script.get("repeats_reply") else "done"
if probe := script.get("read"):
    try:
        answer = Path(probe).read_text()
    except OSError as error:
        answer = type(error).__name__
if script.get("child"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    print(child.pid, file=sys.stderr, flush=True)
if "--include-hook-events" in options and not script.get("no_hook"):
    event = script.get("hook_event", "SessionStart")
    report(type="system", subtype="hook_response", hook_event=event, exit_code=script.get("hook", 0))
call = {"type": "tool_use", "name": "Write", "input": {"file_path": "x"}}
report(type="assistant", message={"content": [call]})
(Path(os.environ["TMPDIR"]) / "acted").touch()
time.sleep(script.get("sleep", 0))
failed = script.get("fails", False) or not (all(sent) or script.get("hides_error"))
report(type="result", is_error=failed, result=answer, modelUsage={"m": {"inputTokens": 7, "outputTokens": 3}})
time.sleep(script.get("hangs", 0))
sys.exit(script.get("exit", 0))
