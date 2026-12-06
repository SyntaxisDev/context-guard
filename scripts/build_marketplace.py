#!/usr/bin/env python3
"""Extract a release's marketplace zips into the trees that runtime-native git marketplaces serve.

`--assets DIR` holds the assets `build_release.py` wrote: per runtime
`<plugin>-<runtime>-marketplace-<version>.zip` and `SHA256SUMS`. Every marketplace zip must have
the digest `SHA256SUMS` lists and is then extracted into `--out OUT/<runtime>/`, which must not
exist yet. Nothing is rebuilt: each tree is the zip's content, and zipping it again with
`build_release.write_zip` must reproduce that digest, so a tree that differs from its release asset
in any byte, path or mode, or holds a file the zip writer skips, is refused. Every plugin in the
trees must also carry one clean build identity of the release version, as `build_release.py`
requires. Run it from a checkout of the release commit, so the zip writer is the one that built
the assets. Prints one `<runtime> <tree>` line per tree.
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

from scripts import build_release  # noqa: E402

MARKETPLACE_ZIP = re.compile(r"(?P<plugin>.+)-(?P<runtime>[a-z0-9_]+)-marketplace-(?P<version>[^/]+)\.zip")
REGULAR_FILE = 0o100000
FILE_TYPE = 0o170000
EXECUTABLE = 0o111


class MarketplaceError(Exception):
    """Release assets that cannot become marketplace trees; main prints it and exits 1."""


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


def marketplace_zips(sums: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Select the marketplace zips a checksum list names and their shared version.

    Args:
        sums: Digest by asset name.

    Returns:
        The release version and the marketplace zip name by runtime.

    Raises:
        MarketplaceError: No marketplace zip is listed, the zips name different versions or plugins,
            or a runtime has two.
    """
    found = [(match, name) for name in sorted(sums) if (match := MARKETPLACE_ZIP.fullmatch(name))]
    if not found:
        msg = f"{build_release.CHECKSUMS} lists no <plugin>-<runtime>-marketplace-<version>.zip"
        raise MarketplaceError(msg)
    if len({(match["plugin"], match["version"]) for match, _ in found}) > 1:
        msg = f"marketplace zips name different plugins or versions: {', '.join(name for _, name in found)}"
        raise MarketplaceError(msg)
    by_runtime = {match["runtime"]: name for match, name in found}
    if len(by_runtime) != len(found):
        msg = f"a runtime has more than one marketplace zip: {', '.join(name for _, name in found)}"
        raise MarketplaceError(msg)
    return found[0][0]["version"], by_runtime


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
    """Extract a marketplace zip into a new directory, keeping each file's executable bit.

    Args:
        archive: The marketplace zip.
        tree: The directory to create.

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


def build(assets: Path, out: Path) -> list[tuple[str, Path]]:
    """Turn verified release assets into one marketplace tree per runtime.

    Args:
        assets: The release assets directory.
        out: The directory to create; it holds `<runtime>/` per marketplace zip.

    Returns:
        (runtime, tree) pairs sorted by runtime. Identity failures raise `build_release.ReleaseError`
        through `build_release.check_identities` and `check_listings`; the partial `out` is removed.

    Raises:
        MarketplaceError: `out` exists, or the assets cannot be read, extracted or reproduced.
    """
    if out.exists():
        msg = f"{out} already exists; marketplace trees are written to a new directory"
        raise MarketplaceError(msg)
    sums = read_checksums(assets)
    version, zips = marketplace_zips(sums)
    out.mkdir(parents=True)
    try:
        trees = []
        for runtime, name in sorted(zips.items()):
            check_digest(assets / name, sums[name])
            tree = out / runtime
            extract(assets / name, tree)
            check_round_trip(tree, sums[name], name)
            trees.append((runtime, tree))
        build_release.check_listings(out, [runtime for runtime, _ in trees])
        build_release.check_identities(build_release.plugin_roots(out), version)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return trees


def main(argv: list[str] | None = None) -> int:
    """Build the marketplace trees and print each runtime and tree path.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.

    Returns:
        0 on success, 1 when the assets cannot become marketplace trees.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--assets", type=Path, required=True, help="release assets directory with SHA256SUMS")
    parser.add_argument("--out", type=Path, required=True, help="new directory for one tree per runtime")
    args = parser.parse_args(argv)
    try:
        trees = build(args.assets, args.out)
    except (MarketplaceError, build_release.ReleaseError, OSError) as exc:
        print(f"build_marketplace: {exc}", file=sys.stderr)
        return 1
    for runtime, tree in trees:
        print(f"{runtime} {tree}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
