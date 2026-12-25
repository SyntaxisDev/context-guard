"""Install engine contracts: planning, conflicts, reversal, grants, the record, doctor and the kit copy."""

import errno
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from core import install, installation, kit
from core.install_spec import Grant, InstallSpec, JsonMerge, TextEdit

HOOK_KEY = "context-guard"
ALLOW = ("permissions", "allow")


def hook_command(kit_root: Path, python: Path, runtime: str) -> str:
    return f"{python} {kit_root}/adapters/{runtime}/hooks.py session"


def merge_hooks(command: str) -> tuple[Callable[[dict], dict], Callable[[dict], dict]]:
    def merge(data: dict) -> dict:
        data.setdefault("hooks", {})[HOOK_KEY] = command
        return data

    def unmerge(data: dict) -> dict:
        hooks = data.get("hooks", {})
        hooks.pop(HOOK_KEY, None)
        if not hooks:
            data.pop("hooks", None)
        return data

    return merge, unmerge


def append_marker(text: str) -> str:
    return text if "context-guard = on" in text else text + "context-guard = on\n"


def remove_marker(text: str) -> str:
    return text.replace("context-guard = on\n", "")


def fake_spec(home: Path, kit_root: Path, python: Path, _config: dict, runtime: str = "fake") -> InstallSpec:
    """A runtime mapping stand-in: owned files, a hook merge and a text edit.

    Returns:
        The spec, rooted at `<home>/.<runtime>-home`.
    """
    base = home / f".{runtime}-home"
    merge, unmerge = merge_hooks(hook_command(kit_root, python, runtime))
    return InstallSpec(
        runtime,
        files={base / "agents" / "scout.md": "scout\n", base / "rules" / "policy.md": "policy\n"},
        json_merges=[JsonMerge(base / "settings.json", merge, unmerge)],
        text_edits=[TextEdit(base / "config.toml", append_marker, remove_marker)],
    )


def snapshot(root: Path, ignored: tuple[str, ...] = ()) -> dict:
    found = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if any(relative == item or relative.startswith(item + "/") for item in ignored):
            continue
        if path.is_symlink():
            found[relative] = f"<link {path.readlink()}>"
        else:
            found[relative] = path.read_bytes() if path.is_file() else "<dir>"
    return found


def semantic_snapshot(root: Path, ignored: tuple[str, ...] = ()) -> dict:
    """Snapshot a tree with JSON files parsed, since uninstall preserves their content but not their formatting.

    Args:
        root: The tree to read.
        ignored: Relative paths to leave out, with everything below them.

    Returns:
        `snapshot` with each `.json` file's bytes replaced by its parsed value.
    """
    found = snapshot(root, ignored)
    return {
        relative: json.loads(value) if relative.endswith(".json") and isinstance(value, bytes) else value
        for relative, value in found.items()
    }


