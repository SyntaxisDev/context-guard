#!/usr/bin/env python3
"""Extract a release's combined marketplace zip into the tree the `marketplace` branch holds.

`--assets DIR` holds the assets `build_release.py` wrote: `context-guard-marketplace-<version>.zip`,
one `context-guard-<runtime>-<version>.zip` per runtime and `SHA256SUMS`. Every zip must have the
digest `SHA256SUMS` lists. The combined zip is extracted into `--out`, which must not exist yet.
Nothing is rebuilt: zipping the tree again with `build_release.write_zip` must reproduce the combined
zip's digest, so a tree that differs from its release asset in any byte, path or mode, or holds a
file the zip writer skips, is refused. The tree must pass `marketplace_layout.check_tree`, and each
`plugins/<runtime>/<plugin>` must zip to the digest of that runtime's plugin zip, which proves the
tree holds the very packages that were released. Run it from a checkout of the release commit, so
the zip writer is the one that built the assets. Prints the tree path.
"""

import argparse
import hashlib
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_release, marketplace_layout  # noqa: E402

ASSET_ZIP = re.compile(r"context-guard-(?P<kind>[a-z0-9_]+)-(?P<version>[^/]+)\.zip")
REGULAR_FILE = 0o100000
FILE_TYPE = 0o170000
EXECUTABLE = 0o111


class MarketplaceError(Exception):
    """Release assets that cannot become the marketplace tree; main prints it and exits 1."""


def read_checksums(assets: Path) -> dict[str, str]:
    """Read the release checksum list.

    Args:
        assets: The release assets directory.

    Returns:
        SHA-256 hex digest by asset name.

    Raises:
        MarketplaceError: SHA256SUMS is missing, unreadable or has a malformed or repeated line.
    """
    path = assets / build_release.CHECKSUMS
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {path}: {exc}"
        raise MarketplaceError(msg) from exc
    sums = {}
    for line in lines:
        digest, sep, name = line.partition("  ")
        if not sep or not re.fullmatch(r"[0-9a-f]{64}", digest) or not name or name in sums:
            msg = f"{path}: malformed or repeated line {line!r}"
            raise MarketplaceError(msg)
        sums[name] = digest
    return sums


def release_zips(sums: dict[str, str]) -> str:
    """Check that a checksum list names the combined zip and every runtime's plugin zip of one version.

    Args:
        sums: Digest by asset name.

    Returns:
        The release version.

    Raises:
        MarketplaceError: The list names no combined zip, zips of different versions, or lacks a runtime's
            plugin zip.
    """
    found = {match["kind"]: match["version"] for name in sums if (match := ASSET_ZIP.fullmatch(name))}
    version = found.get(build_release.MARKETPLACE_ASSET)
    if version is None:
        msg = f"{build_release.CHECKSUMS} lists no context-guard-marketplace-<version>.zip"
        raise MarketplaceError(msg)
    wanted = {
        build_release.asset_name(kind, version)
        for kind in (*marketplace_layout.MANIFESTS, build_release.MARKETPLACE_ASSET)
    }
    stray = sorted(name for name in sums if ASSET_ZIP.fullmatch(name) and name not in wanted)
    if stray or not wanted <= set(sums):
        msg = f"zips must be exactly {sorted(wanted)} of one version; {build_release.CHECKSUMS} lists {sorted(sums)}"
        raise MarketplaceError(msg)
    return version


def member_mode(info: zipfile.ZipInfo) -> int:
    """Check that a zip member is a plain file with a safe relative path and return its mode.

    Args:
        info: The zip member.

    Returns:
        0o755 for an executable member, 0o644 otherwise.

    Raises:
        MarketplaceError: The member is a directory, link or other special file, or its path is
            absolute, uses backslashes or leaves the tree.
    """
    path = PurePosixPath(info.filename)
    if info.is_dir() or "\\" in info.filename or path.is_absolute() or ".." in path.parts or not path.parts:
        msg = f"unsafe or unexpected zip member {info.filename!r}"
        raise MarketplaceError(msg)
    mode = info.external_attr >> 16
    if mode & FILE_TYPE not in {0, REGULAR_FILE}:
        msg = f"zip member {info.filename!r} is not a regular file"
        raise MarketplaceError(msg)
    return 0o755 if mode & EXECUTABLE else 0o644


