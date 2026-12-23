#!/usr/bin/env python3
"""Check release assets and, optionally, their GitHub release before and after publication.

The assets directory must hold exactly the zips `build_release.py` writes (a plugin zip per packaged
runtime and the combined marketplace zip) plus `SHA256SUMS`, every checksum must match, and every
`build-info.json` inside every zip must name the release version, the authorized commit and
`dirty: false`. Without `--release` and `--tag-commit` only the assets are checked. With them, the
release, described by `gh release view <tag> --json tagName,isDraft,isImmutable,assets` and the
commit its tag points at, must have the tag `v<version>` on that commit and hold no asset outside the
expected set, because publication uploads only the expected assets and leaves any other one in
place. By default it must still be a draft. With `--uploaded` it must also hold exactly the expected
assets, each with a `digest` equal to `sha256:` and the SHA-256 of the local file, so publication
releases the bytes that were checked. `--published` implies `--uploaded` and instead requires the
release to be published and immutable, so its tag and assets can no longer change. Prints one line
per problem and exits 1 when there is any.
"""

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.registry import discover  # noqa: E402
from core.features import package_name  # noqa: E402

CHECKSUMS = "SHA256SUMS"
BUILD_INFO = "build-info.json"
PLUGIN = "context-guard"


def runtimes(root: Path) -> list[str]:
    """List the runtimes that ship a plugin package.

    Args:
        root: The source checkout.

    Returns:
        Registered runtime ids whose adapter package has a `plugin.py`, sorted.
    """
    return sorted(
        runtime for runtime in discover() if (root / "adapters" / package_name(runtime) / "plugin.py").is_file()
    )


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


def sha256(path: Path) -> str:
    """Hash one file.

    Args:
        path: The file.

    Returns:
        Its SHA-256 as lowercase hex.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        if sha256(assets / name) != listed[name]:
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


def release_problems(release: dict, tag_commit: str, version: str, commit: str, *, published: bool) -> list[str]:
    """Check the release state and that its tag names the version on the commit.

    Args:
        release: `gh release view --json tagName,isDraft,isImmutable,assets` output.
        tag_commit: The commit the release tag points at.
        version: The release version.
        commit: The authorized commit.
        published: Whether the release must be published and immutable instead of a draft.

    Returns:
        A problem per release in the wrong state, other tag name or tag on another commit.
    """
    found = []
    name = release.get("tagName")
    if published:
        if release.get("isDraft") is not False:
            found.append(f"release {name!r} is not published")
        if release.get("isImmutable") is not True:
            found.append(f"release {name!r} is not immutable")
    elif release.get("isDraft") is not True:
        found.append(f"release {name!r} is already published; a version is published once")
    if release.get("tagName") != f"v{version}":
        found.append(f"release tag {release.get('tagName')!r} is not 'v{version}'")
    if tag_commit != commit:
        found.append(f"tag points at {tag_commit!r}, not the authorized commit {commit!r}")
    return found


def attached_problems(release: dict, expected: set[str], assets: Path, *, uploaded: bool) -> list[str]:
    """Check the assets attached to the release against the expected set.

    Args:
        release: `gh release view --json tagName,isDraft,isImmutable,assets` output.
        expected: Every release asset name.
        assets: The assets directory holding the checked local files.
        uploaded: Whether the expected assets must already be attached with matching digests.

    Returns:
        A problem per unlisted asset list or attached asset outside the expected set and, when
        uploaded, per expected asset not attached or attached without the local file's digest.
    """
    attached = release.get("assets")
    if not isinstance(attached, list):
        return ["release assets are not listed"]
    by_name = {asset.get("name") if isinstance(asset, dict) else asset: asset for asset in attached}
    found = [f"release holds unexpected asset {name!r}" for name in sorted(set(by_name) - expected, key=str)]
    if not uploaded:
        return found
    found += [f"release lacks uploaded asset {name}" for name in sorted(expected - set(by_name))]
    for name in sorted(expected & set(by_name)):
        local = assets / name
        if not local.is_file():
            continue
        digest = by_name[name].get("digest") if isinstance(by_name[name], dict) else None
        if digest is None:
            found.append(f"uploaded {name} has no digest")
        elif digest != f"sha256:{sha256(local)}":
            found.append(f"uploaded {name} has digest {digest!r}, not the checked file's sha256:{sha256(local)}")
    return found


def asset_problems(assets: Path, version: str, commit: str, names: list[str]) -> list[str]:
    """Check that the assets are complete, match their checksums and name the version and commit.

    Args:
        assets: The assets directory.
        version: The release version.
        commit: The authorized commit.
        names: The runtimes that must be released.

    Returns:
        A problem per missing or unexpected asset, checksum mismatch and foreign build identity.
    """
    expected = expected_assets(names, version)
    present = {path.name for path in assets.iterdir()} if assets.is_dir() else set()
    found = [f"missing asset {name}" for name in sorted(expected - present)]
    found += [f"unexpected asset {name}" for name in sorted(present - expected)]
    if CHECKSUMS in present:
        found += checksum_problems(assets)
    for name in sorted(present & expected - {CHECKSUMS}):
        found += identity_problems(assets / name, version, commit)
    return found


def problems(
    assets: Path,
    release: dict | None,
    tag_commit: str | None,
    version: str,
    commit: str,
    names: list[str],
    *,
    uploaded: bool = False,
    published: bool = False,
) -> list[str]:
    """Run every check that applies.

    Args:
        assets: The assets directory.
        release: `gh release view --json tagName,isDraft,isImmutable,assets` output, or None to check only
            the assets.
        tag_commit: The commit the release tag points at; ignored without a release.
        version: The release version.
        commit: The authorized commit.
        names: The runtimes that must be released.
        uploaded: Whether the release must already hold the assets with matching digests.
        published: Whether the release must be published and immutable; implies uploaded.

    Returns:
        Every problem found; empty when the next release step may proceed.
    """
    found = []
    if release is not None:
        found += release_problems(release, str(tag_commit), version, commit, published=published)
        expected = expected_assets(names, version)
        found += attached_problems(release, expected, assets, uploaded=uploaded or published)
    return found + asset_problems(assets, version, commit, names)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Check the assets and, when given, the release, and print each problem.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.
        root: The source checkout whose adapters name the packaged runtimes.

    Returns:
        0 when every check passes, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="directory holding the zips and SHA256SUMS")
    view = "gh release view --json tagName,isDraft,isImmutable,assets output; with --tag-commit"
    parser.add_argument("--release", type=Path, help=view)
    parser.add_argument("--tag-commit", help="commit the release tag points at; with --release")
    parser.add_argument("--uploaded", action="store_true", help="the release must hold the assets with their digests")
    parser.add_argument("--published", action="store_true", help="as --uploaded, on a published immutable release")
    parser.add_argument("--version", required=True, help="release version")
    parser.add_argument("--commit", required=True, help="authorized source commit")
    args = parser.parse_args(argv)
    if (args.release is None) != (args.tag_commit is None):
        parser.error("give --release and --tag-commit together, or neither for an assets-only check")
    if (args.uploaded or args.published) and args.release is None:
        parser.error("--uploaded and --published need --release")
    release = None
    if args.release is not None:
        try:
            release = json.loads(args.release.read_text())
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            print(f"cannot read {args.release}: {exc}")
            return 1
        if not isinstance(release, dict):
            release = {}
    found = problems(
        args.assets,
        release,
        args.tag_commit,
        args.version,
        args.commit,
        runtimes(root),
        uploaded=args.uploaded,
        published=args.published,
    )
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