class EngineCase(unittest.TestCase):
    """A temporary home with the fake spec installed through the engine as one record target."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.kit = kit.kit_dir(self.home)
        self.python = kit.venv_python(self.kit)
        self.base = self.home / ".fake-home"
        self.key = self.target_key("fake")
        self.record_file = installation.record_path(self.home)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def target_key(self, runtime: str) -> tuple:
        return installation.entry_key(
            installation.TARGETS,
            {"runtime": runtime, "profile": str(self.base), "component": installation.ORCHESTRATION},
        )

    def spec(self, **changes: object) -> InstallSpec:
        spec = fake_spec(self.home, self.kit, self.python, {})
        return InstallSpec(**{**spec.__dict__, **changes})

    def entry(self, key: tuple | None = None) -> dict:
        return installation.find(installation.load(self.home), key or self.key) or {}

    def install(self, spec: InstallSpec | None = None, *, key: tuple | None = None) -> install.Plan:
        record = installation.load(self.home)
        plan = install.plan(spec or self.spec(), record, key or self.key)
        install.apply(plan, self.home)
        return plan

    def uninstall(self, spec: InstallSpec | None = None, *, key: tuple | None = None) -> install.Plan:
        plan = install.plan_uninstall(spec or self.spec(), installation.load(self.home), key or self.key)
        install.apply(plan, self.home)
        return plan

    def write(self, relative: str, text: str) -> Path:
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path


class PlanTests(EngineCase):
    """Planning is side-effect free, idempotent, recorded in the installation record and conflict-aware."""

    def test_plan_writes_nothing(self) -> None:
        self.write("settings.json", '{"theme": "dark"}\n')
        before = snapshot(self.home)
        plan = install.plan(self.spec(), installation.empty(), self.key)
        self.assertTrue(plan.changes)
        self.assertEqual(snapshot(self.home), before)

    def test_reinstall_is_idempotent(self) -> None:
        self.install()
        before = snapshot(self.home)
        plan = self.install()
        self.assertEqual((plan.changes, plan.conflicts), ([], []))
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(install.describe(plan, dry_run=False), ["[fake] up to date"])

    def test_an_edit_notice_is_reported_as_a_note_without_a_conflict(self) -> None:
        config = self.base / "config.toml"
        edit = TextEdit(config, append_marker, remove_marker, lambda text: "finish it" if "on" in text else "")
        self.install()
        plan = self.install(self.spec(text_edits=[edit]))
        self.assertEqual((plan.changes, plan.conflicts), ([], []))
        self.assertEqual(
            install.describe(plan, dry_run=False), ["[fake] up to date", f"[fake] note: {config}: finish it"]
        )

    def test_record_holds_the_target_with_hashes_merges_and_edits(self) -> None:
        self.install()
        entry = self.entry()
        self.assertEqual(
            (entry["runtime"], entry["profile"], entry["component"]), ("fake", str(self.base), "orchestration")
        )
        self.assertEqual(entry["files"][str(self.base / "agents" / "scout.md")], install.digest("scout\n"))
        self.assertEqual(entry["merges"][str(self.base / "settings.json")], {"created": True})
        self.assertEqual(entry["edits"][str(self.base / "config.toml")], {"created": True})

    def test_user_edited_owned_file_is_a_conflict_showing_its_diff(self) -> None:
        self.install()
        agent = self.write("agents/scout.md", "my scout\n")
        plan = self.install()
        self.assertEqual([c.path for c in plan.conflicts], [agent])
        self.assertIn("-my scout", plan.conflicts[0].message)
        self.assertEqual(agent.read_text(), "my scout\n")

    def test_unrecorded_existing_file_is_a_conflict_unless_identical(self) -> None:
        agent = self.write("agents/scout.md", "hand written\n")
        rule = self.write("rules/policy.md", "policy\n")
        plan = self.install()
        self.assertEqual([c.path for c in plan.conflicts], [agent])
        self.assertEqual(agent.read_text(), "hand written\n")
        self.assertIn(str(rule), self.entry()["files"])

    def test_a_file_another_entry_owns_is_left_to_it(self) -> None:
        self.install()
        other = self.target_key("other")
        plan = self.install(key=other)
        self.assertNotIn(str(self.base / "agents" / "scout.md"), self.entry(other)["files"])
        self.assertEqual(plan.conflicts, [])
        self.uninstall(key=other)
        self.assertEqual((self.base / "agents" / "scout.md").read_text(), "scout\n")

    def shared_specs(self) -> tuple[Path, dict[tuple, InstallSpec]]:
        """Set up two profiles whose `skills/` directories are symlinks to one directory.

        Returns:
            The shared skill file, and the spec of each target by its record key.
        """
        shared = self.home / "shared"
        shared.mkdir()
        specs = {}
        for name in ("first", "second"):
            (self.home / name).mkdir()
            (self.home / name / "skills").symlink_to(shared)
            path = self.home / name / "skills" / "review" / "SKILL.md"
            specs[self.target_key(name)] = InstallSpec(name, files={path: "v1\n"})
        return shared / "review" / "SKILL.md", specs

    def test_a_file_two_entries_reach_through_symlinked_directories_goes_with_the_last_one(self) -> None:
        skill, specs = self.shared_specs()
        for order in (list(specs), list(reversed(specs))):
            with self.subTest(first_removed=order[0]):
                for key, spec in specs.items():
                    self.assertEqual(self.install(spec, key=key).conflicts, [])
                self.assertEqual(self.uninstall(specs[order[0]], key=order[0]).conflicts, [])
                self.assertEqual(skill.read_text(), "v1\n")
                self.assertEqual(self.uninstall(specs[order[1]], key=order[1]).conflicts, [])
                self.assertEqual(list(skill.parent.parent.iterdir()), [])

    def test_a_shared_file_updated_through_one_entry_is_still_recognised_by_the_other(self) -> None:
        skill, specs = self.shared_specs()
        for key, spec in specs.items():
            self.install(spec, key=key)
        first, second = specs
        updated = InstallSpec("first", files=dict.fromkeys(specs[first].files, "v2\n"))
        self.assertEqual(self.install(updated, key=first).conflicts, [])
        self.assertEqual(self.uninstall(updated, key=first).conflicts, [])
        self.assertEqual(skill.read_text(), "v2\n")
        self.assertEqual(self.uninstall(specs[second], key=second).conflicts, [])
        self.assertFalse(skill.exists())

    def test_a_missing_shared_file_rewritten_by_a_new_entry_is_still_recognised_by_the_other(self) -> None:
        skill, specs = self.shared_specs()
        first, second = specs
        skill.parent.mkdir()
        self.install(specs[second], key=second)
        skill.unlink()
        updated = InstallSpec("first", files=dict.fromkeys(specs[first].files, "v2\n"))
        self.assertEqual(self.install(updated, key=first).conflicts, [])
        self.assertEqual(self.uninstall(specs[second], key=second).conflicts, [])
        self.assertEqual(skill.read_text(), "v2\n")

    def test_an_edited_shared_file_no_longer_installed_conflicts_for_every_owner(self) -> None:
        skill, specs = self.shared_specs()
        for key, spec in specs.items():
            self.install(spec, key=key)
        skill.write_text("mine\n")
        for key, spec in specs.items():
            plan = install.plan(InstallSpec(spec.runtime), installation.load(self.home), key)
            self.assertEqual([conflict.path for conflict in plan.conflicts], list(spec.files))

    def test_a_symlink_to_another_entrys_file_does_not_keep_that_file(self) -> None:
        real, link = self.home / "first" / "SKILL.md", self.home / "second" / "SKILL.md"
        first, second = self.target_key("first"), self.target_key("second")
        self.install(InstallSpec("first", files={real: "v1\n"}), key=first)
        self.install(InstallSpec("second", files={link: "v1\n"}), key=second)
        link.unlink()
        link.symlink_to(real)
        self.uninstall(InstallSpec("first"), key=first)
        self.assertFalse(real.exists())
        plan = self.uninstall(InstallSpec("second"), key=second)
        self.assertEqual([conflict.path for conflict in plan.conflicts], [link])

    def test_an_install_whose_every_part_conflicts_records_no_target(self) -> None:
        agent = self.write("agents/scout.md", "hand written\n")
        plan = self.install(InstallSpec("fake", files={agent: "scout\n"}))
        self.assertEqual([conflict.path for conflict in plan.conflicts], [agent])
        self.assertIsNone(plan.entry)
        self.assertEqual(self.entry(), {})

    def test_rewrite_replaces_whole_files_and_keeps_links_and_modes(self) -> None:
        real = self.home / "dotfiles" / "settings.json"
        real.parent.mkdir()
        real.write_text('{"theme": "dark"}\n')
        settings = self.base / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.symlink_to(real)
        self.install()
        self.assertTrue(settings.is_symlink())
        self.assertIn("hooks", json.loads(real.read_text()))
        agent = self.base / "agents" / "scout.md"
        agent.chmod(0o640)
        with agent.open() as reader:
            self.install(self.spec(files={**self.spec().files, agent: "scout v2\n"}))
            self.assertEqual(reader.read(), "scout\n")
        self.assertEqual(agent.read_text(), "scout v2\n")
        self.assertEqual(agent.stat().st_mode & 0o777, 0o640)
        self.assertFalse(list(self.home.rglob("*.tmp")))

    def test_a_dangling_symlink_at_an_owned_path_conflicts_and_nothing_is_created_at_its_target(self) -> None:
        self.install()
        agent = self.base / "agents" / "scout.md"
        outside = self.home / "elsewhere" / "scout.md"
        agent.unlink()
        agent.symlink_to(outside)
        plan = self.install()
        self.assertEqual([conflict.path for conflict in plan.conflicts], [agent])
        self.assertIn(install.SYMLINK, plan.conflicts[0].message)
        plan = self.uninstall()
        self.assertEqual([conflict.path for conflict in plan.conflicts], [agent])
        self.assertTrue(agent.is_symlink())
        self.assertFalse(outside.parent.exists())

    def test_removed_spec_file_is_retired_only_when_unmodified(self) -> None:
        self.install()
        files = dict(self.spec().files)
        rule = self.base / "rules" / "policy.md"
        del files[rule]
        self.install(self.spec(files=files))
        self.assertFalse(rule.exists())
        self.assertNotIn(str(rule), self.entry()["files"])

    def test_a_file_added_to_the_spec_of_an_installed_entry_is_installed_on_reinstall(self) -> None:
        self.install()
        skill = self.base / "skills" / "review" / "SKILL.md"
        self.install(self.spec(files={**self.spec().files, skill: "review\n"}))
        self.assertEqual(skill.read_text(), "review\n")
        self.assertIn(str(skill), self.entry()["files"])

    def test_an_unreadable_record_is_refused_and_left_unchanged(self) -> None:
        self.install()
        self.record_file.write_text("{broken")
        with self.assertRaises(installation.RecordError):
            installation.load(self.home)
        plan = install.plan(self.spec(files={self.base / "new.md": "new\n"}), installation.empty(), self.key)
        self.assertTrue(plan.changes)
        before = snapshot(self.home)
        with self.assertRaises(installation.RecordError):
            install.apply(plan, self.home)
        self.assertEqual(snapshot(self.home), before)


class MergeAndEditTests(EngineCase):
    """JSON merges and text edits keep user content and reverse to the user's settings."""

    def test_json_merge_preserves_unrelated_keys_and_unmerge_restores(self) -> None:
        original = {"theme": "dark", "hooks": {"other": "keep"}}
        settings = self.write("settings.json", json.dumps(original))
        self.install()
        merged = json.loads(settings.read_text())
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["hooks"]["other"], "keep")
        self.assertIn(f"{self.kit}/adapters/fake/hooks.py", merged["hooks"][HOOK_KEY])
        self.uninstall()
        self.assertEqual(json.loads(settings.read_text()), original)

    def test_uninstall_keeps_settings_the_user_changed_since_install(self) -> None:
        settings = self.write("settings.json", '{"theme":   "dark",\n "hooks": {"other": "keep"}}')
        self.install()
        settings.write_text(json.dumps(json.loads(settings.read_text()) | {"font": 14}))
        self.uninstall()
        self.assertEqual(json.loads(settings.read_text()), {"theme": "dark", "hooks": {"other": "keep"}, "font": 14})

    def test_install_leaves_a_file_already_holding_our_merge_untouched(self) -> None:
        self.install()
        settings = self.base / "settings.json"
        reformatted = json.dumps(json.loads(settings.read_text()), indent=4)
        settings.write_text(reformatted)
        plan = self.install()
        self.assertNotIn(settings, [change.path for change in plan.changes])
        self.assertEqual(settings.read_text(), reformatted)

    def test_merge_into_invalid_json_is_a_conflict(self) -> None:
        settings = self.write("settings.json", "{not json")
        plan = self.install()
        self.assertEqual([c.path for c in plan.conflicts], [settings])
        self.assertEqual(settings.read_text(), "{not json")

    def test_created_merge_and_edit_targets_are_removed_on_uninstall(self) -> None:
        self.install()
        self.assertTrue((self.base / "settings.json").exists())
        self.uninstall()
        self.assertFalse((self.base / "settings.json").exists())
        self.assertFalse((self.base / "config.toml").exists())

    def test_an_existing_merge_target_left_empty_is_kept_as_an_empty_object(self) -> None:
        settings = self.write("settings.json", json.dumps({"hooks": {HOOK_KEY: "an older install"}}))
        self.install()
        self.uninstall()
        self.assertEqual(json.loads(settings.read_text()), {})

    def test_existing_empty_merge_target_is_restored_not_removed(self) -> None:
        settings = self.write("settings.json", "{}\n")
        self.install()
        self.uninstall()
        self.assertEqual(settings.read_text(), "{}\n")

    def test_text_edit_revert_keeps_user_text(self) -> None:
        config = self.write("config.toml", "model = 'x'\n")
        self.install()
        self.assertEqual(config.read_text(), "model = 'x'\ncontext-guard = on\n")
        self.uninstall()
        self.assertEqual(config.read_text(), "model = 'x'\n")

    def test_a_bound_merge_sees_the_values_it_recorded(self) -> None:
        seen = []

        def bound(installed: dict) -> JsonMerge:
            seen.append(installed)
            merge, unmerge = merge_hooks(f"model {installed.get('agent', {}).get('model', 'none')}")
            return JsonMerge(path, merge, unmerge, owned=lambda _current, _merged: {"agent": {"model": "fast"}})

        path = self.base / "settings.json"
        merge, unmerge = merge_hooks("unbound")
        spec = InstallSpec("fake", json_merges=[JsonMerge(path, merge, unmerge, binder=bound)])
        self.install(spec)
        self.install(spec)
        self.assertEqual(seen, [{}, {"agent": {"model": "fast"}}])
        self.assertEqual(json.loads(path.read_text())["hooks"][HOOK_KEY], "model fast")


