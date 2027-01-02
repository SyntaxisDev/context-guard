"""The installed kit end to end, from `cli.py install --runtime all --home <tmp>` to uninstall.

Install uses real interpreter discovery, then the exact command strings written to hooks.json /
settings.json run as the runtime would run them, fed recorded payloads, with telemetry
(Codex rollouts, Claude transcripts) under the temporary home.
"""

import json
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
import uuid
from pathlib import Path

from adapters.claude import mapping as claude
from core import briefs, install, installation, state
from core.install_spec import Grant, InstallSpec
from tests import harness
from tests.driver_support import load_driver

CLI = harness.ROOT / "cli.py"
CODEX_WINDOW = 258_400
LIST_LIMIT = json.loads((harness.ROOT / "content/defaults.json").read_text())["brief_list"]["limit"]
COMPONENTS = (installation.ORCHESTRATION, installation.ENGINEERING)
ROOT_PROMPTS = {
    "codex": "UserPromptSubmit-root",
    "genie": "UserPromptSubmit-root",
    "claude": "UserPromptSubmit-root",
    "copilot": "userPromptSubmitted-root",
    "opencode": "step-prompt",
}
USER_FILES = {
    ".copilot/hooks/user.json": '{"version":1,"hooks":{"agentStop":[{"type":"command","bash":"true"}]}}\n',
    ".copilot/settings.json": '{"user_setting":"preserve me"}\n',
    ".grok/AGENTS.md": "# My global Grok notes\n",
    ".grok/config.toml": "[compat.claude]\nhooks = false\n",
    ".grok/rules/mine.md": "Prefer short answers.\n",
    ".codex/hooks.json": json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}, indent=2
    )
    + "\n",
    ".codex/config.toml": 'model = "gpt-6.1-sol"\n\n[features]\nweb_search = true\n',
    ".codex/AGENTS.md": "# My global Codex notes\n",
    ".genie/hooks.json": json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}, indent=2
    )
    + "\n",
    ".genie/config.toml": 'model = "gpt-6.1-sol"\n\n[features]\nweb_search = true\n',
    ".genie/AGENTS.md": "# My global Genie notes\n",
    ".claude/settings.json": json.dumps(
        {
            "model": "sonnet",
            "permissions": {"allow": ["Bash(ls:*)"]},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]},
        },
        indent=2,
    )
    + "\n",
    ".claude/CLAUDE.md": "# My global Claude notes\n",
    ".config/opencode/AGENTS.md": "# My global OpenCode notes\n",
    ".config/opencode/opencode.jsonc": '{\n  // mine\n  "model": "local/qwen",\n}\n',
    ".config/opencode/plugins/mine.js": 'export default { id: "mine", setup() {} }\n',
}

# User data in the context-guard home that uninstall keeps.
KEPT_FILES = {
    ".context-guard/config.json": '{"events": {"max_lines": 10}}\n',
    ".context-guard/briefs/general/brief-0123456789ab.md": "# User BRIEF\n\nState: open\n",
}
GROWTH_TEXT = "Your context has grown significantly."
COMBINED_TEXT = "Your context has grown significantly and is approaching compaction."
COMPACTION_TEXT = "Your context is approaching compaction."
WALK = ["note", "note_delivered", "note", "note_delivered"]


def cli(home: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), *args, "--home", str(home)],
        capture_output=True,
        text=True,
        env=harness.hook_env(home),
        timeout=300,
        check=False,
    )


def seed(home: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(text)


def kit_command(command: str, home: Path) -> bool:
    return str(home / ".context-guard" / "kit") in command


def registered(home: Path) -> dict[str, dict[str, str]]:
    """The kit hook commands an install registered.

    Returns:
        Per runtime, native event to the exact command string.
    """
    return {
        runtime: load_driver(runtime, home, home / "dev/project", "installed-registration").registered_commands()
        for runtime in harness.HOOK_RUNTIMES
    }


class Kit:
    """The module-wide install: its home, git project and registered commands."""

    home: Path
    project: Path
    commands: dict[str, dict[str, str]]


def setUpModule() -> None:
    temporary = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temporary.cleanup)
    Kit.home = Path(temporary.name).resolve()
    Kit.project = Kit.home / "dev" / "project"
    (Kit.project / ".git").mkdir(parents=True)
    seed(Kit.home, USER_FILES)
    result = cli(Kit.home, "install", "--runtime", "all")
    if result.returncode != 0:
        msg = f"install failed ({result.returncode}): {result.stdout}{result.stderr}"
        raise RuntimeError(msg)
    Kit.commands = registered(Kit.home)


