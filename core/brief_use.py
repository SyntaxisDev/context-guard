"""Recognize which BRIEFs a session reads and writes, from file paths and shell commands."""

import re
import shlex
from collections.abc import Iterable
from pathlib import Path

from core import briefs
from core.config import expand_path
from core.observation import READ, WRITE
from core.render import BRIEF_MODULE, BRIEF_SCRIPT

SHELL_OPERATORS = "();<>|&\n"
HEREDOC = re.compile(r"(<<-?[ \t]*(['\"]?)(\w+)\2[^\n]*)\n.*?^[ \t]*\3[ \t]*$", re.DOTALL | re.MULTILINE)
COPY_COMMANDS = {"cp", "mv", "install"}
IN_PLACE_COMMANDS = {"sed", "perl"}
NAMING_COMMANDS = {"echo", "printf", "ls", "rm"}
COMMAND_WRAPPERS = {"sudo", "env", "command", "nohup", "time"}
ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
BRIEF_FILES = (f"/{BRIEF_MODULE}", f"/{BRIEF_SCRIPT}")
VALUE_OPTIONS = {"--home", "--runtime", "--project"}
REFERENCE_ACTIONS = {"show": READ, "rename": WRITE, "move": WRITE}
CREATE = "create"
CHANGE_DIRECTORY = "cd"
DIRECTORY_COMMANDS = {CHANGE_DIRECTORY, "pushd", "popd"}


def stored_file(path: str | None, directory: Path, home: Path) -> Path | None:
    """Resolve a path that names a Markdown file in the BRIEF store or one of its folders.

    Args:
        path: Candidate path; `~` expands against `home`.
        directory: The BRIEF store.
        home: Home directory that `~` stands for.

    Returns:
        The resolved path when it is directly in the resolved store or one folder below, else None, also when it
        cannot be resolved.
    """
    if not path or not path.endswith(".md"):
        return None
    try:
        resolved, store = expand_path(path, home).resolve(), directory.resolve()
    except OSError, RuntimeError, ValueError:
        return None
    return resolved if store in (resolved.parent, resolved.parent.parent) else None


def resolve(path: str, cwd: str, home: Path) -> str:
    """Make a command's path absolute against its working directory.

    Args:
        path: Path as written; `~` expands against `home`.
        cwd: The command's working directory, or empty when unknown.
        home: Home directory that `~` stands for.

    Returns:
        The expanded path, joined to `cwd` when relative and `cwd` is known.
    """
    candidate = expand_path(path, home)
    return str(candidate if candidate.is_absolute() or not cwd else Path(cwd) / candidate)


def store_path(paths: list[str], cwd: str, home: Path, store: Path) -> str | None:
    """Return the last path that names a BRIEF, such as among a patch's targets.

    Args:
        paths: Paths as written.
        cwd: The working directory they are relative to, or empty when unknown.
        home: Home directory that `~` stands for.
        store: The BRIEF store.

    Returns:
        The absolute path, or None when none is in the store.
    """
    resolved = [resolve(path, cwd, home) for path in reversed(paths)]
    return next((path for path in resolved if stored_file(path, store, home)), None)


def shell_words(command: str) -> list[str]:
    """Split a command line into words and operators, without the bodies of its here-documents.

    Args:
        command: The shell command line.

    Returns:
        The words, with each run of adjacent operator characters as one word; split on whitespace alone when the
        quoting is unbalanced.
    """
    text = HEREDOC.sub(r"\1", command)
    lexer = shlex.shlex(text, posix=True, punctuation_chars=SHELL_OPERATORS)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    try:
        return list(lexer)
    except ValueError:
        return text.split()