class GrantTests(EngineCase):
    """List elements are added when absent, removed only by the entry that added them, and passed on."""

    def grant_spec(self, value: str = "Edit(/handoffs/**)") -> InstallSpec:
        return InstallSpec("fake", grants=[Grant(self.base / "settings.json", ALLOW, value)])

    def allow(self) -> object:
        return json.loads((self.base / "settings.json").read_text()).get("permissions", {}).get("allow")

    def test_an_added_element_and_its_containers_are_removed_on_uninstall(self) -> None:
        settings = self.write("settings.json", '{"theme": "dark"}')
        self.install(self.grant_spec())
        self.assertEqual(self.allow(), ["Edit(/handoffs/**)"])
        self.uninstall(self.grant_spec())
        self.assertEqual(json.loads(settings.read_text()), {"theme": "dark"})

    def test_a_pre_existing_identical_element_survives_uninstall(self) -> None:
        self.write("settings.json", json.dumps({"permissions": {"allow": ["Bash(ls)", "Edit(/handoffs/**)"]}}))
        self.install(self.grant_spec())
        self.assertEqual(self.allow(), ["Bash(ls)", "Edit(/handoffs/**)"])
        self.uninstall(self.grant_spec())
        self.assertEqual(self.allow(), ["Bash(ls)", "Edit(/handoffs/**)"])

    def test_ownership_passes_to_another_entry_that_wants_the_element(self) -> None:
        self.write("settings.json", json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        helper = installation.entry_key(
            installation.HELPERS, {"name": "access", "runtime": "fake", "profile": str(self.base)}
        )
        self.install(self.grant_spec())
        self.install(self.grant_spec(), key=helper)
        self.uninstall(self.grant_spec())
        self.assertEqual(self.allow(), ["Bash(ls)", "Edit(/handoffs/**)"])
        self.assertTrue(self.entry(helper)["merges"][str(self.base / "settings.json")]["grants"][0]["added"])
        self.uninstall(self.grant_spec(), key=helper)
        self.assertEqual(self.allow(), ["Bash(ls)"])

    def test_a_changed_value_retires_the_recorded_element_not_the_configured_one(self) -> None:
        self.write("settings.json", json.dumps({"permissions": {"allow": ["Edit(/new/**)"]}}))
        self.install(self.grant_spec("Edit(/old/**)"))
        self.assertEqual(self.allow(), ["Edit(/new/**)", "Edit(/old/**)"])
        self.uninstall(self.grant_spec("Edit(/new/**)"))
        self.assertEqual(self.allow(), ["Edit(/new/**)"])

    def test_a_grant_no_longer_wanted_is_retired_on_reinstall(self) -> None:
        settings = self.write("settings.json", '{"theme": "dark"}')
        self.install(self.grant_spec())
        self.install(InstallSpec("fake"))
        self.assertEqual(json.loads(settings.read_text()), {"theme": "dark"})
        self.assertEqual(self.entry()["merges"], {})

    def test_a_malformed_list_is_a_conflict(self) -> None:
        settings = self.write("settings.json", json.dumps({"permissions": {"allow": "all"}}))
        plan = self.install(self.grant_spec())
        self.assertEqual([conflict.path for conflict in plan.conflicts], [settings])

    def helper_key(self) -> tuple:
        return installation.entry_key(
            installation.HELPERS, {"name": "access", "runtime": "fake", "profile": str(self.base)}
        )

    def test_ownership_passes_only_with_an_applied_change_of_a_present_element(self) -> None:
        settings = self.write("settings.json", json.dumps({"other": "not an object"}))
        self.install(self.grant_spec())
        self.install(self.grant_spec(), key=self.helper_key())
        conflicting = InstallSpec("fake", grants=[Grant(settings, ("other", "list"), "x")])
        plan = self.install(conflicting)
        self.assertEqual(([c.path for c in plan.conflicts], plan.transfers), ([settings], []))
        settings.unlink()
        self.assertEqual(self.uninstall(self.grant_spec()).transfers, [])
        self.assertFalse(self.entry(self.helper_key())["merges"][str(settings)]["grants"][0]["added"])

    def test_the_last_owner_of_a_shared_element_removes_the_file_context_guard_created(self) -> None:
        target = self.spec(grants=self.grant_spec().grants)
        entries = {self.key: target, self.helper_key(): self.grant_spec()}
        for installed in (list(entries), list(entries)[::-1]):
            for removed in (installed, installed[::-1]):
                with self.subTest(installed=installed, removed=removed):
                    for key in installed:
                        self.install(entries[key], key=key)
                    for key in removed:
                        self.uninstall(entries[key], key=key)
                    self.assertFalse((self.base / "settings.json").exists())

    def test_the_last_entry_changing_a_file_removes_what_context_guard_created_there(self) -> None:
        hooks_only, elements = self.spec(), self.grant_spec("Read(/foundations/**)")
        for first in (self.spec(grants=self.grant_spec().grants), hooks_only):
            entries = {self.key: first, self.helper_key(): elements}
            for installed in (list(entries), list(entries)[::-1]):
                for removed in (installed, installed[::-1]):
                    with self.subTest(grants=bool(first.grants), installed=installed, removed=removed):
                        for key in installed:
                            self.install(entries[key], key=key)
                        for key in removed:
                            self.uninstall(entries[key], key=key)
                        self.assertFalse((self.base / "settings.json").exists())


class InterruptedApplyTests(EngineCase):
    """Ownership is recorded before the change, so a rerun after an interrupted apply recovers."""

    def interrupted(self, plan: install.Plan) -> None:
        with (
            mock.patch.object(install, "record_entry", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.apply(plan, self.home)

    def interrupted_install(self, spec: InstallSpec | None = None) -> None:
        self.interrupted(install.plan(spec or self.spec(), installation.load(self.home), self.key))

    def test_interrupted_apply_records_new_merges_and_edits_with_their_true_origin(self) -> None:
        self.write("settings.json", '{"theme": "dark"}')
        self.write("config.toml", "model = 'x'\n")
        self.interrupted_install()
        entry = self.entry()
        self.assertEqual(entry["merges"][str(self.base / "settings.json")], {"created": False})
        self.assertEqual(entry["edits"][str(self.base / "config.toml")], {"created": False})

    def test_an_interrupted_install_is_recovered_by_a_rerun_of_install_or_uninstall(self) -> None:
        for rerun_install in (True, False):
            with self.subTest(rerun_install=rerun_install):
                settings = self.write("settings.json", '{"theme": "dark"}')
                config = self.write("config.toml", "model = 'x'\n")
                self.interrupted_install()
                if rerun_install:
                    self.install()
                self.uninstall()
                self.assertEqual(
                    (json.loads(settings.read_text()), config.read_text()), ({"theme": "dark"}, "model = 'x'\n")
                )
                self.assertFalse((self.base / "agents").exists())
                self.assertFalse(self.record_file.exists())

    def test_an_interrupted_grant_is_recorded_as_added(self) -> None:
        self.write("settings.json", '{"theme": "dark"}')
        grants = [Grant(self.base / "settings.json", ALLOW, "Edit(/handoffs/**)")]
        self.interrupted_install(InstallSpec("fake", grants=grants))
        self.uninstall(InstallSpec("fake", grants=grants))
        self.assertEqual(json.loads((self.base / "settings.json").read_text()), {"theme": "dark"})

    def test_interrupted_apply_of_created_targets_records_them_as_created(self) -> None:
        self.interrupted_install()
        entry = self.entry()
        self.assertTrue(entry["merges"][str(self.base / "settings.json")]["created"])
        self.assertTrue(entry["edits"][str(self.base / "config.toml")]["created"])
        self.assertIn(str(self.base), entry["dirs"])

    def test_an_entry_already_recorded_keeps_its_record_until_the_final_write(self) -> None:
        self.install()
        before = self.record_file.read_bytes()
        settings = self.base / "settings.json"
        settings.write_text("{}")
        plan = install.plan(self.spec(), installation.load(self.home), self.key)
        self.assertIn(settings, [change.path for change in plan.changes])
        self.interrupted(plan)
        self.assertEqual(self.record_file.read_bytes(), before)

    def test_a_created_merge_target_is_removed_after_a_reinstall_that_changed_it(self) -> None:
        self.install()
        other = self.home / "other-kit"
        merge, unmerge = merge_hooks(hook_command(other, self.python, "fake"))
        target = self.base / "settings.json"
        self.install(self.spec(json_merges=[JsonMerge(target, merge, unmerge)]))
        self.assertIn(str(other), target.read_text())
        self.uninstall()
        self.assertFalse(target.exists())

    def test_a_failed_record_write_leaves_the_previous_record_readable(self) -> None:
        self.install()
        before = self.record_file.read_bytes()

        def partial_dump(_data: object, handle: io.TextIOBase, **_options: object) -> None:
            handle.write('{"targets": [')
            raise OSError(errno.ENOSPC, "no space left on device")

        plan = install.plan(self.spec(files={}), installation.load(self.home), self.key)
        with mock.patch.object(json, "dump", side_effect=partial_dump), self.assertRaises(OSError):
            install.apply(plan, self.home)
        self.assertEqual(self.record_file.read_bytes(), before)
        self.assertEqual(installation.find(installation.load(self.home), self.key), json.loads(before)["targets"][0])
        self.assertEqual([path.name for path in self.record_file.parent.glob("*.tmp")], [])

    def test_uninstall_records_nothing_before_applying(self) -> None:
        self.install()
        before = self.record_file.read_bytes()
        self.interrupted(install.plan_uninstall(self.spec(), installation.load(self.home), self.key))
        self.assertEqual(self.record_file.read_bytes(), before)


class UninstallTests(EngineCase):
    """Uninstall restores the home and keeps user-edited files in a residual entry."""

    def test_uninstall_restores_home(self) -> None:
        self.write("settings.json", json.dumps({"theme": "dark"}, indent=2) + "\n")
        self.write("config.toml", "model = 'x'\n")
        before = snapshot(self.home)
        self.install()
        self.uninstall()
        self.assertEqual(snapshot(self.home, (".context-guard",)), before)
        self.assertFalse(self.record_file.exists())

    def test_edited_file_survives_uninstall_in_a_residual_entry(self) -> None:
        self.install()
        agent = self.write("agents/scout.md", "mine\n")
        plan = self.uninstall()
        self.assertEqual([c.path for c in plan.conflicts], [agent])
        self.assertEqual(agent.read_text(), "mine\n")
        self.assertEqual(list(self.entry()["files"]), [str(agent)])
        agent.unlink()
        self.uninstall()
        self.assertFalse(self.record_file.exists())


class DoctorTests(EngineCase):
    """Doctor reports file drift, missing merges and grants, and hooks outside the kit."""

    def problems(self, spec: InstallSpec | None = None) -> list[str]:
        return install.doctor(spec or self.spec(), installation.load(self.home), self.key, self.kit, self.python)

    def test_clean_install_has_no_problems(self) -> None:
        self.install()
        self.assertEqual(self.problems(), [])

    def test_detects_file_drift_and_missing_merge(self) -> None:
        self.install()
        self.write("rules/policy.md", "changed\n")
        self.write("settings.json", "{}\n")
        problems = "\n".join(self.problems())
        self.assertIn("policy.md differs", problems)
        self.assertIn("settings.json lacks", problems)

    def test_detects_a_missing_grant(self) -> None:
        spec = self.spec(grants=[Grant(self.base / "settings.json", ALLOW, "x")])
        self.install(spec)
        self.assertEqual(self.problems(spec), [])
        self.write("settings.json", "{}\n")
        self.assertIn("lacks x in permissions.allow", "\n".join(self.problems(spec)))

    def test_detects_hook_outside_kit(self) -> None:
        self.install()
        settings = self.base / "settings.json"
        data = json.loads(settings.read_text())
        data["hooks"]["stale"] = "python3 /elsewhere/adapters/fake/hooks.py session"
        settings.write_text(json.dumps(data))
        self.assertTrue(any("outside" in problem for problem in self.problems()))


class KitTests(unittest.TestCase):
    """The kit copy skips caches and tests, retires stale files and protects edits."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.source, self.home = root / "source", root / "home"
        self.kit = kit.kit_dir(self.home)
        for relative in (
            "core/a.py",
            "core/b.py",
            "content/x.md",
            "adapters/fake/hooks.py",
            "adapters/fake/tests/test_x.py",
            "core/__pycache__/a.cpython-314.pyc",
            "cli.py",
        ):
            (self.source / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.source / relative).write_text(relative)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def install(self) -> install.Plan:
        record = installation.load(self.home)
        plan = install.plan(kit.kit_spec(self.kit, self.source), record, installation.KIT_KEY)
        install.apply(plan, self.home)
        return plan

    def test_kit_copy_skips_caches_and_tests(self) -> None:
        self.install()
        self.assertEqual(
            sorted(p.relative_to(self.kit).as_posix() for p in self.kit.rglob("*") if p.is_file()),
            ["adapters/fake/hooks.py", "cli.py", "content/x.md", "core/a.py", "core/b.py"],
        )

    def test_kit_copy_removes_stale_files(self) -> None:
        self.install()
        (self.source / "core" / "b.py").unlink()
        plan = self.install()
        self.assertEqual([(c.kind, c.path) for c in plan.changes], [(install.REMOVE, self.kit / "core" / "b.py")])
        self.assertFalse((self.kit / "core" / "b.py").exists())

    def test_edited_kit_file_conflicts(self) -> None:
        self.install()
        (self.kit / "core" / "a.py").write_text("patched")
        (self.source / "core" / "a.py").write_text("new")
        plan = self.install()
        self.assertEqual([c.path for c in plan.conflicts], [self.kit / "core" / "a.py"])
        self.assertEqual((self.kit / "core" / "a.py").read_text(), "patched")


class InterpreterTests(unittest.TestCase):
    """Interpreter discovery reports broken, old and missing Pythons and reuses a usable venv."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_broken_interpreter_is_reported(self) -> None:
        broken = self.root / "python"
        broken.write_text("#!/bin/sh\nexit 1\n")
        broken.chmod(0o755)
        self.assertIn("does not run", kit.interpreter_problem(broken, kit.Toolchain()))

    def test_old_interpreter_is_reported(self) -> None:
        old = kit.Toolchain(version=lambda _python: (3, 9))
        self.assertIn("3.9", kit.interpreter_problem(Path("python"), old))

    def test_missing_python_gives_install_hint(self) -> None:
        with (
            mock.patch.dict(os.environ, {"PATH": str(self.root)}),
            self.assertRaisesRegex(kit.ToolchainError, "uv python install"),
        ):
            kit.find_python()

    def test_venv_is_created_only_when_unusable(self) -> None:
        created = []

        def create(base: Path, venv: Path) -> None:
            created.append(base)
            (venv / "bin").mkdir(parents=True, exist_ok=True)
            (venv / "bin" / "python").symlink_to(base)

        toolchain = kit.Toolchain(find_python=lambda: Path(sys.executable), create_venv=create)
        kit_root = self.root / "kit"
        base = kit.venv_base(kit_root, toolchain)
        self.assertEqual(kit.create_kit_venv(kit_root, base, toolchain), kit.venv_python(kit_root))
        self.assertIsNone(kit.venv_base(kit_root, toolchain))
        self.assertEqual(created, [Path(sys.executable)])


if __name__ == "__main__":
    unittest.main()
