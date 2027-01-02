"""Check the OpenCode adapter in real OpenCode sessions, with a scripted local model instead of a provider.

Installs context-guard into a temporary home, with the script installer or as the built plugin package, runs the
`opencode` on PATH against it and checks what the model received and what the permission hook allowed. It needs no
login and spends nothing.
"""

import argparse
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.opencode import plugin  # noqa: E402
from core import briefs  # noqa: E402
from core.package import LAUNCHER, PLUGINS_DIR  # noqa: E402

MODEL = "scripted/scripted"
WINDOW = 200_000
REMINDER_TOKENS = 155_000
COMPACTING_TOKENS = 175_000
TURN_TIMEOUT = 180
IDLE_MARGIN = 2
MAIN_PROMPT = "main task"
CHILD_PROMPT = "child task"
CHILD_RESULT = "child result"
SEEDED_TITLE = "Seeded responsibility"
CREATED_TITLE = "Created in the session"
REMINDER_TEXT = "approaching compaction. When appropriate"
POINTER_TEXT = "last read and written: "
GUIDANCE_TEXT = "# Orchestration"
SKILL_TEXT = "Preserve understanding rather than conversation history."
SUMMARY_REQUEST = "structured summary"
ASK_ALL = {"*": "ask", "skill": "allow", "subagent": "allow"}
# With any other question open, OpenCode would refuse a command before the plugin's answer about it matters.
ASK_SHELL = {"shell": "ask"}
CAPTURE_FILE = "capture.json"
CAPTURE = """
import subprocess, sys, uuid, pathlib
payload = sys.stdin.buffer.read()
pathlib.Path(sys.argv[1], f"{uuid.uuid7()}-{sys.argv[-1]}.json").write_bytes(payload)
raise SystemExit(subprocess.run(sys.argv[2:], input=payload).returncode)
"""


def require(condition: object, message: str) -> None:
    """Stop the check when something expected did not happen.

    Args:
        condition: The expectation.
        message: What went wrong.

    Raises:
        RuntimeError: The expectation does not hold.
    """
    if not condition:
        raise RuntimeError(message)


@dataclass
class Reply:
    """One scripted model response.

    Attributes:
        text: Text of the response, used when it has no calls.
        calls: Tool calls as pairs of name and arguments.
        tokens: Input tokens that the response reports.
    """

    text: str = "done"
    calls: tuple[tuple[str, dict], ...] = ()
    tokens: int = 1000

    def chunks(self, number: int) -> Iterator[dict]:
        """Express the response as chat completion chunks.

        Args:
            number: Number of the response, which makes its tool call ids unique.

        Yields:
            The chunks of an OpenAI-compatible stream.
        """
        calls = [
            {
                "index": index,
                "id": f"call_{number}_{index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for index, (name, arguments) in enumerate(self.calls)
        ]
        delta = {"tool_calls": calls} if calls else {"content": self.text}
        base = {"id": "scripted", "object": "chat.completion.chunk", "model": "scripted"}
        yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}]}
        yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}]}
        usage = {"prompt_tokens": self.tokens, "completion_tokens": 10, "total_tokens": self.tokens + 10}
        yield {**base, "choices": [], "usage": usage}


@dataclass
class Model:
    """The scripted model: what it will answer and what it was sent.

    Attributes:
        replies: Responses still to give to the main session's steps, in order.
        main: Requests of the main session's steps.
        child: Requests of subagent steps.
        rested: Set once the main session is given an answer without calls, which ends its turn.
    """

    replies: list[Reply] = field(default_factory=list)
    main: list[str] = field(default_factory=list)
    child: list[str] = field(default_factory=list)
    rested: threading.Event = field(default_factory=threading.Event)

    def answer(self, request: dict) -> Reply:
        """Choose the response to one request.

        Args:
            request: The chat completion request.

        Returns:
            A filled-in summary for a compaction, plain text for a title or a subagent, otherwise the next
            scripted response.
        """
        messages = request["messages"]
        texts = [json.dumps(message["content"]) for message in messages if message["role"] == "user"]
        if SUMMARY_REQUEST in texts[-1]:
            template = messages[-1]["content"]
            lines = (template if isinstance(template, str) else template[0]["text"]).splitlines()
            return Reply("\n".join(f"{line}\n- summarized" for line in lines if line.startswith("## ")))
        if not request.get("tools"):
            return Reply("Title")
        sent = json.dumps(messages, ensure_ascii=False)
        if any(CHILD_PROMPT in text for text in texts) and not any(MAIN_PROMPT in text for text in texts):
            self.child.append(sent)
            return Reply(CHILD_RESULT)
        self.main.append(sent)
        reply = self.replies.pop(0) if self.replies else Reply()
        if not reply.calls:
            self.rested.set()
        return reply


