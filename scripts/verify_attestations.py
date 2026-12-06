#!/usr/bin/env python3
"""Verify that every release asset carries a build provenance attestation from the release workflow.

Every file in the assets directory, which must hold `SHA256SUMS` and every zip it lists, is
checked with `gh attestation verify` under a pinned policy: the repository, the signer workflow at
exactly one ref, the source ref and commit, GitHub-hosted runners and the SLSA provenance predicate.
The JSON gh prints is then checked again: some verified attestation must name the file's SHA-256 as
a subject and carry a certificate whose source commit, source ref, signer workflow and runner match,
and, with `--run-id`, that was issued to that workflow run. A gh failure, such as no attestation,
or unreadable output is a problem. Prints one line per problem and exits 1 when there is any.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CHECKSUMS = "SHA256SUMS"
PREDICATE = "https://slsa.dev/provenance/v1"
HOSTED = "github-hosted"
GH_TIMEOUT = 120


@dataclass(frozen=True)
class Policy:
    """The identity every asset's attestation must carry.

    Args:
        repo: `owner/repo` that built and attested the assets.
        commit: The source commit the assets were built from.
        workflow: The signer workflow path inside the repository, such as `.github/workflows/release.yml`.
        ref: The ref the workflow ran on, such as `refs/heads/main`.
        run_id: The workflow run that must have issued the attestation, or None for any run.
    """

    repo: str
    commit: str
    workflow: str
    ref: str
    run_id: str | None = None

    @property
    def signer(self) -> str:
        """The signer workflow pinned to its ref, as `gh --signer-workflow` takes it."""
        return f"{self.repo}/{self.workflow}@{self.ref}"


def required_assets(assets: Path) -> tuple[list[Path], list[str]]:
    """List the files to verify and the required ones that are missing.

    Args:
        assets: The assets directory.

    Returns:
        Every file in the directory, sorted, and a problem per missing `SHA256SUMS` or listed zip.
    """
    present = sorted(path for path in assets.iterdir() if path.is_file()) if assets.is_dir() else []
    try:
        lines = (assets / CHECKSUMS).read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return present, [f"cannot read {CHECKSUMS}: {exc}"]
    listed = {line.split("  ", 1)[1] for line in lines if "  " in line}
    names = {path.name for path in present}
    return present, [f"missing asset {name}" for name in sorted(listed - names)]


def gh_verify(gh: str, path: Path, policy: Policy) -> tuple[object, str | None]:
    """Run `gh attestation verify` on one file under the pinned policy.

    Args:
        gh: The gh executable.
        path: The file to verify.
        policy: The required identity.

    Returns:
        The parsed JSON output and None, or None and the reason gh failed or its output is unreadable.
    """
    command = [
        *(gh, "attestation", "verify", str(path), "--repo", policy.repo),
        *("--signer-workflow", policy.signer, "--source-ref", policy.ref, "--source-digest", policy.commit),
        *("--deny-self-hosted-runners", "--predicate-type", PREDICATE, "--format", "json"),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=GH_TIMEOUT, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"cannot run gh: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return None, f"gh attestation verify failed ({result.returncode}): {detail[-1] if detail else 'no output'}"
    try:
        return json.loads(result.stdout), None
    except ValueError as exc:
        return None, f"gh output is not JSON: {exc}"


def mapping(value: object) -> dict:
    """Treat a JSON value as an object, so a malformed field reads as absent.

    Args:
        value: A parsed JSON value.

    Returns:
        The value when it is an object, otherwise an empty one.
    """
    return value if isinstance(value, dict) else {}


def result_mismatches(result: object, digest: str, policy: Policy) -> list[str]:
    """Compare one verification result with the file digest and the policy.

    Args:
        result: One entry of the `gh attestation verify --format json` list.
        digest: The file's SHA-256 as lowercase hex.
        policy: The required identity.

    Returns:
        A description per field that differs; empty when the result attests the file under the policy.
    """
    verified = mapping(result).get("verificationResult")
    if not isinstance(verified, dict):
        return ["no verificationResult"]
    statement = mapping(verified.get("statement"))
    certificate = mapping(mapping(verified.get("signature")).get("certificate"))
    subjects = statement.get("subject")
    subjects = subjects if isinstance(subjects, list) else []
    found = []
    if not any(mapping(mapping(item).get("digest")).get("sha256") == digest for item in subjects):
        found.append(f"no subject has sha256 {digest}")
    expected = {
        "sourceRepositoryDigest": policy.commit,
        "sourceRepositoryRef": policy.ref,
        "buildSignerURI": f"https://github.com/{policy.signer}",
        "runnerEnvironment": HOSTED,
    }
    found += [
        f"{key} {certificate.get(key)!r} is not {value!r}"
        for key, value in expected.items()
        if certificate.get(key) != value
    ]
    if statement.get("predicateType") != PREDICATE:
        found.append(f"predicateType {statement.get('predicateType')!r} is not {PREDICATE!r}")
    if policy.run_id is not None:
        run = f"https://github.com/{policy.repo}/actions/runs/{policy.run_id}/"
        if not str(certificate.get("runInvocationURI", "")).startswith(run):
            found.append(f"runInvocationURI {certificate.get('runInvocationURI')!r} is not under {run!r}")
    return found


def file_problems(gh: str, path: Path, policy: Policy) -> list[str]:
    """Verify one file and check that some attestation matches it and the policy.

    Args:
        gh: The gh executable.
        path: The file to verify.
        policy: The required identity.

    Returns:
        A problem per gh failure, or the mismatches of every attestation when none matches.
    """
    output, failure = gh_verify(gh, path, policy)
    if failure is not None:
        return [f"{path.name}: {failure}"]
    if not isinstance(output, list) or not output:
        return [f"{path.name}: gh reported no verification results"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    mismatches = [result_mismatches(result, digest, policy) for result in output]
    if any(not found for found in mismatches):
        return []
    return [f"{path.name}: attestation {index}: {line}" for index, found in enumerate(mismatches) for line in found]


def main(argv: list[str] | None = None) -> int:
    """Verify every asset and print each problem.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.

    Returns:
        0 when every asset is attested under the policy, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="directory holding the zips and SHA256SUMS")
    parser.add_argument("--repo", required=True, help="OWNER/REPO that built and attested the assets")
    parser.add_argument("--commit", required=True, help="source commit the assets were built from")
    parser.add_argument("--workflow", required=True, help="signer workflow path, e.g. .github/workflows/release.yml")
    parser.add_argument("--ref", required=True, help="ref the signer workflow ran on, e.g. refs/heads/main")
    parser.add_argument("--run-id", help="workflow run that must have issued every attestation")
    parser.add_argument("--gh", default="gh", help="gh executable")
    args = parser.parse_args(argv)
    policy = Policy(args.repo, args.commit, args.workflow, args.ref, args.run_id)
    files, found = required_assets(args.assets)
    if not files:
        found.append(f"no assets in {args.assets}")
    for path in files:
        found += file_problems(args.gh, path, policy)
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
