#!/usr/bin/env python3
"""Check release assets and their draft release immediately before publication.

The assets directory must hold exactly the zips `build_release.py` writes (a plugin zip per packaged
runtime and the combined marketplace zip) plus `SHA256SUMS`, every checksum must match, and every
`build-info.json` inside every zip must name the release version, the authorized commit and
`dirty: false`. The release, described by
`gh release view <tag> --json tagName,isDraft,assets` and the commit its tag points at, must still
be a draft whose tag is `v<version>` on that commit and that holds no asset outside the expected set,
because publication uploads only the expected assets and leaves any other one in place.
Prints one line per problem and exits 1 when there is any.
"""

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
CHECKSUMS = "SHA256SUMS"
BUILD_INFO = "build-info.json"
PLUGIN = "context-guard"


def runtimes(root: Path) -> list[str]:
    """List the runtimes that ship a plugin package.

    Args:
        root: The source checkout.

    Returns:
        Adapter names with a `plugin.py`, sorted.
    """
    return sorted(path.parent.name for path in (root / "adapters").glob("*/plugin.py"))


def expected_assets(names: list[str], version: str) -> set[str]:
    """Name every release asset for a version.

    Args:
        names: The packaged runtimes.
        version: The release version.

    Returns:
        Per runtime the plugin zip, the one combined marketplace zip, and SHA256SUMS.
    """
    zips = {f"{PLUGIN}-{kind}-{version}.zip" for kind in (*names, "marketplace")}
    return {*zips, CHECKSUMS}


def checksum_problems(assets: Path) -> list[str]:
    """Compare SHA256SUMS with the zips beside it.

    Args:
        assets: The assets directory.

    Returns:
        A problem per unreadable list, unlisted or missing zip, and mismatched checksum.
    """
    try:
        lines = (assets / CHECKSUMS).read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return [f"cannot read {CHECKSUMS}: {exc}"]
    listed = {name: digest for digest, name in (line.split("  ", 1) for line in lines if "  " in line)}
    present = {path.name for path in assets.glob("*.zip")}
    found = [f"{name} is not in {CHECKSUMS}" for name in sorted(present - set(listed))]
    found += [f"{name} is in {CHECKSUMS} but missing" for name in sorted(set(listed) - present)]
    for name in sorted(present & set(listed)):
        if hashlib.sha256((assets / name).read_bytes()).hexdigest() != listed[name]:
            found.append(f"{name} does not match its {CHECKSUMS} entry")
    return found


def identity_problems(archive: Path, version: str, commit: str) -> list[str]:
    """Check every build identity inside one zip.

    Args:
        archive: A release zip.
        version: The release version.
        commit: The authorized commit.

    Returns:
        A problem per unreadable zip, zip without an identity, or identity naming another version,
        commit or a dirty flag other than false.
    """
    expected = {"version": version, "commit": commit, "dirty": False}
    try:
        with zipfile.ZipFile(archive) as opened:
            names = [name for name in opened.namelist() if PurePosixPath(name).name == BUILD_INFO]
            identities = {name: json.loads(opened.read(name)) for name in names}
    except (OSError, zipfile.BadZipFile, ValueError) as exc:
        return [f"{archive.name}: cannot read: {exc}"]
    if not identities:
        return [f"{archive.name}: holds no {BUILD_INFO}"]
    found = []
    for name, identity in sorted(identities.items()):
        fields = {key: identity.get(key) for key in expected} if isinstance(identity, dict) else identity
        if fields != expected:
            found.append(f"{archive.name}:{name}: {fields!r} is not {expected!r}")
    return found


def release_problems(release: dict, tag_commit: str, version: str, commit: str) -> list[str]:
    """Check that the release is an unpublished draft whose tag names the version on the commit.

    Args:
        release: `gh release view --json tagName,isDraft,assets` output.
        tag_commit: The commit the release tag points at.
        version: The release version.
        commit: The authorized commit.

    Returns:
        A problem per published release, other tag name or tag on another commit.
    """
    found = []
    if release.get("isDraft") is not True:
        found.append(f"release {release.get('tagName')!r} is already published; a version is published once")
    if release.get("tagName") != f"v{version}":
        found.append(f"release tag {release.get('tagName')!r} is not 'v{version}'")
    if tag_commit != commit:
        found.append(f"tag points at {tag_commit!r}, not the authorized commit {commit!r}")
    return found


def problems(assets: Path, release: dict, tag_commit: str, version: str, commit: str, names: list[str]) -> list[str]:
    """Run every check before publication.

    Args:
        assets: The assets directory.
        release: `gh release view --json tagName,isDraft,assets` output.
        tag_commit: The commit the release tag points at.
        version: The release version.
        commit: The authorized commit.
        names: The runtimes that must be released.

    Returns:
        Every problem found, including an unlisted draft asset list or a draft asset outside the
        expected set; empty when publication may proceed.
    """
    found = release_problems(release, tag_commit, version, commit)
    expected = expected_assets(names, version)
    attached = release.get("assets")
    if not isinstance(attached, list):
        found.append("release assets are not listed")
    else:
        stray = {asset.get("name") if isinstance(asset, dict) else asset for asset in attached} - expected
        found += [f"draft already holds unexpected asset {name!r}" for name in sorted(stray, key=str)]
    present = {path.name for path in assets.iterdir()} if assets.is_dir() else set()
    found += [f"missing asset {name}" for name in sorted(expected - present)]
    found += [f"unexpected asset {name}" for name in sorted(present - expected)]
    if CHECKSUMS in present:
        found += checksum_problems(assets)
    for name in sorted(present & expected - {CHECKSUMS}):
        found += identity_problems(assets / name, version, commit)
    return found


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Check the assets and the release and print each problem.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.
        root: The source checkout whose adapters name the packaged runtimes.

    Returns:
        0 when publication may proceed, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="directory holding the zips and SHA256SUMS")
    view = "gh release view --json tagName,isDraft,assets output"
    parser.add_argument("--release", type=Path, required=True, help=view)
    parser.add_argument("--tag-commit", required=True, help="commit the release tag points at")
    parser.add_argument("--version", required=True, help="release version")
    parser.add_argument("--commit", required=True, help="authorized source commit")
    args = parser.parse_args(argv)
    try:
        release = json.loads(args.release.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"cannot read {args.release}: {exc}")
        return 1
    if not isinstance(release, dict):
        release = {}
    found = problems(args.assets, release, args.tag_commit, args.version, args.commit, runtimes(root))
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
