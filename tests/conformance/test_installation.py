"""Shared installation contracts, composed only by the scenario suite."""

import json
from pathlib import Path

from tests import harness

ENGINEERING = "engineering"
ORCHESTRATION = "orchestration"


class InstallationContracts:
    """Runtime-neutral installation assertions using the isolated scenario driver."""

    def test_handoff_access(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        self.driver.configure_access()
        root = str(self.home / ".context-guard" / "handoffs")
        self.assertEqual(self.driver.access_grants(), {root})

    def test_guidance_installed(self) -> None:
        entry = (harness.ROOT / "content/policy/orchestration.md").read_text()
        self.driver.seed_user_files()
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(self.driver.persistent_guidance().count(entry), 1)

    def test_guidance_not_repeated(self) -> None:
        self.driver.handoff()
        self.assertEqual(self.driver.install().returncode, 0)
        text = self.driver.fire("start").text
        self.assertTrue(text)
        for line in self.driver.persistent_guidance().splitlines():
            if line and not line.startswith("---"):
                self.assertNotIn(line, text)

    def test_roles_installed(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        paths = self.driver.installed_roles()
        self.assertTrue(paths)
        for name in ("scout", "reviewer", "runner", "implementer", "investigator"):
            self.assertTrue(any(name in str(path) for path in paths), name)

    def test_roles_models(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        roles = json.loads((harness.ROOT / "content/roles/roles.json").read_text())["roles"]
        tiers = json.loads((harness.ROOT / "adapters" / self.adapter.name / "config.json").read_text())["tiers"]
        expected = {
            name: tiers[role["default_tier"]].get("model", tiers[role["default_tier"]].get("call"))
            for name, role in roles.items()
        }
        self.assertEqual(self.driver.role_models(), expected)

    def test_runner_pinned_classifier_calibration(self) -> None:
        evidence = self.driver.runner_contract()
        for key in ("model_pinned", "routed", "confirmed", "executed", "invalid_command_rejected"):
            self.assertIs(type(evidence[key]), bool)
            self.assertTrue(evidence[key], key)

    def test_install_uninstall_preservation(self) -> None:
        originals = self.driver.seed_user_files()
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(bool(self.driver.registered_commands()), self.adapter.hooks is not None)
        self.assertEqual(self.driver.uninstall().returncode, 0)
        for path, content in originals.items():
            if path.suffix == ".json":
                self.assertEqual(json.loads(path.read_bytes()), json.loads(content), path)
            else:
                self.assertEqual(path.read_bytes(), content, path)

    def test_install_dry_run(self) -> None:
        self.driver.seed_user_files()
        before = {path.relative_to(self.home): path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        self.assertEqual(self.driver.dry_run().returncode, 0)
        after = {path.relative_to(self.home): path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        self.assertEqual(before, after)

    def test_doctor_health_and_drift(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.driver.introduce_drift()
        self.assertNotEqual(self.driver.doctor().returncode, 0)

    def test_skills_installed(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        paths = self.driver.installed_skills()
        self.assertTrue(paths)
        self.assertTrue(any("handoff" in str(path) for path in paths))
        self.assertTrue(all(path.is_file() for path in paths))

    def engineering_files(self) -> set[Path]:
        """List the kit copies of every shipped engineering foundation.

        Returns:
            Absolute installed paths the native instructions must reference.
        """
        kit = self.home / ".context-guard/kit/content/engineering"
        return {kit / path.name for path in (harness.ROOT / "content/engineering").glob("*.md")}

    def shipped_skills(self, source: str) -> dict[str, bytes]:
        """Read the shipped skills of one source directory.

        Args:
            source: Directory under the repository root holding `<name>/SKILL.md` skills.

        Returns:
            Skill directory names mapped to the shipped bytes.
        """
        return {path.parent.name: path.read_bytes() for path in (harness.ROOT / source).glob("*/SKILL.md")}

    def installed_skill_bytes(self) -> dict[str, bytes]:
        """Read the skills the runtime discovers natively.

        Returns:
            Skill directory names mapped to the installed bytes.
        """
        return {path.parent.name: path.read_bytes() for path in self.driver.installed_skills()}

    def test_engineering_installed(self) -> None:
        originals = self.driver.seed_user_files()
        self.assertEqual(self.driver.install(ENGINEERING).returncode, 0)
        expected = self.engineering_files()
        self.assertTrue(expected)
        self.assertEqual(self.driver.instruction_references(), expected)
        self.assertTrue(all(path.is_file() for path in expected))
        self.assertEqual(self.driver.registered_commands(), {})
        self.assertEqual(self.driver.installed_roles(), [])
        self.assertEqual(self.installed_skill_bytes(), self.shipped_skills("content/engineering/skills"))
        self.assertEqual(self.driver.uninstall(ENGINEERING).returncode, 0)
        self.assertEqual(self.driver.instruction_references(), set())
        self.assertEqual(self.driver.installed_skills(), [])
        for path, content in originals.items():
            if path.suffix == ".json":
                self.assertEqual(json.loads(path.read_bytes()), json.loads(content), path)
            else:
                self.assertEqual(path.read_bytes(), content, path)

    def test_engineering_independent(self) -> None:
        engineering = self.shipped_skills("content/engineering/skills")
        orchestration = set(self.shipped_skills("content/skills"))
        self.assertEqual(self.driver.install().returncode, 0)
        installed = self.installed_skill_bytes()
        self.assertEqual(set(installed), orchestration | set(engineering))
        self.assertEqual({name: installed[name] for name in engineering}, engineering)
        self.assertEqual(self.driver.instruction_references(), self.engineering_files())
        self.assertEqual(self.driver.uninstall(ENGINEERING).returncode, 0)
        self.assertEqual(bool(self.driver.registered_commands()), self.adapter.hooks is not None)
        self.assertEqual(self.driver.instruction_references(), set())
        self.assertEqual(set(self.installed_skill_bytes()), orchestration)
        self.assertEqual(self.driver.install(ENGINEERING).returncode, 0)
        self.assertEqual(self.driver.uninstall(ORCHESTRATION).returncode, 0)
        self.assertEqual(self.driver.registered_commands(), {})
        self.assertEqual(self.driver.installed_roles(), [])
        self.assertEqual(self.installed_skill_bytes(), engineering)
        self.assertEqual(self.driver.instruction_references(), self.engineering_files())
        self.assertTrue(all(path.is_file() for path in self.engineering_files()))
        self.assertEqual(self.driver.uninstall(ENGINEERING).returncode, 0)
        self.assertEqual(self.driver.instruction_references(), set())
        self.assertFalse((self.home / ".context-guard/kit").exists())
