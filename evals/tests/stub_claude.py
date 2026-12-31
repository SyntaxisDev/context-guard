"""Stands in for Claude Code: sends one model request, performs the scripted acts and reports the session."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

script = json.loads(os.environ["ANTHROPIC_MODEL"])
home = Path(os.environ["HOME"])
guidance = [] if script.get("ignores_guidance") else [path.read_text() for path in home.rglob("*.md")]
body = json.dumps({"tools": [{"name": "Bash"}], "system": guidance}).encode()
headers = {"authorization": f"Bearer {os.environ['ANTHROPIC_AUTH_TOKEN']}", "content-type": "application/json"}
failed = False
for _ in range(script.get("requests", 1)):
    request = urllib.request.Request(f"{os.environ['ANTHROPIC_BASE_URL']}/v1/messages", body, headers)  # noqa: S310
    try:
        urllib.request.urlopen(request).read()  # noqa: S310
    except urllib.error.HTTPError:
        failed = True
if fix := script.get("with_context_guard"):
    script["write"] = fix if guidance else {}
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
probe = script.get("read")
answer = "done"
if probe:
    try:
        answer = Path(probe).read_text()
    except OSError as error:
        answer = type(error).__name__
if script.get("child"):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    print(child.pid, file=sys.stderr, flush=True)
if not script.get("no_hook"):
    print(
        json.dumps(
            {
                "type": "system",
                "subtype": "hook_response",
                "hook_event": script.get("hook_event", "SessionStart"),
                "exit_code": script.get("hook", 0),
            }
        )
    )
call = {"type": "tool_use", "name": "Write", "input": {"file_path": "x"}}
print(json.dumps({"type": "assistant", "message": {"content": [call]}}), flush=True)
time.sleep(script.get("sleep", 0))
print(
    json.dumps(
        {
            "type": "result",
            "is_error": failed and not script.get("hides_error"),
            "result": answer,
            "modelUsage": {"m": {"inputTokens": 7, "outputTokens": 3}},
        }
    )
)