def command_segments(words: list[str]) -> list[tuple[list[str], list[str]]]:
    """Split shell words into simple commands and their output redirect targets.

    Args:
        words: Words and operators from `shell_words`.

    Returns:
        The arguments and the redirect targets of each simple command.
    """
    segments: list[tuple[list[str], list[str]]] = [([], [])]
    writes = False
    for word in words:
        arguments, targets = segments[-1]
        if not word or word.strip(SHELL_OPERATORS):
            (targets if writes else arguments).append(word)
            writes = False
        elif ">" in word:
            writes = True
            if arguments and arguments[-1].isdecimal():
                arguments.pop()
        elif "<" not in word:
            segments.append(([], []))
            writes = False
    return segments


def command_words(arguments: list[str]) -> list[str]:
    """The command and its operands, past leading NAME=value assignments, wrappers and their options.

    Args:
        arguments: One simple command's arguments without redirects.

    Returns:
        The arguments from the wrapped command's name on.
    """
    index = 0
    while index < len(arguments) and (
        ENV_ASSIGNMENT.match(arguments[index])
        or Path(arguments[index]).name in COMMAND_WRAPPERS
        or arguments[index].startswith("-")
    ):
        index += 1
    return arguments[index:]


def segment_accesses(arguments: list[str], targets: list[str]) -> list[tuple[str, str]]:
    """Classify the words of a simple command that can name files.

    Redirect and tee targets, cp/mv/install destinations and files edited in place are writes; the operands
    of a command that only names files count as nothing, and other operands are reads.

    Args:
        arguments: The simple command's arguments.
        targets: Its output redirect targets.

    Returns:
        (READ or WRITE, word) for every such word.
    """
    arguments = command_words(arguments)
    name = Path(arguments[0]).name if arguments else ""
    operands = [word for word in arguments[1:] if not word.startswith("-")]
    if name in NAMING_COMMANDS:
        operands = []
    in_place = name in IN_PLACE_COMMANDS and any(re.match(r"-\w*i|--in-place", word) for word in arguments[1:])
    split = 0 if name == "tee" or in_place else len(operands) - 1 if name in COPY_COMMANDS else len(operands)
    return (
        [(READ, word) for word in operands[:split]]
        + [(WRITE, word) for word in operands[split:]]
        + [(WRITE, word) for word in targets]
    )


def command_arguments(arguments: list[str]) -> list[str] | None:
    """Return what a simple command passes to the BRIEF command.

    Args:
        arguments: The simple command's arguments.

    Returns:
        The subcommand and its operands, without options and their values; None when the BRIEF command is not run.
    """
    words = command_words(arguments)
    start = next((index for index, word in enumerate(words[:2]) if word.endswith(BRIEF_FILES)), None)
    if start is None:
        return None
    rest = words[start + 1 :]
    return [
        word
        for previous, word in zip(["", *rest], rest, strict=False)
        if not word.startswith("--") and previous not in VALUE_OPTIONS
    ]


def created_path(output: str, home: Path, store: Path, others: Iterable[str]) -> str | None:
    """Find the path the BRIEF command printed for a new BRIEF.

    Args:
        output: What the shell command printed.
        home: Home directory that `~` stands for.
        store: The BRIEF store.
        others: The path each other BRIEF command of the same tool call used and printed once.

    Returns:
        The last further line that is a BRIEF's path, or None; search results are indented, so they never count.
    """
    printed = [line for line in output.splitlines() if Path(line).is_absolute() and stored_file(line, store, home)]
    printed.reverse()
    for path in others:
        if path in printed:
            printed.remove(path)
    return next(iter(printed), None)


def command_access(arguments: list[str], store: Path) -> tuple[str, str] | None:
    """Classify the existing BRIEF that one run of the BRIEF command used, once it has finished.

    Args:
        arguments: Its arguments, from `command_arguments`.
        store: The BRIEF store.

    Returns:
        (READ or WRITE, current path), or None for a creation, a search or when no such BRIEF exists.
    """
    action, reference = [*arguments, "", ""][:2]
    if action not in REFERENCE_ACTIONS or not reference:
        return None
    try:
        return REFERENCE_ACTIONS[action], str(briefs.locate(store, reference))
    except briefs.BriefError, OSError:
        return None