@contextlib.contextmanager
def serve(model: Model) -> Iterator[str]:
    """Serve the scripted model on a local port.

    Args:
        model: The scripted model.

    Yields:
        The base URL of the OpenAI-compatible API.
    """

    class Handler(BaseHTTPRequestHandler):
        """Answer chat completion requests from the script."""

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Keep the server quiet.

            Args:
                format: Unused log format.
                *args: Unused log values.
            """

        def do_POST(self) -> None:
            """Stream the scripted response to one request, a subagent's only after the main session's final answer."""
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            with lock:
                reply = model.answer(request)
                number = len(model.main) + len(model.child)
            if reply.text == CHILD_RESULT:
                model.rested.wait(TURN_TIMEOUT)
                time.sleep(IDLE_MARGIN)
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for chunk in reply.chunks(number):
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    lock = threading.Lock()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


@dataclass
class Sandbox:
    """A temporary home with context-guard installed for OpenCode.

    Attributes:
        base: Directory that holds everything the check writes.
        opencode: The OpenCode executable.
        packaged: Whether context-guard is installed as the built plugin package.
    """

    base: Path
    opencode: str
    packaged: bool = False

    @property
    def home(self) -> Path:
        """Locate the temporary user home."""
        return self.base / "home"

    @property
    def work(self) -> Path:
        """Locate the temporary project."""
        return self.base / "work"

    @property
    def profile(self) -> Path:
        """Locate OpenCode's configuration directory in the temporary home."""
        return self.home / ".config/opencode"

    @property
    def package(self) -> Path:
        """Locate the built plugin package."""
        return self.base / "dist/opencode" / PLUGINS_DIR / plugin.NAME

    @property
    def skill(self) -> Path:
        """Locate the directory of the `brief` skill that OpenCode loads."""
        return (self.package if self.packaged else self.profile) / "skills/brief"

    @property
    def store(self) -> Path:
        """Locate the temporary BRIEF store."""
        return self.home / ".context-guard/briefs"

    def environment(self) -> dict[str, str]:
        """Describe a process environment that reaches only the temporary home.

        Returns:
            The environment, with OpenCode's updates and hosted free models turned off.
        """
        kept = {name: os.environ[name] for name in ("PATH", "LANG", "TMPDIR", "SHELL") if name in os.environ}
        directories = {
            "XDG_CONFIG_HOME": self.home / ".config",
            "XDG_DATA_HOME": self.home / ".local/share",
            "XDG_STATE_HOME": self.home / ".local/state",
            "XDG_CACHE_HOME": self.home / ".cache",
        }
        return {
            **kept,
            **{name: str(path) for name, path in directories.items()},
            "HOME": str(self.home),
            "UV_CACHE_DIR": str(self.base / "uv-cache"),
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_FREE_MODELS": "1",
        }

    def run(self, command: list[str], cwd: Path) -> str:
        """Run one process in the sandbox.

        Args:
            command: Program and arguments.
            cwd: Working directory.

        Returns:
            Its standard output.

        Raises:
            RuntimeError: The process failed.
        """
        result = subprocess.run(  # noqa: S603
            command,
            cwd=cwd,
            env=self.environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=TURN_TIMEOUT,
            check=False,
        )
        if result.returncode:
            msg = f"{Path(command[0]).name} exited {result.returncode}: {(result.stderr or result.stdout)[-800:]}"
            raise RuntimeError(msg)
        return result.stdout

    def version(self) -> str:
        """Read the version of the OpenCode under test.

        Returns:
            What the executable reports.
        """
        return self.run([self.opencode, "--version"], self.base).strip()

    def configure(self, url: str, permissions: dict[str, str]) -> None:
        """Point OpenCode at the scripted model and set what it asks about.

        Args:
            url: The scripted model's base URL.
            permissions: Effect of each action, later ones winning; OpenCode allows what is not named.
        """
        self.profile.mkdir(parents=True, exist_ok=True)
        provider = {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": url, "apiKey": "unused"},
            "models": {"scripted": {"limit": {"context": WINDOW, "output": 8000}}},
        }
        config = {
            "model": MODEL,
            "permissions": [
                {"action": action, "resource": "*", "effect": effect} for action, effect in permissions.items()
            ],
            "providers": {"scripted": provider},
            "plugins": [str(self.package)] if self.packaged else [],
        }
        (self.profile / "opencode.json").write_text(json.dumps(config))

    def install(self) -> None:
        """Install context-guard into the temporary home.

        The script installer does it in one command. The package is built and its guidance helper run the way the
        plugin offers it to the user; the configuration already names the package.
        """
        cli = [sys.executable, str(ROOT / "cli.py")]
        if not self.packaged:
            self.run([*cli, "install", "--runtime", "opencode"], ROOT)
            return
        self.run([*cli, "package", "--runtime", "opencode", "--out", str(self.base / "dist")], ROOT)
        self.run(["sh", str(self.package / LAUNCHER), "adapters/opencode/instructions.py", "install"], self.base)

    def capture(self, output: Path) -> None:
        """Make the installed plugin also save every payload it sends to the hook.

        Args:
            output: New directory for one JSON file per hook call and a description of the sandbox.
        """
        output.mkdir(parents=True)
        source = {"version": self.version(), "home": str(self.home), "project": str(self.work)}
        (output / CAPTURE_FILE).write_text(json.dumps(source))
        installed = self.profile / "plugins/context-guard.js"
        prefix = "const COMMAND = "
        lines = installed.read_text().splitlines()
        index = next(number for number, line in enumerate(lines) if line.startswith(prefix))
        command = json.loads(lines[index].removeprefix(prefix))
        lines[index] = prefix + json.dumps([command[0], "-c", CAPTURE, str(output), *command])
        installed.write_text("\n".join(lines))

    def turn(self, session: str, prompt: str) -> None:
        """Send one prompt and wait until the session is idle.

        Args:
            session: Session id, created when it does not exist.
            prompt: The user's prompt.
        """
        self.run([self.opencode, "run", "--standalone", "--session", session, prompt], self.work)


