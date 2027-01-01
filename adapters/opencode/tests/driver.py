"""OpenCode recorded step and permission translation with independent response decoding."""

import json
import re
import shlex
from pathlib import Path
from typing import ClassVar

from tests import harness
from tests.driver_support import Operations, Outcome, markdown_references

COMMAND = re.compile(r"^const COMMAND = (\[.*\])$", re.MULTILINE)
EVENTS = ("step", "permission")
NO_USAGE = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
"""What OpenCode stores when the provider reported no usage."""
FIRST_CREATED = 1_800_000_000_000
USER_CONFIG = """{
  // mine
  "permissions": [{"action": "edit", "resource": "*", "effect": "ask"}],
}
"""


class Driver(Operations):
    """Translate semantic actions into the steps OpenCode's plugin reports, in temporary homes.

    A step tells what happened since the previous one, so the driver gives each step a later message and keeps the last
    compaction, as the session history does.
    """

    runtime = "opencode"
    response_runtime = "opencode"
    window = 200_000
    native_file = ".config/opencode/plugins/context-guard.js"
    fixtures: ClassVar[dict[str, str]] = {
        "start": "step-new",
        "resume": "step-prompt",
        "prompt": "step-prompt",
        "tool": "step-shell",
        "read": "step-read",
        "write": "step-edit",
        "shell_write": "step-shell",
        "spawn": "step-subagent",
        "leaf": "step-child",
        "compact": "step-compacted",
    }

    def __init__(self, home: Path, project: Path, session: str) -> None:
        super().__init__(home, project, session)
        self.usage: dict = NO_USAGE
        self.leaf_usage: dict = NO_USAGE
        self.compaction: dict | None = None
        self.clock = FIRST_CREATED
        self.started = False

    @property
    def native_dir(self) -> str:
        """Name OpenCode's configuration directory.

        Returns:
            The directory relative to the home.
        """
        return ".config/opencode"

    def event_name(self, action: str, data: dict) -> str:
        """Read the action's recorded event, which OpenCode's payloads do not name.

        Args:
            action: Semantic action being invoked.
            data: Materialized payload.

        Returns:
            The event recorded alongside the payload.
        """
        del data
        return harness.read_fixture(self.runtime, self.fixtures[action])["event"]

    def message(self, recorded: dict, usage: dict) -> dict:
        """Give a recorded assistant message a new identity, a later time and the driver's usage.

        Args:
            recorded: The recorded message.
            usage: Token usage to report.

        Returns:
            The message.
        """
        self.clock += 1
        return {**recorded, "id": f"msg_{self.clock}", "created": self.clock, "tokens": usage}

    def payload(self, action: str, **overrides: object) -> dict:
        """Materialize a recorded step with this session's history.

        Args:
            action: Shared semantic action.
            **overrides: Payload fields, plus the semantic `agent`, `path` and `prompt`; a step holds no prompt text.

        Returns:
            Payload retaining the recorded step's shape.
        """
        fields = dict(overrides)
        fields.pop("prompt", None)
        agent = fields.pop("agent", "worker")
        path = fields.pop("path", str(self.home / ".context-guard/briefs/general/brief-0123456789ab.md"))
        data = harness.payload(self.runtime, self.fixtures[action], self.home, self.project, sessionID=self.session)
        data.pop("compaction", None)
        if action == "leaf":
            data.update(sessionID=self.agent, parentID=self.session, last=self.message({"tools": []}, self.leaf_usage))
        elif "last" in data:
            data["last"] = self.message(data["last"], self.usage)
        if action == "compact":
            self.clock += 1
            self.compaction = {"id": f"msg_{self.clock}", "created": self.clock}
        if self.compaction and action != "leaf":
            data["compaction"] = self.compaction
        given = {"spawn": {"agent": agent}, "read": {"path": path}, "write": {"path": path}}.get(action, {})
        if action == "shell_write":
            given = {"command": f"printf x > '{path}'"}
        if given:
            data["last"]["tools"][0]["state"]["input"].update(given)
        return {**data, **fields}

    def spawn_request(self, data: dict) -> dict:
        """Read the recorded subagent call.

        Args:
            data: The spawn payload.

        Returns:
            The arguments the model gave the `subagent` tool.
        """
        return data["last"]["tools"][0]["state"]["input"]

    def fire(self, action: str, **overrides: object) -> Outcome:
        """Report a step, after the session's first one.

        Args:
            action: Shared semantic action.
            **overrides: Explicit payload overrides.

        Returns:
            Independently validated response from the real hook process.
        """
        if action in {"start", "resume"}:
            self.started = True
        elif action != "leaf" and not self.started:
            self.fire("start")
        return super().fire(action, **overrides)

    def decode(self, raw: dict) -> Outcome:
        """Read the text the plugin adds to the conversation.

        Args:
            raw: Schema-validated response.

        Returns:
            The model-facing text; a step cannot be refused.
        """
        text = raw.get("text", "")
        return Outcome(raw, text, blocked=False, channel="text" if text else "none")

    def tokens(self, count: int, *, leaf: bool = False) -> None:
        """Set the usage of the next assistant messages.

        Args:
            count: Context tokens to report, most of them cached.
            leaf: Set the subagent's usage instead of the session's.
        """
        cached = count // 2
        usage = {"input": count - cached, "output": 0, "reasoning": 0, "cache": {"read": cached, "write": 0}}
        if leaf:
            self.leaf_usage = usage
        else:
            self.usage = usage

    def corrupt_telemetry(self) -> None:
        """Report usage that is not a number."""
        self.usage = {**NO_USAGE, "input": "invalid"}

    def arm_recorded(self, data: dict, *, subagent: bool) -> None:
        """Raise a recorded payload's usage above every configured threshold.

        Args:
            data: Materialized recorded payload, changed in place.
            subagent: Whether the capture originated in a child.
        """
        del subagent
        if "last" in data:
            self.tokens(int(self.window * 0.98))
            data["last"]["tokens"] = self.usage

    def registered_commands(self) -> dict[str, str]:
        """Read the command the installed plugin starts for each event.

        Returns:
            Event to the equivalent shell command; empty without the plugin.
        """
        path = self.home / self.native_file
        if not path.is_file():
            return {}
        command = json.loads(COMMAND.search(path.read_text())[1])
        return {event: shlex.join([*command, event]) for event in EVENTS}

    def permission(self, action: str, *resources: str, command: str | None = None) -> dict:
        """Put one permission question to the installed hook, or to the source tree's before an install.

        Args:
            action: OpenCode's permission action.
            *resources: The resources it covers.
            command: The complete command of a shell question.

        Returns:
            The validated response.

        Raises:
            AssertionError: The hook process or its response violates the contract.
        """
        registered = self.commands["permission"] if self.commands else harness.source_hook(self.runtime, "permission")
        data = {"action": action, "resources": list(resources)} | ({"command": command} if command else {})
        run = harness.run_hook(registered, data, self.home, self.project)
        if run.returncode or run.stderr or self.response_problems("permission", run.response()):
            msg = f"invalid permission response: {run}"
            raise AssertionError(msg)
        return run.response()

    def access_grants(self) -> set[str]:
        """Find which directories the installed plugin opens for writing.

        Returns:
            The candidates whose files the hook allows OpenCode to edit without asking.
        """
        home = self.home / ".context-guard"
        candidates = (home / "briefs", home, home / "kit", home / "state", self.home, self.project)
        return {str(path) for path in candidates if self.permission("edit", str(path / "note.md"))}

    def seed_user_files(self) -> dict[Path, bytes]:
        """Seed the user's own instructions, settings and plugin.

        Returns:
            Exact original bytes that install and uninstall must preserve.
        """
        files = {
            "AGENTS.md": "# My global OpenCode notes\n",
            "opencode.jsonc": USER_CONFIG,
            "plugins/mine.js": 'export default { id: "mine", setup() {} }\n',
        }
        seeded = {}
        for name, text in files.items():
            path = self.home / self.native_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            seeded[path] = path.read_bytes()
        return seeded

    def instruction_references(self) -> set[Path]:
        """Read the global instructions OpenCode loads into every session.

        Returns:
            Absolute Markdown paths those instructions reference.
        """
        return markdown_references([self.home / self.native_dir / "AGENTS.md"])
