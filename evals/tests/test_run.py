"""One run from a fresh home to evidence, and what may pass between it and an endpoint."""

import dataclasses
import errno
import http.client
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest import mock

import cases
import claude
import confine
import targets
from arms import NONE, Arm
from evidence import CANCELLED, EXITED, REQUEST_LIMIT, TIME_LIMIT, Evidence, read_tree
from recorder import recorder, system_first
from run import conditions, execute, runs_directory
from support import FINISHED, KEY, StubTest, endpoint, stub_target
from targets import PAID, Target

CASE = dataclasses.replace(cases.load()["example"], seconds=20)


class ExecuteTest(StubTest):
    """The stub CLI does what each test scripts."""

    def run_stub(
        self,
        arm: str = "HEAD",
        status: int = 200,
        case: cases.Case = CASE,
        cancel: threading.Event | None = None,
        stream: tuple[bytes, ...] = FINISHED,
        **script: Any,  # noqa: ANN401
    ) -> Evidence:
        """Run the stub once.

        Args:
            arm: The arm.
            status: What the endpoint answers.
            case: The case.
            cancel: Ends the run early.
            stream: What a successful reply consists of.
            script: What the stub does.

        Returns:
            What `execute` returned.
        """
        with endpoint(status, stream=stream) as (url, received), mock.patch.dict(os.environ, {"STUB_KEY": KEY}):
            target = dataclasses.replace(stub_target(url, **script), key_env="STUB_KEY")
            run = execute(case, Arm.parse(arm), target, cancel)
        self.credentials = [authorization for _, authorization, _ in received]
        self.assertEqual(list(self.runs.iterdir()), [], "the disposable directory is still there")
        return run

    def test_evidence_of_a_finished_run(self) -> None:
        run = self.run_stub(write={"NOTES.md": "x", "../home/.context-guard/briefs/p/brief-1.md": "# B"})
        self.assertEqual(run.faults, [])
        self.assertEqual((run.stop, run.answer), (EXITED, "done"))
        self.assertEqual(run.changed(), {"NOTES.md"})
        self.assertEqual(run.briefs, {"p/brief-1.md": "# B"})
        self.assertEqual([action["tool"] for action in run.actions], ["Write"])
        self.assertEqual((run.summary["requests"], run.summary["output_tokens"]), (1, 3))

    def test_the_endpoint_gets_the_credential_and_nothing_else_does(self) -> None:
        echo = (f"event: error\ndata: {KEY[:7]}".encode(), f"{KEY[7:]}\n\n".encode())
        for status, stream in ((200, FINISHED), (401, FINISHED), (200, echo)):
            with self.subTest(status=status, stream=stream):
                run = self.run_stub(status=status, stream=stream, repeats_reply=True)
                self.assertEqual(self.credentials, [f"Bearer {KEY}"])
                self.assertNotIn(KEY, json.dumps(dataclasses.asdict(run)))

    def test_an_arm_without_context_guard_receives_none(self) -> None:
        run = self.run_stub(arm=NONE, no_hook=True)
        self.assertEqual(run.faults, [])
        self.assertNotIn(".context-guard", run.details["first_request"])

    def test_environment_faults_are_reported(self) -> None:
        for script, fault in (
            ({"ignores_guidance": True}, "the endpoint did not receive"),
            ({"ignores_guidance": True, "edits_guidance": True}, "the endpoint did not receive"),
            ({"hook_event": "Stop"}, "the SessionStart hook did not run"),
            ({"hook": 1}, "the SessionStart hook failed"),
            ({"requests": 0}, "no model request was made"),
            ({"status": 500}, "the session failed"),
            ({"status": 500, "hides_error": True}, "the last model request failed"),
            ({"stream": FINISHED[:1]}, "the reply ended early"),
            ({"stream": (*FINISHED[:1], b"data: message_stop\n\n")}, "the reply ended early"),
            ({"stream": (*FINISHED[:1], b"event: message_stop\n")}, "the reply ended early"),
            ({"counts_guidance": True}, "the endpoint did not receive"),
            ({"counts_guidance": True, "requests": 0}, "no model request was made"),
            ({"exit": 1}, "the session failed with status 1"),
            ({"fails": True, "hangs": 60, "case": dataclasses.replace(CASE, seconds=3)}, "the session failed"),
        ):
            with self.subTest(script=script):
                self.assertIn(fault, "\n".join(self.run_stub(**script).faults))

    def test_a_complete_reply_may_end_in_a_comment(self) -> None:
        self.assertEqual(self.run_stub(stream=(*FINISHED, b":" + b" " * 5000 + b"\n\n")).faults, [])

    def test_a_workspace_that_cannot_be_read_is_no_evidence(self) -> None:
        with self.assertRaises(PermissionError):
            self.run_stub(write={".claude/settings.json": "{}"}, locks=".claude", mode=0)

    def test_every_kind_of_change_is_visible(self) -> None:
        run = self.run_stub(write={".claude/settings.json": "{}"}, links={"home": "/Users"}, locks=".claude")
        self.assertEqual(run.changed(), {".claude/settings.json", "home"})
        self.assertEqual(run.files["home"], "<link to /Users>")

    def test_files_beside_the_cli_are_unreadable(self) -> None:
        neighbour = self.root / "bin" / "private.txt"
        neighbour.write_text("private")
        self.assertEqual(self.run_stub(read=str(neighbour)).answer, "PermissionError")

    def test_code_under_check_gets_no_input_of_the_host(self) -> None:
        script = "from evidence import Evidence; r = Evidence('case', '', {}, {}).python('-c', 'print(input())'); "
        script += "print(r.returncode, r.stdout)"
        argv = [sys.executable, "-c", script]
        source = Path(confine.__file__).parent
        result = subprocess.run(argv, cwd=source, input="private", capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.split(), ["1"])

    def test_code_under_check_may_print_anything(self) -> None:
        result = Evidence("case", "", {}, {}).python("-c", "import sys; sys.stdout.buffer.write(b'\\xff')")
        self.assertEqual((result.returncode, result.stdout), (0, "\ufffd"))

    def test_code_under_check_leaves_no_process(self) -> None:
        code = "import subprocess, sys; quiet = subprocess.DEVNULL; print(subprocess.Popen([sys.executable, '-c', "
        code += "'import time; time.sleep(60)'], stdout=quiet, stderr=quiet, start_new_session=True).pid)"
        result = Evidence("case", "", {}, {}).python("-c", code)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRaises(ProcessLookupError, os.kill, int(result.stdout), 0)

    def test_a_workspace_replaced_by_a_link_is_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            (Path(outside) / "private.txt").write_text("private")
            with self.assertRaisesRegex(ValueError, "replaced by a link"):
                self.run_stub(workspace_becomes=outside)

    def test_a_directory_that_becomes_a_link_while_it_is_read_is_not_followed(self) -> None:
        inside, outside = self.root / "inside", self.root / "outside"
        for directory in (inside / "notes", outside):
            directory.mkdir(parents=True)
            (directory / "a.txt").write_text(directory.name)
        self.assertEqual(read_tree(inside), {"notes/a.txt": "notes"})

        def swap(path: Path) -> bool:
            if path.name == "a.txt":
                path.parent.rename(self.root / "moved")
                path.parent.symlink_to(outside)
            return False

        with mock.patch.object(Path, "is_symlink", swap), self.assertRaises(OSError) as caught:
            read_tree(inside)
        self.assertEqual(caught.exception.errno, errno.ELOOP)

    def cancel_after_acting(self, cancel: threading.Event) -> None:
        """Cancel once the stub has done everything it was scripted to do, however slow the machine is.

        Args:
            cancel: Set then, or never if the stub does not get there.
        """
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if list(self.runs.glob("*/tmp/acted")):
                cancel.set()
                return
            time.sleep(0.05)

    def test_a_stopped_run_keeps_its_evidence_and_leaves_no_process(self) -> None:
        cancel = threading.Event()
        for reason, case, script in (
            (TIME_LIMIT, dataclasses.replace(CASE, seconds=6), {}),
            (REQUEST_LIMIT, dataclasses.replace(CASE, requests=2), {"requests": 3}),
            (CANCELLED, CASE, {}),
        ):
            with self.subTest(reason=reason):
                if reason == CANCELLED:
                    threading.Thread(target=self.cancel_after_acting, args=(cancel,), daemon=True).start()
                run = self.run_stub(case=case, cancel=cancel, write={"NOTES.md": "x"}, sleep=60, child=True, **script)
                self.assertEqual((run.stop, run.faults), (reason, []))
                self.assertLessEqual(len(self.credentials), case.requests)
                self.assertEqual(run.changed(), {"NOTES.md"})
                self.assertRaises(ProcessLookupError, os.kill, int(run.details["stderr"]), 0)