def brief_command(sandbox: Sandbox) -> str:
    """Read the `brief` command that the skill tells the model to run.

    Args:
        sandbox: The installed sandbox.

    Returns:
        The command, without its subcommand and with the skill's directory filled in.
    """
    lines = (sandbox.skill / "SKILL.md").read_text().splitlines()
    example = " find --project <directory>"
    command = next(line.removesuffix(example) for line in lines if line.endswith(example))
    return command.replace("<directory of this skill>", str(sandbox.skill))


def check_start(sandbox: Sandbox, model: Model, seeded: Path) -> str:
    """Check a new session: guidance, BRIEF list, skill, store access and a reminder in the middle of a turn.

    Args:
        sandbox: The installed sandbox.
        model: The scripted model.
        seeded: A BRIEF of the project.

    Returns:
        What was checked.
    """
    create = f"{brief_command(sandbox)} create \"{CREATED_TITLE}\" --stdin <<'BRIEF'\nState of `it` & $more.\nBRIEF"
    edit = {"path": str(seeded), "oldString": "Before.", "newString": "After."}
    model.replies = [
        Reply(calls=(("skill", {"id": "brief"}),)),
        Reply(calls=(("shell", {"command": create}),)),
        Reply(calls=(("read", {"path": str(seeded)}),)),
        Reply(calls=(("edit", edit),), tokens=REMINDER_TOKENS),
        Reply(tokens=COMPACTING_TOKENS),
    ]
    sandbox.turn("ses_contextguardmain", MAIN_PROMPT)
    require(len(model.main) == 5, f"expected 5 steps, got {len(model.main)}")  # noqa: PLR2004
    first, last = model.main[0], model.main[-1]
    require(GUIDANCE_TEXT in first, "the orchestration entry is missing from the instructions")
    require(SEEDED_TITLE in first, "the BRIEF list is missing from the first step")
    require(SKILL_TEXT not in first and SKILL_TEXT in model.main[1], "the `brief` skill did not load")
    require(str(sandbox.skill) in model.main[1], "the `brief` skill does not name its directory")
    created = [path for path in sandbox.store.rglob("*.md") if CREATED_TITLE in path.read_text()]
    require(created, "the `brief` command did not run")
    require("After." in seeded.read_text(), "the BRIEF was not edited")
    require(REMINDER_TEXT not in model.main[3], "the reminder came before the context was large")
    require(last.count(REMINDER_TEXT) == 1, "the reminder did not reach the running turn")
    return "a new session gets the guidance, BRIEF list and skill, can use the store, and is reminded during a turn"