def file_access(arguments: list[str], targets: list[str], cwd: str, home: Path, store: Path) -> list[tuple[str, str]]:
    """Classify the BRIEF files a simple command names.

    Args:
        arguments: The simple command's arguments.
        targets: Its output redirect targets.
        cwd: Its working directory, or empty when unknown.
        home: Home directory that `~` stands for.
        store: The BRIEF store.

    Returns:
        (READ or WRITE, absolute path) for each.
    """
    named = [
        (kind, resolve(word, cwd, home)) for kind, word in segment_accesses(arguments, targets) if word.endswith(".md")
    ]
    return [(kind, path) for kind, path in named if Path(path).is_absolute() and stored_file(path, store, home)]


def directory_after(arguments: list[str], cwd: str, home: Path) -> str:
    """The working directory for what follows a simple command.

    Args:
        arguments: The simple command's arguments.
        cwd: Its working directory, or empty when unknown.
        home: Home directory that `~` stands for.

    Returns:
        The directory that `cd` with one operand names; empty, for unknown, after any other `cd`, `pushd` or `popd`
        or when there is no such directory; else `cwd`.
    """
    words = command_words(arguments)
    if not words or words[0] not in DIRECTORY_COMMANDS:
        return cwd
    [name, *operands] = words
    target = resolve(operands[0], cwd, home) if name == CHANGE_DIRECTORY and len(operands) == 1 else ""
    return target if Path(target).is_dir() else ""


def simple_commands(commands: Iterable[str], cwd: str, home: Path) -> list[tuple[list[str], list[str], str]]:
    """Split the shell commands of one tool call into simple commands, each with the directory it runs in.

    Args:
        commands: The shell command lines.
        cwd: The directory each command line starts in, or empty when unknown.
        home: Home directory that `~` stands for.

    Returns:
        The arguments, the redirect targets and the working directory of each simple command. A subshell's `cd`
        counts for what follows the subshell too.
    """
    found = []
    for command in commands:
        directory = cwd
        for arguments, targets in command_segments(shell_words(command)):
            found.append((arguments, targets, directory))
            directory = directory_after(arguments, directory, home)
    return found


def latest(accesses: Iterable[tuple[str, str] | None]) -> tuple[str, str] | None:
    """Choose the BRIEF access that stands for a whole tool call.

    Args:
        accesses: (READ or WRITE, absolute path) in the order they happened; None entries are skipped.

    Returns:
        The last write, else the last read, else None.
    """
    found = [access for access in accesses if access is not None]
    writes = [access for access in found if access[0] == WRITE]
    return (writes or found or [None])[-1]


def shell_access(
    commands: Iterable[str], cwd: str, home: Path, store: Path, output: str = ""
) -> tuple[str, str] | None:
    """Classify the BRIEF that the finished shell commands of one tool call used.

    Args:
        commands: The shell command lines, in order; a tool call has several when it is a script that runs them.
        cwd: The directory each command line starts in, or empty when unknown.
        home: Home directory that `~` stands for.
        store: The BRIEF store.
        output: What they printed together; a BRIEF created with the BRIEF command is known only from here.

    Returns:
        The `latest` access, or None when they used no BRIEF.
    """
    runs = [(*run, command_arguments(run[0])) for run in simple_commands(commands, cwd, home)]
    named = [None if arguments is None else command_access(arguments, store) for *_, arguments in runs]
    created = created_path(output, home, store, [access[1] for access in named if access is not None])
    found: list[tuple[str, str] | None] = []
    for (words, targets, directory, arguments), access in zip(runs, named, strict=True):
        if arguments is None:
            found += file_access(words, targets, directory, home, store)
            continue
        if created is not None and arguments[:1] == [CREATE]:
            found.append((WRITE, created))
        found += [access, *file_access([], targets, directory, home, store)]
    return latest(found)