def extract(archive: Path, tree: Path) -> None:
    """Extract the combined marketplace zip into a new directory, keeping each file's executable bit.

    Args:
        archive: The combined marketplace zip.
        tree: The directory to extract into.

    Raises:
        MarketplaceError: The zip is unreadable or holds an unsafe or repeated member.
    """
    try:
        with zipfile.ZipFile(archive) as opened:
            members = opened.infolist()
            if len({info.filename for info in members}) != len(members):
                msg = f"{archive.name} repeats a member"
                raise MarketplaceError(msg)
            for info in members:
                mode = member_mode(info)
                target = tree / info.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(opened.read(info))
                target.chmod(mode)
    except (OSError, zipfile.BadZipFile) as exc:
        msg = f"cannot extract {archive}: {exc}"
        raise MarketplaceError(msg) from exc


def check_digest(archive: Path, digest: str) -> None:
    """Check that a release asset has the digest SHA256SUMS lists.

    Args:
        archive: The asset.
        digest: The listed SHA-256 digest.

    Raises:
        MarketplaceError: The asset is unreadable or has another digest.
    """
    try:
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    except OSError as exc:
        msg = f"cannot read {archive}: {exc}"
        raise MarketplaceError(msg) from exc
    if actual != digest:
        msg = f"{archive.name}: SHA256SUMS lists {digest}, the file has {actual}"
        raise MarketplaceError(msg)


def check_round_trip(tree: Path, digest: str, name: str) -> None:
    """Check that a tree zips back to the release asset it came from.

    Args:
        tree: The extracted marketplace tree.
        digest: The asset's SHA-256 digest from SHA256SUMS.
        name: The asset name, for the message.

    Raises:
        MarketplaceError: The re-zipped tree has another digest.
    """
    with tempfile.TemporaryDirectory() as scratch:
        rebuilt = Path(scratch) / name
        build_release.write_zip(tree, rebuilt)
        actual = hashlib.sha256(rebuilt.read_bytes()).hexdigest()
    if actual != digest:
        msg = f"{tree} does not reproduce {name}: SHA256SUMS lists {digest}, the tree zips to {actual}"
        raise MarketplaceError(msg)


def verify_plugin_zips(assets: Path, tree: Path, sums: dict[str, str], version: str) -> None:
    """Check that every runtime's package in the tree zips to that runtime's released plugin zip.

    Args:
        assets: The release assets directory.
        tree: The extracted combined tree.
        sums: Digest by asset name.
        version: The release version.

    A plugin zip with another digest than listed, or a package that does not reproduce its zip, raises
    MarketplaceError through `check_digest` and `check_round_trip`.
    """
    for runtime, root in marketplace_layout.packages(tree).items():
        name = build_release.asset_name(runtime, version)
        check_digest(assets / name, sums[name])
        check_round_trip(root, sums[name], name)


def build(assets: Path, out: Path) -> Path:
    """Turn verified release assets into the combined marketplace tree.

    Args:
        assets: The release assets directory.
        out: The directory to create.

    Returns:
        `out`. Identity and layout failures raise `build_release.ReleaseError` through
        `marketplace_layout.check_tree`; the partial `out` is removed.

    Raises:
        MarketplaceError: `out` exists, or the assets cannot be read, extracted or reproduced.
    """
    if out.exists():
        msg = f"{out} already exists; the marketplace tree is written to a new directory"
        raise MarketplaceError(msg)
    sums = read_checksums(assets)
    version = release_zips(sums)
    name = build_release.asset_name(build_release.MARKETPLACE_ASSET, version)
    out.mkdir(parents=True)
    try:
        check_digest(assets / name, sums[name])
        extract(assets / name, out)
        check_round_trip(out, sums[name], name)
        marketplace_layout.check_tree(out, version)
        verify_plugin_zips(assets, out, sums, version)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return out


def main(argv: list[str] | None = None) -> int:
    """Build the combined marketplace tree and print its path.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.

    Returns:
        0 on success, 1 when the assets cannot become the marketplace tree.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="release assets directory with SHA256SUMS")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the combined marketplace tree")
    args = parser.parse_args(argv)
    try:
        tree = build(args.assets, args.out)
    except (MarketplaceError, build_release.ReleaseError, OSError) as exc:
        print(f"build_marketplace: {exc}", file=sys.stderr)
        return 1
    print(tree)
    return 0


if __name__ == "__main__":
    sys.exit(main())
