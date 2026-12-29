"""Create, find, show, rename and move BRIEFs.

Runs as `cli.py brief`, or as a script from an installed kit or plugin, which have no `cli.py` of
their own to run. Exit codes: 0 success, 1 nothing found, 2 the request could not be carried out.
"""

import argparse
import datetime as dt
import sys
from pathlib import Path
from typing import TextIO

KIT = Path(__file__).resolve().parents[1]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from core import briefs, config as config_mod, projects  # noqa: E402

EXIT_OK, EXIT_NONE, EXIT_ERROR = 0, 1, 2
FIND_LIMIT = 20
MAX_SUMMARY_CHARS = 240


def add_project_options(command: argparse.ArgumentParser, *, required: bool) -> None:
    """Add the options that say which projects a BRIEF belongs to.

    Args:
        command: The subcommand's parser.
        required: Whether the projects must be named; otherwise the current directory's is used.
    """
    choice = command.add_mutually_exclusive_group(required=required)
    default = "" if required else " (default: the current directory's project)"
    choice.add_argument(
        "--project",
        dest="projects",
        type=Path,
        action="append",
        metavar="DIR",
        help=f"project directory; repeat it for work that spans projects{default}",
    )
    choice.add_argument("--general", action="store_true", help="the work has no project")


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", type=Path, help="home directory to act on (default: the user home)")
    common.add_argument("--runtime", default="", help="use this runtime's configured BRIEF directory")
    result = argparse.ArgumentParser(prog="brief", description="Create, find, show, rename and move BRIEFs.")
    commands = result.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", parents=[common], help="create a BRIEF and print its path")
    create.add_argument("title")
    create.add_argument("--stdin", action="store_true", help="read the text that follows the header from stdin")
    add_project_options(create, required=False)
    find = commands.add_parser("find", parents=[common], help="search all BRIEFs, most recently changed first")
    find.add_argument("words", nargs="*", help="words the BRIEF must contain, or its filename")
    find.add_argument("--project", type=Path, metavar="DIR", help="only this directory's project")
    find.add_argument("--state", choices=briefs.STATES)
    show = commands.add_parser("show", parents=[common], help="print a BRIEF's current path and its text")
    show.add_argument("reference", help="its filename or any earlier path")
    rename = commands.add_parser("rename", parents=[common], help="change a BRIEF's title")
    rename.add_argument("reference", help="its filename or any earlier path")
    rename.add_argument("title")
    move = commands.add_parser("move", parents=[common], help="move a BRIEF to another project")
    move.add_argument("reference", help="its filename or any earlier path")
    add_project_options(move, required=True)
    return result


def named_project(directory: Path, home: Path) -> Path:
    """Resolve a directory the user named as a project.

    Args:
        directory: The directory.
        home: Home directory that `~` stands for.

    Returns:
        The main checkout of the project containing it, or the directory itself outside git.

    Raises:
        BriefError: It is not an existing directory.
    """
    path = config_mod.expand_path(str(directory), home).absolute()
    if not path.is_dir():
        msg = f"not a directory: {path}"
        raise briefs.BriefError(msg)
    return projects.project_root(str(path), home) or path.resolve()


def chosen_projects(args: argparse.Namespace, home: Path) -> tuple[Path, ...]:
    """Resolve the projects a create or move request names.

    Args:
        args: The parsed arguments.
        home: Home directory that `~` stands for.

    Returns:
        The main checkouts without repetition; empty for work without a project.
    """
    if args.general:
        return ()
    if args.projects:
        return tuple(dict.fromkeys(named_project(directory, home) for directory in args.projects))
    current = projects.project_root(str(Path.cwd()), home)
    return () if current is None else (current,)


def one_line(text: str, limit: int) -> str:
    """Fit text on one line of printable characters.

    Args:
        text: The text.
        limit: Maximum length.

    Returns:
        The text with whitespace collapsed, control characters dropped and any excess cut.
    """
    line = "".join(char for char in " ".join(text.split()) if char.isprintable())
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def describe(brief: briefs.Brief) -> str:
    """Describe a BRIEF found by a search.

    Args:
        brief: The BRIEF.

    Returns:
        Its title, state, date and projects, its path, and its summary when it has one.
    """
    changed = dt.datetime.fromtimestamp(brief.modified).astimezone().date().isoformat()
    details = ", ".join([brief.state, changed, *(Path(project).name for project in brief.projects)])
    lines = [
        f"- {one_line(brief.title, MAX_SUMMARY_CHARS)} ({one_line(details, MAX_SUMMARY_CHARS)})",
        f"  {brief.path}",
    ]
    if brief.summary:
        lines.append(f"  {one_line(brief.summary, MAX_SUMMARY_CHARS)}")
    return "\n".join(lines)


def cmd_find(store: Path, args: argparse.Namespace, home: Path, out: TextIO) -> int:
    """Print the BRIEFs a search matches, saying when the list was cut.

    Args:
        store: The BRIEF store.
        args: The parsed arguments.
        home: Home directory that `~` stands for.
        out: Where results are printed.

    Returns:
        EXIT_OK, or EXIT_NONE when nothing matched.
    """
    project = named_project(args.project, home) if args.project else None
    found = [
        brief
        for brief in briefs.read_all(store)
        if (project is None or briefs.belongs(brief, project))
        and args.state in (None, brief.state)
        and (not args.words or briefs.mentions(brief, args.words))
    ]
    if not found:
        print(f"No BRIEF matches in {store}.", file=out)
        return EXIT_NONE
    print("\n".join(describe(brief) for brief in found[:FIND_LIMIT]), file=out)
    if len(found) > FIND_LIMIT:
        print(f"{len(found) - FIND_LIMIT} more match; add words to narrow the search.", file=out)
    return EXIT_OK


def run(store: Path, args: argparse.Namespace, home: Path, out: TextIO) -> int:
    """Carry out one request; BriefError and OSError propagate.

    Args:
        store: The BRIEF store.
        args: The parsed arguments.
        home: Home directory that `~` stands for.
        out: Where results are printed.

    Returns:
        The exit code.
    """
    if args.command == "find":
        return cmd_find(store, args, home, out)
    if args.command == "show":
        path = briefs.locate(store, args.reference)
        print(f"{path}\n\n{path.read_text(encoding='utf-8', errors='replace')}", end="", file=out)
        return EXIT_OK
    if args.command == "create":
        body = sys.stdin.read() if args.stdin else ""
        path = briefs.create(store, args.title, chosen_projects(args, home), body)
    elif args.command == "rename":
        path = briefs.rename(store, args.reference, args.title)
    else:
        path = briefs.move(store, args.reference, chosen_projects(args, home))
    print(path, file=out)
    return EXIT_OK


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    """Run the command; expected failures print one stderr line.

    Args:
        argv: The arguments without the program name, or None for `sys.argv`.
        out: Where results are printed, or None for stdout.

    Returns:
        EXIT_OK, EXIT_NONE or EXIT_ERROR.
    """
    args = parser().parse_args(argv)
    try:
        home = args.home.expanduser().absolute() if args.home else config_mod.resolve_home(KIT)
    except RuntimeError as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR
    adapter = KIT / "adapters" / args.runtime / "config.json" if args.runtime else None
    settings = config_mod.load_config(config_mod.sources_for(args.runtime, home, adapter))
    try:
        return run(config_mod.brief_dir(settings, home), args, home, out or sys.stdout)
    except (briefs.BriefError, OSError, UnicodeError) as exc:
        print(f"context-guard: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