def check_compaction(sandbox: Sandbox, model: Model, seeded: Path) -> str:
    """Check the step after a compaction and a subagent.

    Args:
        sandbox: The installed sandbox.
        model: The scripted model.
        seeded: The BRIEF that the session read and edited.

    Returns:
        What was checked.
    """
    before = len(model.main)
    task = {"agent": "general", "description": "child", "prompt": CHILD_PROMPT, "model": MODEL}
    model.replies = [Reply(calls=(("subagent", task),))]
    model.rested.clear()
    sandbox.turn("ses_contextguardmain", f"{MAIN_PROMPT} again")
    require(len(model.main) > before, "the session did not continue")
    resumed = model.main[before]
    require("summarized" in resumed, "the session was not compacted")
    require(f"{POINTER_TEXT}{seeded}" in resumed, "the recovery pointer is missing after the compaction")
    require(model.child, "the subagent did not run")
    require(GUIDANCE_TEXT in model.child[0], "the subagent did not get the instructions")
    require(SEEDED_TITLE not in model.child[0], "the subagent got the BRIEF list")
    require(CHILD_RESULT in model.main[-1], "the subagent's result did not reach the parent after its final answer")
    require(CHILD_RESULT not in model.main[before + 1], "the parent waited for the subagent")
    return "a compacted session gets its recovery pointer; a subagent gets the guidance only, and its result returns"


def check_refusals(sandbox: Sandbox, model: Model) -> str:
    """Check that commands other than `brief` alone are still put to the user.

    The last command hides others behind a shell comment that looks like a here-document, and its unparsable
    line makes OpenCode describe the whole text as one command.

    Args:
        sandbox: The installed sandbox.
        model: The scripted model.

    Returns:
        What was checked.
    """
    brief, marker = brief_command(sandbox), sandbox.work / "marker"
    commands = (
        f"touch {shlex.quote(str(marker))}",
        f"{brief} find x; touch {shlex.quote(str(marker))}",
        f"PATH={shlex.quote(str(sandbox.work))}; {brief} create refused-assignment --general",
        f"{brief} find x # <<'EOF'\ntouch {shlex.quote(str(marker))}\necho a(b)\nEOF",
    )
    for number, command in enumerate(commands):
        model.replies = [Reply(calls=(("shell", {"command": command}),))]
        sandbox.turn(f"ses_contextguardrefused{number}", MAIN_PROMPT)
    require(not marker.exists(), "a command outside the BRIEF store ran without a question")
    stored = "".join(path.read_text() for path in sandbox.store.rglob("*.md"))
    require("refused-assignment" not in stored, "a changed environment ran without a question")
    return "other shell commands still ask"


def check(sandbox: Sandbox, capture: Path | None, report: Callable[[str], None]) -> None:
    """Install into the sandbox and run every check.

    Args:
        sandbox: The empty sandbox.
        capture: Directory for the hook payloads, or None.
        report: Receives each passed check.
    """
    for path in (sandbox.home, sandbox.work):
        path.mkdir()
    print(sandbox.version())
    sandbox.run(["git", "init", "--quiet"], sandbox.work)
    model = Model()
    with serve(model) as url:
        sandbox.configure(url, ASK_ALL)
        sandbox.install()
        if capture is not None:
            sandbox.capture(capture.resolve())
        seeded = briefs.create(sandbox.store, SEEDED_TITLE, (sandbox.work,), "Before.")
        report(check_start(sandbox, model, seeded))
        report(check_compaction(sandbox, model, seeded))
        sandbox.configure(url, ASK_SHELL)
        report(check_refusals(sandbox, model))


def main() -> int:
    """Run the check against the installed OpenCode.

    Returns:
        0 when everything passed, 1 otherwise; a failure keeps the sandbox.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opencode", default="opencode", help="OpenCode executable, as a path or a command on PATH")
    install = parser.add_mutually_exclusive_group()
    install.add_argument("--package", action="store_true", help="install the built plugin package instead")
    install.add_argument("--capture", type=Path, help="new directory for the hook payloads, for record_payloads.py")
    args = parser.parse_args()
    opencode = shutil.which(args.opencode)
    if opencode is None:
        print(f"{args.opencode} is not an executable file or a command on PATH", file=sys.stderr)
        return 1
    base = Path(tempfile.mkdtemp(prefix="opencode-smoke-")).resolve()
    sandbox = Sandbox(base, str(Path(opencode).absolute()), args.package)
    try:
        check(sandbox, args.capture, lambda passed: print(f"pass: {passed}"))
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"fail: {exc}\nsandbox kept at {sandbox.base}", file=sys.stderr)
        return 1
    shutil.rmtree(sandbox.base)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