class ConfinementTest(StubTest):
    """What a run can reach on this machine."""

    def read(self, path: str | Path) -> str:
        """Let a confined program read a path.

        Args:
            path: The path.

        Returns:
            The last line it wrote to standard error.
        """
        code = "import os, sys; p = sys.argv[1]; os.listdir(p) if os.path.isdir(p) else open(p).read()"
        self.runs.mkdir(exist_ok=True)
        argv = confine.command(["python3", "-c", code, str(path)], self.runs)
        env = {"PATH": confine.system_path(), "HOME": str(self.runs)}
        result = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        return (result.stderr.splitlines() or [""])[-1]

    def test_the_real_home_and_temporary_files_are_unreadable(self) -> None:
        self.assertEqual(self.read(self.runs), "")
        self.assertIn("PermissionError", self.read(Path.home()))
        for directory in ("/private/tmp", tempfile.gettempdir()):
            with self.subTest(directory=directory), tempfile.NamedTemporaryFile(dir=directory) as file:
                self.assertIn("PermissionError", self.read(file.name))

    def test_system_tools_work_quietly(self) -> None:
        self.runs.mkdir()
        for tool in ("git", "python3"):
            argv = confine.command([tool, "--version"], self.runs)
            env = {"PATH": confine.system_path(), "HOME": str(self.runs)}
            result = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(result.stderr, "", tool)

    def test_nothing_starts_or_stops_outside_the_confinement(self) -> None:
        program = self.runs / "Probe.app" / "Contents" / "MacOS" / "Probe"
        program.parent.mkdir(parents=True)
        program.write_text("#!/bin/sh\n")
        program.chmod(0o755)
        (program.parents[1] / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Probe"}))
        with subprocess.Popen(["/bin/sleep", "60"]) as other:
            for argv in (["/usr/bin/open", "-g", str(program.parents[2])], ["/bin/kill", str(other.pid)]):
                with self.subTest(argv=argv):
                    result = subprocess.run(confine.command(argv, self.runs), capture_output=True, check=False)
                    self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(other.poll())
            other.kill()

    def test_the_environment_of_other_processes_is_unreadable(self) -> None:
        self.runs.mkdir()
        code = "import ctypes, sys; libc = ctypes.CDLL(None, use_errno=True); size = ctypes.c_size_t(1 << 20)\n"
        code += "for kind in (38, 49):  # KERN_PROCARGS and KERN_PROCARGS2\n"
        code += "    name, data = (ctypes.c_int * 3)(1, kind, int(sys.argv[1])), ctypes.create_string_buffer(1 << 20)\n"
        code += "    failed = libc.sysctl(name, 3, data, ctypes.byref(size), None, 0)\n"
        code += "    print(ctypes.get_errno() if failed else data.raw[:size.value])"
        argv = confine.command(["python3", "-c", code, str(os.getpid())], self.runs)
        env = {"PATH": confine.system_path(), "HOME": str(self.runs)}
        result = subprocess.run(argv, cwd=self.runs, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.split("\n")[:2], [str(errno.EPERM)] * 2)

    def test_other_platforms_are_refused(self) -> None:
        with mock.patch.object(sys, "platform", "linux"), self.assertRaises(confine.ConfinementError):
            confine.command(["true"], self.runs)

    def test_a_run_directory_that_others_can_write_is_refused(self) -> None:
        self.assertEqual(runs_directory(), self.runs)
        with mock.patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(PermissionError):
            runs_directory()
        self.runs.chmod(0o770)
        self.assertRaises(PermissionError, runs_directory)


class ConditionsTest(StubTest):
    """What keeps two runs from being compared."""

    def test_each_condition_counts(self) -> None:
        target = stub_target("http://one.invalid")
        usual = conditions(CASE, target)
        others = [conditions(dataclasses.replace(CASE, seconds=21), target)]
        changes: list[dict[str, Any]] = [
            {"base_url": "http://two.invalid"},
            {"model": "another"},
            {"parallel": 9},
            {"accepts_later_system_messages": False},
            {"body": {"temperature": 0}},
            {"environment": {"A": "1"}},
        ]
        others.extend(conditions(CASE, dataclasses.replace(target, **change)) for change in changes)
        with mock.patch.object(claude, "find", return_value=(Path("claude"), "another")):
            others.append(conditions(CASE, target))
        with mock.patch.object(Path, "read_text", return_value="another runner"):
            others.append(conditions(CASE, target))
        self.assertEqual(usual, conditions(CASE, target))
        for number, other in enumerate(others):
            with self.subTest(number=number):
                self.assertNotEqual(other, usual)


class RecorderTest(unittest.TestCase):
    """What passes between a run and an endpoint that costs money."""

    def ask(self, port: int, token: str, path: str = "/v1/messages", body: str = '{"model": "dear"}') -> int:
        """Send one request.

        Args:
            port: The recorder's port.
            token: The caller's token.
            path: The path.
            body: The body.

        Returns:
            The status.
        """
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("POST", path, body, {"authorization": f"Bearer {token}"})
        return connection.getresponse().status

    def test_only_model_requests_of_the_run_leave_and_with_the_target_s_settings(self) -> None:
        with endpoint() as (url, received):
            provider = {"provider": {"only": ["one"]}}
            target = dataclasses.replace(stub_target(url), model="cheap", body=provider)
            with recorder(target, KEY, limit=1) as (port, recording):
                self.assertEqual(self.ask(port, "guess"), HTTPStatus.FORBIDDEN)
                self.assertEqual(self.ask(port, recording.token, "/v1/key"), HTTPStatus.NOT_FOUND)
                self.assertEqual(self.ask(port, recording.token, body="[]"), HTTPStatus.BAD_REQUEST)
                self.assertFalse(recording.exhausted)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.OK)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.TOO_MANY_REQUESTS)
                self.assertTrue(recording.exhausted)
        self.assertEqual(received, [("/api/v1/messages", f"Bearer {KEY}", {"model": "cheap", **provider})])

    def test_a_stream_arrives_complete_and_line_by_line(self) -> None:
        seen = threading.Event()

        def stream() -> Iterator[bytes]:
            yield b"event: message_start\n"
            seen.wait(10)
            yield b"data: {}\n\nevent: message_stop\n\n"

        with endpoint(stream=stream()) as (url, _), recorder(stub_target(url), None, limit=1) as (port, recording):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("POST", "/v1/messages", "{}", {"authorization": f"Bearer {recording.token}"})
            reply = connection.getresponse()
            self.assertEqual(reply.readline(), b"event: message_start\n")
            seen.set()
            self.assertEqual(reply.read(), b"data: {}\n\nevent: message_stop\n\n")

    def test_a_caller_that_leaves_is_no_failure_of_the_endpoint(self) -> None:
        left = threading.Event()

        def stream() -> Iterator[bytes]:
            yield b"event: message_start\n"
            left.wait(10)
            for _ in range(200):
                yield b"data: " + b"x" * 65536 + b"\n"

        with endpoint(stream=stream()) as (url, _), recorder(stub_target(url), None, limit=1) as (port, recording):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("POST", "/v1/messages", "{}", {"authorization": f"Bearer {recording.token}"})
            reply = connection.getresponse()
            reply.readline()
            reply.close()
            connection.close()
            left.set()
            deadline = time.monotonic() + 10
            while not recording.exchanges and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual([entry.get("error") for entry in recording.exchanges], [None])

    def test_a_request_still_running_at_the_end_delays_nothing_and_is_not_recorded(self) -> None:
        with endpoint(delay=2) as (url, received):
            with recorder(stub_target(url), None, limit=5) as (port, recording):
                caller = threading.Thread(target=self.ask, args=(port, recording.token))
                caller.start()
                while not received and caller.is_alive():
                    time.sleep(0.01)
                ended = time.monotonic()
            self.assertLess(time.monotonic() - ended, 1)
            caller.join()
        self.assertEqual((recording.admitted, recording.exchanges), (1, []))

    def test_later_system_text_moves_into_user_messages_in_order(self) -> None:
        messages = [
            {"role": "user", "content": "task"},
            {"role": "system", "content": [{"type": "text", "text": "skills"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
            {"role": "system", "content": "note"},
        ]
        sent = system_first({"system": "s", "messages": messages})
        self.assertEqual(sent["system"], "s")
        self.assertEqual(
            [(message["role"], [block["text"] for block in message["content"]]) for message in sent["messages"]],
            [
                ("user", ["task", "<system-reminder>\nskills\n</system-reminder>"]),
                ("assistant", ["ok"]),
                ("user", ["<system-reminder>\nnote\n</system-reminder>"]),
            ],
        )

    def test_system_messages_move_only_for_a_target_that_loses_them(self) -> None:
        body = json.dumps({"messages": [{"role": "user", "content": "a"}, {"role": "system", "content": "b"}]})
        for accepts, roles in ((True, ["user", "system"]), (False, ["user"])):
            with self.subTest(accepts=accepts), endpoint() as (url, received):
                target = dataclasses.replace(stub_target(url), accepts_later_system_messages=accepts)
                with recorder(target, None, limit=1) as (port, recording):
                    self.ask(port, recording.token, body=body)
                self.assertEqual([message["role"] for message in received[0][2]["messages"]], roles)


class TargetTest(unittest.TestCase):
    """How targets are read and guarded."""

    def test_a_paid_target_needs_authorization_and_a_credential(self) -> None:
        target = Target("dear", "https://x.invalid", "m", True, 1, True, key_env="DEAR_KEY")  # noqa: FBT003
        for allowed in ("", "true", "another"):
            with (
                self.subTest(allowed=allowed),
                mock.patch.dict(os.environ, {"DEAR_KEY": KEY, PAID: allowed}),
                self.assertRaisesRegex(targets.TargetError, "costs money"),
            ):
                target.credential()
        with mock.patch.dict(os.environ, {"DEAR_KEY": KEY, PAID: "dear"}):
            self.assertEqual(target.credential(), KEY)
        with (
            mock.patch.dict(os.environ, {"DEAR_KEY": "", PAID: "dear"}),
            self.assertRaisesRegex(targets.TargetError, "DEAR_KEY"),
        ):
            target.credential()

    def test_the_repository_s_targets_are_valid_and_the_hosted_one_is_paid(self) -> None:
        self.assertFalse(targets.load("local").paid)
        self.assertTrue(targets.load("openrouter").paid)

    def test_unknown_and_malformed_targets_are_refused(self) -> None:
        good = {"base_url": '"http://x"', "model": '"m"', "paid": "false", "parallel": "1"}
        good["accepts_later_system_messages"] = "true"
        for change, reason in (
            ({}, None),
            ({"accepts_later_system_messages": None}, "accepts_later_system_messages"),
            ({"accepts_later_system_messages": '"false"'}, "accepts_later_system_messages"),
            ({"paid": "0"}, "paid"),
            ({"parallel": "0"}, "parallel"),
            ({"parallel": "true"}, "parallel"),
            ({"key_env": '"KEY"'}, "https"),
            ({"key_env": '"KEY"', "base_url": '"https://x"'}, None),
            ({"key_env": '"KEY"', "base_url": '"http://[::1]:1"'}, None),
            ({"base_url": '"ftp://x"'}, "not an HTTP address"),
            ({"base_url": '"http://x:bad"'}, "[Pp]ort"),
            ({"base_url": '"http://x:70000"'}, "[Pp]ort"),
            ({"name": '"other"'}, "name"),
            ({"environment": "{ A = 1 }"}, "environment"),
            ({"typo": "1"}, "typo"),
        ):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                file = Path(directory) / "targets.toml"
                entry = {key: value for key, value in {**good, **change}.items() if value is not None}
                file.write_text("\n".join(["[new]", *(f"{key} = {value}" for key, value in entry.items())]))
                with self.assertRaisesRegex(targets.TargetError, "unknown target 'other'.*new"):
                    targets.load("other", file)
                if reason:
                    with self.assertRaisesRegex(targets.TargetError, reason):
                        targets.load("new", file)
                else:
                    self.assertEqual(targets.load("new", file).model, "m")


if __name__ == "__main__":
    unittest.main()
