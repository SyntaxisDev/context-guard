"""scripts/verify_attestations.py: every release asset is attested by the release workflow on the release commit."""

import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import verify_attestations

REPO = "syntaxisdev/context-guard"
COMMIT = "c" * 40
WORKFLOW = ".github/workflows/release.yml"
REF = "refs/heads/main"
RUN = "4242"
SIGNER = f"https://github.com/{REPO}/{WORKFLOW}@{REF}"

FAKE_GH = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with (here / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
response = here / "responses" / (Path(sys.argv[3]).name + ".json")
if not response.exists():
    print("Error: no attestations found for subject", file=sys.stderr)
    sys.exit(1)
print(response.read_text())
"""


def attestation(subjects: dict[str, str]) -> dict:
    """Build one `gh attestation verify --format json` result in the shape gh 2.106 prints.

    Args:
        subjects: Subject name to SHA-256 hex.

    Returns:
        A verification result issued to the release workflow on main for this repository.
    """
    certificate = {
        "certificateIssuer": "CN=sigstore-intermediate,O=sigstore.dev",
        "subjectAlternativeName": SIGNER,
        "issuer": "https://token.actions.githubusercontent.com",
        "githubWorkflowTrigger": "push",
        "githubWorkflowSHA": COMMIT,
        "githubWorkflowName": "release",
        "githubWorkflowRepository": REPO,
        "githubWorkflowRef": REF,
        "buildSignerURI": SIGNER,
        "buildSignerDigest": COMMIT,
        "runnerEnvironment": "github-hosted",
        "sourceRepositoryURI": f"https://github.com/{REPO}",
        "sourceRepositoryDigest": COMMIT,
        "sourceRepositoryRef": REF,
        "buildConfigURI": SIGNER,
        "buildConfigDigest": COMMIT,
        "buildTrigger": "push",
        "runInvocationURI": f"https://github.com/{REPO}/actions/runs/{RUN}/attempts/1",
        "sourceRepositoryVisibilityAtSigning": "public",
    }
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": name, "digest": {"sha256": digest}} for name, digest in subjects.items()],
        "predicateType": verify_attestations.PREDICATE,
    }
    return {
        "verificationResult": {
            "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
            "signature": {"certificate": certificate},
            "statement": statement,
        }
    }


class VerifyAttestationsTests(unittest.TestCase):
    """Two zips and SHA256SUMS, one attestation covering all three, served by a fake gh that records its calls."""

    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.assets = root / "assets"
        self.assets.mkdir()
        sums = []
        for name in ("context-guard-claude-0.2.0.zip", "context-guard-claude-marketplace-0.2.0.zip"):
            (self.assets / name).write_bytes(name.encode())
            sums.append(f"{hashlib.sha256(name.encode()).hexdigest()}  {name}\n")
        (self.assets / verify_attestations.CHECKSUMS).write_text("".join(sums))
        self.gh = root / "bin" / "gh"
        self.gh.parent.mkdir()
        self.gh.write_text(FAKE_GH.format(python=sys.executable))
        self.gh.chmod(0o755)
        (self.gh.parent / "responses").mkdir()
        digests = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in self.assets.iterdir()}
        self.result = attestation(digests)
        self.serve()

    def serve(self, *results: dict, only: str | None = None) -> None:
        """Have the fake gh answer for every asset, or one, with the given results (default: the valid one).

        Args:
            *results: Verification results to print.
            only: The asset name to answer for, or None for all.
        """
        for path in self.assets.iterdir():
            if only in {None, path.name}:
                body = json.dumps(list(results) or [self.result])
                (self.gh.parent / "responses" / f"{path.name}.json").write_text(body)

    def certificate_with(self, **fields: str) -> dict:
        """Copy the valid result with certificate fields replaced.

        Args:
            **fields: Certificate fields and their new values.

        Returns:
            The altered verification result.
        """
        result = copy.deepcopy(self.result)
        result["verificationResult"]["signature"]["certificate"].update(fields)
        return result

    def run_verify(self, *extra: str) -> tuple[int, list[str]]:
        argv = ["--assets", str(self.assets), "--repo", REPO, "--commit", COMMIT, "--workflow", WORKFLOW]
        out = io.StringIO()
        with redirect_stdout(out):
            code = verify_attestations.main([*argv, "--ref", REF, "--run-id", RUN, "--gh", str(self.gh), *extra])
        return code, out.getvalue().splitlines()

    def test_assets_attested_by_the_release_run_are_accepted_with_the_pinned_policy_passed_to_gh(self) -> None:
        self.assertEqual(self.run_verify(), (0, []))
        calls = [json.loads(line) for line in (self.gh.parent / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(Path(call[2]).name for call in calls), sorted(p.name for p in self.assets.iterdir()))
        flags = calls[0][3:]
        pairs = dict(zip(flags[::2], flags[1::2], strict=False))
        self.assertEqual(calls[0][:2], ["attestation", "verify"])
        self.assertEqual(pairs["--repo"], REPO)
        self.assertEqual(pairs["--signer-workflow"], f"{REPO}/{WORKFLOW}@{REF}")
        self.assertEqual(pairs["--source-ref"], REF)
        self.assertEqual(pairs["--source-digest"], COMMIT)
        self.assertIn("--deny-self-hosted-runners", flags)
        self.assertEqual(flags[flags.index("--predicate-type") + 1], "https://slsa.dev/provenance/v1")
        self.assertEqual(flags[flags.index("--format") + 1], "json")

    def test_an_asset_without_an_attestation_is_refused(self) -> None:
        (self.gh.parent / "responses" / "SHA256SUMS.json").unlink()
        code, lines = self.run_verify()
        self.assertEqual(code, 1)
        self.assertEqual(
            lines, ["SHA256SUMS: gh attestation verify failed (1): Error: no attestations found for subject"]
        )

    def test_unreadable_gh_output_is_refused(self) -> None:
        (self.gh.parent / "responses" / "SHA256SUMS.json").write_text("not json")
        code, lines = self.run_verify()
        self.assertEqual(code, 1)
        self.assertTrue(lines[0].startswith("SHA256SUMS: gh output is not JSON"), lines)

    def test_an_asset_whose_bytes_are_not_an_attested_subject_is_refused(self) -> None:
        altered = self.assets / "context-guard-claude-0.2.0.zip"
        altered.write_bytes(b"replaced")
        code, lines = self.run_verify()
        self.assertEqual(code, 1)
        digest = hashlib.sha256(b"replaced").hexdigest()
        self.assertEqual(lines, [f"{altered.name}: attestation 0: no subject has sha256 {digest}"])

    def test_another_commit_ref_signer_or_runner_is_refused(self) -> None:
        for field, value in (
            ("sourceRepositoryDigest", "d" * 40),
            ("sourceRepositoryRef", "refs/pull/1/merge"),
            ("buildSignerURI", f"https://github.com/{REPO}/.github/workflows/ci.yml@refs/pull/1/merge"),
            ("buildSignerURI", f"https://github.com/{REPO}/{WORKFLOW}@refs/heads/feature"),
            ("runnerEnvironment", "self-hosted"),
        ):
            with self.subTest(field=field, value=value):
                self.serve(self.certificate_with(**{field: value}), only=verify_attestations.CHECKSUMS)
                code, lines = self.run_verify()
                self.assertEqual(code, 1)
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(lines[0].startswith(f"SHA256SUMS: attestation 0: {field} {value!r} is not"), lines)

    def test_an_attestation_from_another_run_is_refused_only_when_a_run_is_required(self) -> None:
        other = f"https://github.com/{REPO}/actions/runs/{RUN}0/attempts/1"
        self.serve(self.certificate_with(runInvocationURI=other))
        code, lines = self.run_verify()
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 3)
        self.assertIn(f"runInvocationURI {other!r} is not under", lines[0])
        argv = ["--assets", str(self.assets), "--repo", REPO, "--commit", COMMIT, "--workflow", WORKFLOW]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(verify_attestations.main([*argv, "--ref", REF, "--gh", str(self.gh)]), 0)

    def test_one_matching_attestation_among_several_is_enough(self) -> None:
        self.serve(self.certificate_with(sourceRepositoryRef="refs/pull/1/merge"), self.result)
        self.assertEqual(self.run_verify(), (0, []))

    def test_a_listed_asset_missing_from_the_directory_is_refused(self) -> None:
        missing = self.assets / "context-guard-claude-marketplace-0.2.0.zip"
        missing.unlink()
        self.assertEqual(self.run_verify(), (1, [f"missing asset {missing.name}"]))


if __name__ == "__main__":
    unittest.main()
