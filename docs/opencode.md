# OpenCode

The OpenCode adapter needs OpenCode 2.7.0 or later, the version it was checked with. OpenCode 1 has another plugin
interface and is not supported. The [conformance guide](conformance.md) defines the contracts that every runtime shares.

OpenCode has no command hooks. It loads JavaScript plugins, so context-guard installs one small plugin file that reports
facts to `adapters/opencode/hooks.py` and applies the answer. Every decision is made in Python, by the same core that
serves the other runtimes.

There are two ways to install, and a profile should use one: the script installer, which writes the files below, or the
[plugin package](#plugin-package).

## Installed files

`<profile>` is `$OPENCODE_CONFIG_DIR` when set, otherwise `opencode` in `$XDG_CONFIG_HOME` or `~/.config`.

| file | content |
| --- | --- |
| `<profile>/plugins/context-guard.js` | the plugin, rendered from `adapters/opencode/plugin.js` with the kit's Python and `hooks.py` |
| `<profile>/skills/<name>/SKILL.md` | the shared skills and, with the `engineering` component, the four engineering skills |
| `<profile>/AGENTS.md` | one marked block per component: the orchestration entry and the engineering entry |

`opencode.json` and `opencode.jsonc` are never changed. OpenCode loads every file in `<profile>/plugins` and asks for no
trust, so the plugin is active from the next session, without a step like Codex's `/hooks`. To keep the plugin installed
but turned off, add `"-context-guard"` to `plugins` in OpenCode's own configuration.

## Plugin package

The package is an npm package directory that holds the same plugin with its own copy of the Python code, so it needs no
script install. It does need Python 3.14 or later on the machine, which its
[launcher](distribution.md#claude-plugin-layout) finds.

```sh
uv run --python 3.14 python cli.py package --runtime opencode --out /tmp/opencode-package
```

| file | role |
| --- | --- |
| `package.json` | name, version and the module to load |
| `plugin.js` | the plugin, which starts `adapters/opencode/hooks.py` through the launcher and adds the skills |
| `hooks/context-guard-hook`, `skills/`, `core/`, `content/`, `adapters/opencode/` | the launcher, the skills' files and the vendored code |

OpenCode reads no skills directory from a plugin, so `plugin.js` carries the text of each skill and registers it.
OpenCode also has no marketplace listing. It installs a package from a directory of a Git repository, and the
[`marketplace` branch](distribution.md#marketplace-branch) holds one:

```sh
opencode plugin add 'github:SyntaxisDev/context-guard#marketplace::path:plugins/opencode/context-guard'
```

The command adds the package to `plugins` in OpenCode's global configuration file and rewrites that file's formatting.
To install without Git, unzip the plugin zip of a [release](distribution.md#releases) and add the absolute path of its
directory to `plugins` yourself.

- **Updates.** With the branch `marketplace`, OpenCode checks for a new release at startup and every 24 hours and
  installs it without asking. To decide yourself, name a release instead, as in
  `#marketplace/v<version>::path:plugins/opencode/context-guard`. It stays at that version.
- **Roll back.** Remove the package, then add it at the release you want.
- **Remove.** First remove the persistent guidance with the command below, which lives in the plugin. Then run
  `opencode plugin remove` with the same text that `plugin add` received; OpenCode does not accept the plugin's name.
- **Both ways installed.** OpenCode loads the script-installed plugin and reports the package as
  `Duplicate plugin ID: context-guard`, so nothing is added twice.

A plugin cannot carry instructions. A main session therefore offers once to run this command, which writes the
orchestration entry to the global `AGENTS.md` ([persistent guidance](#persistent-guidance)); `uninstall` removes it:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/opencode/instructions.py install
```

The plugin root is the directory you named, or for a Git package
`~/.cache/opencode/npm/git-*/<time>/node_modules/context-guard`, in which the time changes with each update. The
command supports `--dry-run`, `--home` and `--profile`. The package does not include the
[engineering foundations](#engineering-foundations).

`opencode plugin` commands start OpenCode's background service. `opencode service stop` stops it.

## Model steps

The plugin uses one context hook, `experimental.step`, which OpenCode runs before each request to the model. The plugin
sends the session id, its parent, whether the step starts on new input, the last assistant message's usage and tool
calls, the last completed compaction and the model's limits. It never sends prompt text. When the answer holds text, the
plugin adds it to the conversation as a message, which stays in the session's history.

One step means one thing, and the first that applies wins:

| step | event | what it can add |
| --- | --- | --- |
| a subagent's step | `tool` | nothing; BRIEF use and spawns are recorded |
| the session's first step that context-guard sees, or the first of a fork | `session` | the BRIEF list and notices |
| the first step after a compaction | `compact` | pointers to the BRIEFs the session was using |
| the first step for new input | `prompt` | a reminder |
| any other step | `tool` | a reminder |

A resumed session keeps its history, so it gets no second list while context-guard remembers it. A session unused for more
than 30 days is forgotten when another one next starts or compacts, and then gets a list again. Tool calls are read from
the message that made them, once each. `read`, `write` and `edit` name a file; for `shell`, `patch` and `execute` the
BRIEF is found in the command, patch or script. A call that failed records nothing.

The hook runs inside the model step, so a turn with many tool calls gets its reminder while it is still running. Each
call starts one short Python process. The plugin stops it after the hook timeout of 5 seconds, and any failure leaves the
step as OpenCode prepared it.

## Context size and compaction

Context size is the usage of the last assistant message: input, output, reasoning, cache reads and cache writes.
OpenCode stores zeros when a provider reports no usage, which counts as unknown. Usage from before the last compaction
is ignored. The window is the smaller of the model's `input` and `context` limits, as in OpenCode's own
compaction.

Two cases give no compaction reminder before OpenCode compacts:

- **Small windows.** OpenCode compacts when it has less than 15% of the window or 16,000 tokens left, whichever is
  larger. With a window under 64,000 tokens that is before the reminder at 75%.
- **Unknown windows.** A model without configured limits gives no window. Growth reminders still come.

After a compaction the next step of the same session, often in the same turn, is pointed at the BRIEFs it was using.

## Subagents

The `subagent` tool takes `agent`, `description`, `prompt`, an optional `model` as `provider/model#variant`, and a
`sessionID` to continue an earlier agent. A subagent is a session with a `parentID`. It reads the same global
`AGENTS.md`, so it gets the persistent guidance, and it gets no BRIEF list, reminders or offers.

Agents run in the background. When one finishes, OpenCode itself adds the result to the parent and starts a turn if the
parent is idle. `background_result_wake` is therefore declared `not_applicable`: there is nothing for context-guard to
deliver.

## BRIEF access

OpenCode's default rules allow every tool, including files outside the project, so BRIEFs work without any setup. Users
who set a rule to `ask` would be asked for each BRIEF. The plugin answers those questions itself, through OpenCode's
documented `permission` hook `evaluate`, when the request is only about BRIEFs:

- reading, writing or editing a file in the BRIEF store, or using a directory of it. Paths are compared with links
  resolved, so a link that leads out of the store does not count;
- a shell command that is exactly the installed `brief` command, with plain or quoted arguments and at most one quoted
  here-document as its input. Anything more, such as a second command, a comment, a redirect, a wildcard, a variable or
  an assignment before it, is left to the user.

OpenCode applies its rules before it calls the hook, and the plugin acts only on `ask`. A rule or a managed policy that
denies still denies, and one that a managed policy sets to `ask` still asks. Inside Code Mode (`execute`), a shell
command is always left to the user, because the plugin cannot see the complete command.

Opt out with `config set brief_access.enabled false`; it takes effect at once. The `plan` and `explore` agents deny
edits, so they can read BRIEFs but not save them.

## Persistent guidance

`install`, or the package's command, adds the orchestration entry (`content/policy/orchestration.md`) to the global `<profile>/AGENTS.md` as a
marked block. Text outside context-guard's blocks is never changed
([ownership and conflicts](architecture.md#persistent-guidance)).

A symlinked `AGENTS.md`, for example one linked to instructions shared with other tools, is never written. Until
its target holds the current block, `install` reports a conflict, prints the block and installs everything else,
and `update --apply` to a newer release changes nothing for any runtime
([release updates](distribution.md#updating-script-installs-from-a-published-release)). Either add the printed
blocks to the target, which then gives them to every tool that reads it, or replace the link with a file and rerun.
A file in place of the link ends the sharing unless `opencode.json` lists the shared file, for example
`"instructions": ["~/.agents/AGENTS.md"]`: OpenCode 2.7.0 then loads it beside `AGENTS.md`, with context-guard's
blocks kept out of the shared file. context-guard does not write that setting.

OpenCode reads `~/.claude/CLAUDE.md` only while the global `AGENTS.md` does not exist. Installing into a profile without
one creates the file and so ends that fallback. The installer says so, and `doctor` repeats it, while the file holds
nothing but context-guard's blocks: copy any instructions you want OpenCode to follow into it. Uninstalling removes a
file the install created, and the fallback returns. context-guard never reads the Claude Code profile. Project
`CLAUDE.md` files are not affected.

OpenCode also lists skills from `~/.claude/skills` and `~/.agents/skills`. When context-guard is installed for Claude
Code too, a skill of the same name is listed once and the one in the OpenCode profile is used.

## Engineering foundations

`install --component engineering` adds its own marked block to the same `AGENTS.md`, which refers to the kit's
`content/engineering/*.md` by absolute path, and the `investigation`, `design`, `verification` and `review` skills. A user
who set `external_directory` or `read` to `ask` is asked before the agent reads those files, because the plugin answers
only for BRIEFs.

A prompt loads a skill with `@<name>`, and the model loads one with the `skill` tool. `/review` is OpenCode's own command;
use `@review` for the installed skill
([every runtime](feature-registry.md#engineering-skill-discovery-and-invocation)).

## Limits

- **The step hook is experimental.** OpenCode can change or remove it in any release. If it disappeared, sessions would
  go on without BRIEF lists, reminders and recovery, and with no error. Guidance, skills and the `permission` hook do not
  depend on it. While the hook works with default settings, the second prompt of a session normally adds a
  `prompt` record to `~/.context-guard/state/opencode/events.jsonl`, unless a compaction came just before it. The log is
  best effort, so one missing record proves nothing. The native check below tests a new release.
- **Not checked:** Windows; the desktop and web apps; installing the package with the `github:` form, as opposed to
  another Git URL; whether a model acts on a reminder or a BRIEF list; very
  long histories, which the plugin reads at each step.

## Evidence

Checked with OpenCode 2.7.0 on macOS and Linux, in real sessions with a scripted model. Recorded hook payloads are in
`tests/fixtures/opencode/`. The following command repeats the check. It installs into a temporary home, needs no login
and spends nothing:

```sh
uv run --python 3.14 python scripts/opencode_smoke.py
```

With `--package` it builds the plugin package and loads that instead.

It sets every tool except `subagent` and `skill` to `ask` and establishes that:

- a new session gets the guidance and the BRIEF list, can create, read and edit BRIEFs without a question, and gets a
  reminder in the middle of a turn;
- a compacted session is pointed at its BRIEFs, a subagent gets only the guidance, and its result reaches the
  parent in a new request, without a prompt, after the parent gave its final answer;
- the `brief` skill loads with its text and its directory;
- other shell commands still ask, including ones that also run `brief`. This part asks about `shell` only, because
  another open question would hide a wrong answer from the plugin. One of its commands hides a second one behind a shell
  comment, in text that OpenCode cannot split into separate commands.

`--capture <directory>` keeps the payloads, which `scripts/record_payloads.py --runtime opencode --opencode-capture
<directory>` turns into fixtures without their text, paths and ids.

Checked separately with a local Git repository laid out like the `marketplace` branch: `opencode plugin add` installs the
package and the same checks pass, a new commit on the branch is installed as an update, a package added at a tag stays at
it, and `plugin remove` removes it.

Checked separately in the interactive interface: the BRIEF list reaches the first request, `@design` and `@review` load
the installed skills, and `/review` runs OpenCode's command.