class InstalledCase(unittest.TestCase):
    """One runtime's registered commands, fired with recorded payloads in a fresh session."""

    runtime = ""

    def setUp(self) -> None:
        self.home, self.project, self.session = Kit.home, Kit.project, str(uuid.uuid4())

    def fire(self, fixture: str, cwd: Path | None = None, **overrides: object) -> dict:
        data = harness.payload(self.runtime, fixture, self.home, self.project, **{**self.ids(), **overrides})
        event = harness.read_fixture(self.runtime, fixture)["event"]
        command = Kit.commands[self.runtime][event]
        run = harness.run_hook(command, data, self.home, cwd or self.project)
        self.assertEqual((run.returncode, run.stderr), (0, ""), command)
        response = run.response()
        self.assertEqual(harness.response_problems(self.runtime, event, response), [])
        return response

    def ids(self) -> dict:
        return {}

    def brief_file(self) -> Path:
        return harness.seed_brief(self.home, self.project, f"Installed {self.runtime} task {self.session[:8]}")

    def walked(self) -> list[str]:
        return [
            entry["event"]
            for entry in harness.events(self.home, self.runtime)
            if entry["session"] == self.session and entry["event"] != "prompt"
        ]


class HomeResolutionTests(unittest.TestCase):
    """Installed hooks log under the kit home and stay inert for another CONTEXT_GUARD_HOME."""

    def prompt(self, runtime: str, session: str, env: dict) -> dict:
        """Send the recorded prompt of a session, twice to OpenCode, whose first step starts the session.

        Args:
            runtime: The runtime under test.
            session: The session id.
            env: Variables to add to the hook's environment.

        Returns:
            The last response.
        """
        if runtime == "opencode":
            self.send_prompt(runtime, session, env)
        return self.send_prompt(runtime, session, env)

    def send_prompt(self, runtime: str, session: str, env: dict) -> dict:
        ids = {"copilot": {"sessionId": session}, "opencode": {"sessionID": session}}.get(runtime, {})
        data = harness.payload(
            runtime, ROOT_PROMPTS[runtime], Kit.home, Kit.project, session_id=session, transcript_path=None, **ids
        )
        run = harness.run_hook(
            Kit.commands[runtime][harness.read_fixture(runtime, ROOT_PROMPTS[runtime])["event"]],
            data,
            Kit.home,
            Kit.project,
            env,
        )
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        return run.response()

    def sessions(self, home: Path, runtime: str) -> set[str]:
        return {entry["session"] for entry in harness.events(home, runtime)}

    def test_installed_hooks_use_the_kit_home_also_when_context_guard_home_names_it(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        other = Path(temporary.name) / "real-home"
        for runtime in harness.HOOK_RUNTIMES:
            with self.subTest(runtime=runtime):
                kit_session, env_session = str(uuid.uuid4()), str(uuid.uuid4())
                self.prompt(runtime, kit_session, {"HOME": str(other)})
                self.prompt(runtime, env_session, {"HOME": str(other), "CONTEXT_GUARD_HOME": str(Kit.home)})
                self.assertLessEqual({kit_session, env_session}, self.sessions(Kit.home, runtime))
        self.assertFalse((other / ".context-guard").exists())

    def test_installed_hooks_stay_inert_when_context_guard_home_names_another_home(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        override = Path(temporary.name) / "override"
        for runtime in harness.HOOK_RUNTIMES:
            with self.subTest(runtime=runtime):
                session = str(uuid.uuid4())
                response = self.prompt(runtime, session, {"CONTEXT_GUARD_HOME": str(override)})
                self.assertEqual(response, {})
                self.assertNotIn(session, self.sessions(Kit.home, runtime))
                key = state.session_key(runtime, session)
                self.assertFalse(list((Kit.home / ".context-guard/state" / runtime).glob(f"{key}*")))
        self.assertFalse(override.exists())


class InstallTests(unittest.TestCase):
    """Install registers kit commands, preserves user files and leaves doctor clean."""

    def test_every_runtime_registers_kit_commands_on_the_discovered_interpreter(self) -> None:
        python = Kit.home / ".context-guard/kit/.venv/bin/python"
        version = subprocess.run(
            [str(python), "-c", "import sys; print(sys.version_info >= (3, 14))"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(version, "True")
        expected = {
            "codex": {"SessionStart", "UserPromptSubmit", "PostToolUse", "SubagentStop"},
            "genie": {"SessionStart", "UserPromptSubmit", "PostToolUse"},
            "copilot": {"sessionStart", "userPromptSubmitted", "postToolUse", "subagentStart"},
            "claude": {"SessionStart", "UserPromptSubmit", "PostToolUse", "PostCompact"},
            "opencode": {"step", "permission"},
        }
        for runtime, events in expected.items():
            with self.subTest(runtime=runtime):
                self.assertEqual(set(Kit.commands[runtime]), events)
                self.assertTrue(all(command.startswith(str(python)) for command in Kit.commands[runtime].values()))

    def test_user_hooks_and_settings_survive_install(self) -> None:
        claude = json.loads((Kit.home / ".claude/settings.json").read_text())
        store, kit = Kit.home / ".context-guard" / "briefs", Kit.home / ".context-guard" / "kit"
        command = shlex.join([str(kit / ".venv/bin/python"), str(kit / "core/brief_command.py")])
        allow = [
            "Bash(ls:*)",
            f"Edit(/{store}/**)",
            f"Read(/{store}/**)",
            f"Bash({command} *)",
            f"Read(/{kit}/content/engineering/**)",
        ]
        self.assertEqual((claude["model"], claude["permissions"]), ("sonnet", {"allow": allow}))
        for name in (".grok/AGENTS.md", ".grok/config.toml", ".grok/rules/mine.md"):
            self.assertEqual((Kit.home / name).read_text(), USER_FILES[name])
        codex_config = (Kit.home / ".codex/config.toml").read_text()
        self.assertTrue(codex_config.startswith(USER_FILES[".codex/config.toml"]))
        self.assertEqual(tomllib.loads(codex_config)["sandbox_workspace_write"]["writable_roots"], [str(store)])
        genie_config = (Kit.home / ".genie/config.toml").read_text()
        self.assertTrue(genie_config.startswith(USER_FILES[".genie/config.toml"]))
        self.assertEqual(tomllib.loads(genie_config)["sandbox_workspace_write"]["writable_roots"], [str(store)])
        self.assertEqual((Kit.home / ".claude/CLAUDE.md").read_text(), USER_FILES[".claude/CLAUDE.md"])
        for name in (".codex/AGENTS.md", ".genie/AGENTS.md", ".config/opencode/AGENTS.md"):
            text = (Kit.home / name).read_text()
            self.assertTrue(text.startswith(USER_FILES[name] + "\n<!-- BEGIN context-guard "), text)
            for block in COMPONENTS:
                self.assertEqual(text.count(f"<!-- BEGIN context-guard {block} "), 1, text)

    def test_doctor_is_clean(self) -> None:
        targets = installation.load(Kit.home)[installation.TARGETS]
        self.assertEqual(
            sorted((target["runtime"], target["component"]) for target in targets),
            sorted((runtime, component) for runtime in harness.RUNTIMES for component in COMPONENTS),
        )
        result = cli(Kit.home, "doctor", "--runtime", "all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            sorted(result.stdout.splitlines()),
            sorted(
                ["[kit] ok", "[briefs] ok", *(f"[{t['runtime']} {t['component']} {t['profile']}] ok" for t in targets)],
            ),
        )


class CodexInstalledTests(InstalledCase):
    """The installed Codex hooks walk the growth and compaction reminders."""

    runtime = "codex"

    def setUp(self) -> None:
        super().setUp()
        self.rollout = self.home / f".codex/sessions/2026/10/18/rollout-2026-10-18T09-00-00-{self.session}.jsonl"

    def ids(self) -> dict:
        return {"session_id": self.session, "transcript_path": str(self.rollout)}

    def tokens(self, count: int) -> None:
        harness.write_rollout(self.rollout, count, CODEX_WINDOW)

    def context(self, response: dict) -> str:
        return response["hookSpecificOutput"]["additionalContext"]

    def test_registered_commands_list_briefs_and_walk_both_reminders(self) -> None:
        brief = self.brief_file()
        context = self.context(self.fire("SessionStart-startup"))
        self.assertIn(str(brief), context)
        self.assertNotIn("# Orchestration", context)
        self.tokens(160_000)
        self.assertTrue(self.context(self.fire("UserPromptSubmit-root", prompt="Ship it")).startswith(GROWTH_TEXT))
        self.assertEqual(self.fire("PostToolUse-bash", tool_input={"command": "echo done"}), {})
        self.tokens(250_000)
        self.assertIn(COMPACTION_TEXT, self.context(self.fire("UserPromptSubmit-root", prompt="Next step")))
        self.assertEqual(self.fire("UserPromptSubmit-root", prompt="Next step"), {})
        self.assertEqual(self.walked(), WALK)


class GenieInstalledTests(InstalledCase):
    """The installed Genie hooks walk the growth and compaction reminders."""

    runtime = "genie"

    def setUp(self) -> None:
        super().setUp()
        self.rollout = self.home / f".genie/sessions/2026/10/18/rollout-2026-10-18T09-00-00-{self.session}.jsonl"

    def ids(self) -> dict:
        return {"session_id": self.session, "transcript_path": str(self.rollout)}

    def tokens(self, count: int) -> None:
        harness.write_rollout(self.rollout, count, CODEX_WINDOW)

    def context(self, response: dict) -> str:
        return response["hookSpecificOutput"]["additionalContext"]

    def test_registered_commands_list_briefs_and_walk_both_reminders(self) -> None:
        brief = self.brief_file()
        context = self.context(self.fire("SessionStart-startup"))
        self.assertIn(str(brief), context)
        self.assertNotIn("# Orchestration", context)
        self.tokens(160_000)
        self.assertTrue(self.context(self.fire("UserPromptSubmit-root", prompt="Ship it")).startswith(GROWTH_TEXT))
        self.assertEqual(self.fire("PostToolUse-exec", tool_input="text('done')"), {})
        self.tokens(250_000)
        self.assertIn(COMPACTION_TEXT, self.context(self.fire("UserPromptSubmit-root", prompt="Next step")))
        self.assertEqual(self.fire("UserPromptSubmit-root", prompt="Next step"), {})
        self.assertEqual(self.walked(), WALK)


class ClaudeInstalledTests(InstalledCase):
    """The installed Claude Code hooks walk the growth and compaction reminders."""

    runtime = "claude"

    def setUp(self) -> None:
        super().setUp()
        self.transcript = self.home / f".claude/projects/-dev-project/{self.session}.jsonl"

    def ids(self) -> dict:
        return {"session_id": self.session, "transcript_path": str(self.transcript)}

    def tokens(self, count: int) -> None:
        harness.append_transcript(self.transcript, harness.assistant_usage(count, "claude-sonnet-5-5"))

    def context(self, response: dict) -> str:
        return response["hookSpecificOutput"]["additionalContext"]

    def test_registered_commands_list_briefs_and_walk_both_reminders(self) -> None:
        self.assertIn(str(self.brief_file()), self.context(self.fire("SessionStart-startup")))
        self.tokens(120_000)
        self.assertEqual(self.fire("UserPromptSubmit-root", prompt="Ship it"), {})
        self.tokens(150_000)
        self.assertTrue(self.context(self.fire("UserPromptSubmit-root", prompt="Next step")).startswith(COMBINED_TEXT))
        self.assertEqual(self.fire("PostToolUse-bash", tool_input={"command": "echo done"}), {})
        self.tokens(300_000)
        self.assertTrue(self.context(self.fire("UserPromptSubmit-root", prompt="Then")).startswith(GROWTH_TEXT))
        self.assertEqual(self.fire("UserPromptSubmit-root", prompt="Then"), {})
        self.assertEqual(self.fire("PostCompact-auto"), {})
        self.assertEqual(self.walked(), WALK)


class CopilotInstalledTests(InstalledCase):
    """Exact installed Copilot commands deliver context and walk the growth and compaction reminders."""

    runtime = "copilot"

    def test_registered_commands_list_briefs_and_walk_both_reminders(self) -> None:
        driver = load_driver(self.runtime, self.home, self.project, self.session)
        driver.commands = Kit.commands[self.runtime]
        brief = self.brief_file()
        self.assertIn(str(brief), driver.fire("start").text)
        driver.tokens(160_000)
        self.assertIn(GROWTH_TEXT, driver.fire("prompt", prompt="Ship it").text)
        driver.tokens(265_000)
        compaction = driver.fire("prompt", prompt="Next step")
        self.assertFalse(compaction.blocked)
        self.assertIn(COMPACTION_TEXT, compaction.text)
        self.assertEqual(driver.fire("prompt", prompt="Next step").raw, {})
        self.assertEqual(self.walked(), WALK)


class OpenCodeInstalledTests(InstalledCase):
    """The command in the installed OpenCode plugin lists BRIEFs, walks the reminders and answers for the store."""

    runtime = "opencode"

    def test_registered_commands_list_briefs_and_walk_both_reminders(self) -> None:
        driver = load_driver(self.runtime, self.home, self.project, self.session)
        driver.commands = Kit.commands[self.runtime]
        brief = self.brief_file()
        self.assertIn(str(brief), driver.fire("start").text)
        driver.tokens(120_000)
        self.assertEqual(driver.fire("prompt").raw, {})
        driver.tokens(150_000)
        self.assertTrue(driver.fire("tool").text.startswith(COMBINED_TEXT))
        self.assertEqual(driver.fire("prompt").raw, {})
        driver.tokens(300_000)
        self.assertTrue(driver.fire("prompt").text.startswith(GROWTH_TEXT))
        self.assertEqual(self.walked(), WALK)

    def test_the_command_in_the_installed_skill_is_allowed(self) -> None:
        driver = load_driver(self.runtime, self.home, self.project, self.session)
        driver.commands = Kit.commands[self.runtime]
        skill = next(path for path in driver.installed_skills() if path.parent.name == "brief").read_text()
        command = next(line for line in skill.splitlines() if line.endswith(" find --project <directory>"))
        command = command.replace("<directory>", "x")
        self.assertEqual(driver.permission("shell", command, command=command), {"effect": "allow"})
        other = f"{command}; rm -r x"
        self.assertEqual(driver.permission("shell", other, command=other), {})


class BriefCommandTests(unittest.TestCase):
    """The command each installed skill names works from a project and shares one store."""

    def commands(self) -> dict[str, str]:
        """Read the command each runtime's installed skill gives the agent.

        Returns:
            Per runtime, the shell text before the action.
        """
        example = " find --project <directory>"
        found = {}
        for runtime in harness.RUNTIMES:
            skills = load_driver(runtime, Kit.home, Kit.project, "command").installed_skills()
            text = next(path for path in skills if path.parent.name == "brief").read_text()
            found[runtime] = next(line.removesuffix(example) for line in text.splitlines() if line.endswith(example))
        return found

    def run_command(self, command: str) -> str:
        result = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=Kit.project,
            capture_output=True,
            text=True,
            env=harness.hook_env(Kit.home),
            timeout=60,
            check=False,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""), command)
        return result.stdout.strip()

    def test_a_brief_created_in_one_runtime_is_shown_in_every_other(self) -> None:
        commands = self.commands()
        for runtime, command in commands.items():
            with self.subTest(runtime=runtime):
                body = f"Written from {runtime}."
                path = Path(self.run_command(f"{command} create 'Shared work' --stdin <<'BRIEF'\n{body}\nBRIEF"))
                self.assertTrue(briefs.belongs(briefs.read_brief(path), Kit.project))
                for other in commands.values():
                    self.assertIn(body, self.run_command(f"{other} show {path.name}"))

    def test_the_command_in_each_session_start_lists_what_the_session_start_leaves_out(self) -> None:
        project = Kit.home / "dev" / "it's a long-lived project"
        (project / ".git").mkdir(parents=True)
        oldest = harness.aged(harness.seed_brief(Kit.home, project, "Oldest work"))
        for index in range(LIST_LIMIT):
            harness.seed_brief(Kit.home, project, f"Newer work {index}")
        for runtime in harness.HOOK_RUNTIMES:
            with self.subTest(runtime=runtime):
                driver = load_driver(runtime, Kit.home, project, f"list-{runtime}")
                driver.commands = Kit.commands[runtime]
                text = driver.fire("start").text
                self.assertNotIn(str(oldest), text)
                command = re.search(r"This is a selection of recent BRIEFs\. .+ using `(.+)`\.", text)
                self.assertIsNotNone(command, text)
                self.assertIn(str(oldest), self.run_command(command[1]))


class OldHandoffTests(unittest.TestCase):
    """Handoff files from earlier versions are the user's: no command reads, changes or removes them."""

    def snapshot(self, root: Path) -> dict[str, tuple[int, int, bytes]]:
        """Record what a change to any file or directory would alter.

        Args:
            root: The handoff directory.

        Returns:
            Per path, its mode, modification time and, for a file, its bytes.
        """
        return {
            str(path): (path.stat().st_mode, path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"")
            for path in (root, *root.rglob("*"))
        }

    def test_handoff_files_survive_every_command_unchanged(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        store = home / ".context-guard" / "handoffs"
        old = {"task-0123456789abcdef.md": "# Task\nStatus: open\nWorkspace: /tmp\n", "notes/keep.txt": "mine\n"}
        seed(store, old)
        before = self.snapshot(store)
        project = home / "dev" / "project"
        (project / ".git").mkdir(parents=True)
        for command in ("install", "install", "doctor", "status", "uninstall"):
            result = cli(home, command, "--runtime", "all")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("handoffs", result.stdout + result.stderr)
            self.assertEqual(self.snapshot(store), before, command)
            for runtime, commands in registered(home).items():
                driver = load_driver(runtime, home, project, "old-data")
                driver.commands = commands or None
                self.assertNotIn("0123456789abcdef", driver.fire("start").text)
            self.assertEqual(self.snapshot(store), before, command)


class EarlierPluginAccessTests(unittest.TestCase):
    """A script install also reverses the access that an earlier version's Claude Code plugin helper recorded."""

    def test_only_the_recorded_rule_goes(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        settings = home / claude.CLAUDE_DIR / "settings.json"
        old = f"Edit(/{home}/.context-guard/handoffs/**)"
        seed(home, {f"{claude.CLAUDE_DIR}/settings.json": json.dumps({"permissions": {"allow": ["Bash(ls)"]}})})
        key = install.helper_key(claude.RETIRED_ACCESS, claude.RUNTIME, settings.parent)
        spec = InstallSpec(runtime=claude.RETIRED_ACCESS, grants=[Grant(settings, claude.ALLOW_KEYS, old)])
        install.apply(install.plan(spec, installation.load(home), key, home), home)
        self.assertIn(old, settings.read_text())
        result = cli(home, "install", "--runtime", "claude")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        allowed = json.loads(settings.read_text())["permissions"]["allow"]
        self.assertIn("Bash(ls)", allowed)
        self.assertNotIn(old, allowed)
        self.assertIsNone(installation.find(installation.load(home), key))


class UninstallTests(unittest.TestCase):
    """Uninstall restores user content and removes everything the kit added.

    JSON files keep their content but are reformatted; other user files stay byte for byte.
    """

    def install_then_uninstall(self, files: dict[str, str]) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        seed(home, {**files, **KEPT_FILES})
        self.assertEqual(cli(home, "install", "--runtime", "all").returncode, 0)
        project = home / "dev" / "project"
        (project / ".git").mkdir(parents=True)
        for runtime in harness.HOOK_RUNTIMES:
            fixture = load_driver(runtime, home, project, "uninstall").fixtures["start"]
            data = harness.payload(runtime, fixture, home, project)
            command = registered(home)[runtime][harness.read_fixture(runtime, fixture)["event"]]
            self.assertEqual(harness.run_hook(command, data, home, project).returncode, 0)
        result = cli(home, "uninstall", "--runtime", "all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return home

    def assert_restored(self, home: Path, files: dict[str, str]) -> None:
        for name, text in files.items():
            with self.subTest(file=name):
                if name.endswith(".json"):
                    self.assertEqual(json.loads((home / name).read_text()), json.loads(text))
                else:
                    self.assertEqual((home / name).read_bytes(), text.encode())
        self.assertFalse((home / ".context-guard/kit").exists())
        self.assertFalse(installation.record_path(home).exists())
        for name, text in KEPT_FILES.items():
            self.assertEqual((home / name).read_text(), text)
        self.assertFalse((home / ".context-guard/state").exists())
        leftovers = [
            str(p.relative_to(home))
            for runtime in (".grok", ".codex", ".genie", ".claude", ".copilot", ".config")
            for p in (home / runtime).rglob("*")
            if p.is_file() and p.relative_to(home).as_posix() not in files
        ]
        self.assertEqual(leftovers, [])

    def test_uninstall_restores_user_files(self) -> None:
        self.assert_restored(self.install_then_uninstall(USER_FILES), USER_FILES)

    def test_uninstall_restores_hand_formatted_user_files(self) -> None:
        files = {
            ".claude/settings.json": '{\n    "model": "opus"\n}',
            ".codex/config.toml": 'model = "gpt-6.1-sol"',
            ".genie/config.toml": 'model = "gpt-6.1-sol"',
        }
        self.assert_restored(self.install_then_uninstall(files), files)

    def test_engineering_only_install_registers_no_hooks_and_uninstalls_to_user_files(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        seed(home, {**USER_FILES, **KEPT_FILES})
        (home / ".context-guard/briefs").chmod(0o700)
        engineering = ("--runtime", "all", "--component", "engineering")
        result = cli(home, "install", *engineering)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(registered(home), {runtime: {} for runtime in harness.HOOK_RUNTIMES})
        result = cli(home, "doctor", "--runtime", "all")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(cli(home, "uninstall", *engineering).returncode, 0)
        self.assert_restored(home, USER_FILES)

    def test_a_users_own_skill_with_a_shipped_name_is_kept_reported_and_the_rest_installs(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        runtimes = (".claude", ".codex", ".config/opencode", ".copilot", ".genie", ".grok")
        mine = {f"{runtime}/skills/review/SKILL.md": "---\nname: review\n---\nMy own review.\n" for runtime in runtimes}
        seed(home, mine)
        engineering = ("--runtime", "all", "--component", "engineering")
        result = cli(home, "install", *engineering)
        self.assertNotEqual(result.returncode, 0)
        for name, text in mine.items():
            self.assertIn(f"conflict: {home / name}", result.stdout)
            self.assertEqual((home / name).read_text(), text)
            siblings = {path.parent.name for path in (home / name).parent.parent.glob("*/SKILL.md")}
            self.assertEqual(siblings, {"design", "investigation", "review", "verification"})
        self.assertEqual(cli(home, "uninstall", *engineering).returncode, 0)
        for name, text in mine.items():
            self.assertEqual((home / name).read_text(), text)
            self.assertEqual(len(list((home / name).parent.parent.glob("*/SKILL.md"))), 1)

    def test_install_into_an_empty_home_leaves_nothing_after_uninstall(self) -> None:
        self.assert_restored(self.install_then_uninstall({}), {})


if __name__ == "__main__":
    unittest.main()
