# Architecture

context-guard warns about growing chat context, keeps BRIEFs of the work, and guides agents in
delegating work to the runtime's own subagents. One runtime-neutral core and one content source serve Grok Build, Codex,
Genie, Claude Code, GitHub Copilot CLI and OpenCode through thin adapters.

```text
content/   policy, skills, defaults.json                             (what users receive)
           engineering/ principles, project foundations, skills/      (installed by the engineering component)
core/      config, observation, policy, compose, briefs, brief_command, brief_context, (runtime-neutral logic)
           brief_use, projects, access, writable_roots, offers, reminders, state, events, render, install,
           install_spec, installation, instructions, kit, package, deadline, processes
adapters/<runtime>/  adapter.py, mapping.py, hooks.py, config.json, instructions.py, tests/
           (extras: codex rollout.py, tools.py; claude transcript.py, plugin.py;
           opencode plugin.js, plugin.py, tools.py, permissions.py)
cli.py     install | uninstall | doctor | status | package | update | config | brief
```

![context-guard architecture](architecture.svg)

Data flows `content -> core.render -> adapter mapping -> native files`, and
`native hook payload -> adapter observe -> core.policy -> Decision -> adapter respond`.
Python is 3.14+, standard library only. `core/` never imports an adapter and never names a
runtime home; every home and path is passed in. An adapter never reads another runtime's home.

A runtime whose hooks cannot feed the policy, currently Grok Build, has no `hooks.py`: its adapter is a
declaration and a mapping, and it installs only native files ([grok.md](grok.md)).

Every feature has a declared disposition in every registered adapter. Where a runtime has no native mechanism,
its adapter supplies the closest equivalent, or its runtime page in `docs/` states the gap and why.
Shared guidance text holds for every runtime; runtime-specific wording comes from mapping placeholders.

## Adapter contract

No dispatcher superclass. Each adapter supplies functions; `mapping` is the only piece an adapter
without hooks has:

| piece                                                            | responsibility                                                                                                                             |
| ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `observe(payload) -> Observation`                                | native payload to `Observation` (tokens, window, model, `is_subagent`, `compacted`, cwd, prompt, `ToolUse`). `ValueError` means fail open. |
| `respond(decision) -> payload`                                   | `Decision` to the runtime's response shape; any error means pass.                                                                          |
| `mapping.runtime_mapping`/render                                 | the runtime's values for shared text: names, the BRIEF store and command, runtime notes.                                                       |
| `mapping.install_spec(home, kit, python, config) -> InstallSpec` | kit-owned files, JSON merges (hook events and matchers, `deadline.HOOK_TIMEOUT_SECONDS`), text edits, retired entries.                      |
| `config.json`                                                    | runtime-specific telemetry, hook and subagent settings, where the runtime has any.                                                         |
| `contribute(obs, state) -> Contribution`                         | optional adapter context for the composer: mandatory text, groups, keyed items, `settle`. It may update the locked state.                |

Hook flow, all inside `deadline.run_within(..., pass)`: read stdin, load config, `observe`,
`policy.evaluate` (the commit point, see [Context composition](#context-composition)), `respond`. Saving the session state commits the deadline: the save happens
only while at least `deadline.COMMIT_RESERVE_SECONDS` remain, and afterwards the deadline no
longer interrupts, so the response matching the saved state is the one printed. Each adapter
`main()` is the process boundary: any other exception prints the native pass response and one
stderr line. Adapters persist their own data under `state.adapter`; the core keeps `growth`, `compaction`,
`brief_read` and `brief_written`.

## Policy

Two concerns give a reminder, defined in `core/reminders.py`. **Growth** repeats at every multiple of
`reminders.growth_tokens` (150000): 150k, 300k and so on. **Compaction** comes once, at
`reminders.compaction_fraction` (0.75) of the runtime's context window; with an unknown window it never
comes, and a fraction above 1 turns it off. Unknown tokens fail open. `reminders.growth_tokens` is at
least 1.

- **Once per level.** State records the growth multiple last covered (`growth`) and whether the compaction
  reminder was given (`compaction`). A jump past several levels gives one reminder.
- **Coalescing.** When one reminder is due and the other lies at most a tenth of the growth interval
  ahead, one `combined` text covers both and neither comes again. A growth reminder likewise covers a next
  multiple that near.
- **Advisory only.** A reminder (`growth`, `compaction` or `combined`) is a note for the model; it stops neither a
  prompt nor a tool call, however large the context. A prompt can be an automated result, notification or wake-up that
  nobody would send again, so stopping it would lose it.
- **Prompt text** never reaches session state, the event log or hook messages.
- **Re-arm.** Compaction (`compacted` or the `compact` event), or live context back under every
  reminder level, forgets the reminders given. A zero token reading is unknown telemetry and never re-arms.
  Compaction itself is left to the runtime.
- **Bookkeeping prompts.** A prompt that starts with `[context-guard]`, such as the message that wakes a Codex
  parent, is not the user's: it gets no reminder and is not logged.
- **BRIEF use.** Tool events record which BRIEFs a session reads and writes ([BRIEF use](#brief-use)).
- **Leaf mode** (`is_subagent`): no BRIEF list, pointers, reminders or offers; BRIEF use is still recorded.
- **Result synthesis.** The orchestration entry makes the parent responsible for the integrated
  result and for keeping the user informed of consequential progress, decisions and blockers.

| event                | decisions         | meaning                                                     |
| -------------------- | ----------------- | ----------------------------------------------------------- |
| `session`            | pass, context     | BRIEF list, notices and offers                              |
| `compact`            | pass, context     | pointers to the BRIEFs the session was using, and offers    |
| `prompt`             | pass, note        | reminder for the model                                      |
| `tool`               | pass, note        | reminder for the model after a tool call                    |

## Context composition

`core/compose.py` builds every model-facing context string once per response; nothing is
appended or shortened afterwards. Text is never clipped: an item is either whole or absent.

- **Capacity.** UTF-8 bytes (`compose.size`), from `context_budget`: `session_bytes` for session
  and compact context and for any response that carries a compaction recovery, `note_bytes` for
  other prompt and tool notes. Both sit below each runtime's known per-output cap (the native
  limits and their evidence are in each runtime doc). Separators count.
- **Selection.** Reserved text always appears: mandatory
  text (the reminder, and any an adapter supplies) and each group's header, trailer and
  worst-case fallback line. Optional items fill the rest by priority
  `recovery > BRIEFs > notices and offers`; an item that does not fit whole is skipped and lower
  priorities still try. A group's entries (BRIEFs) are kept as a contiguous ranked prefix, and
  its fallback line, where it has one, states the omitted count.
- **Overflow.** When the reserved text alone exceeds the capacity, only that is emitted, no
  optional item is selected and one `context_overflow` event records bytes, capacity and the
  omitted count.
- **Commit point.** `policy.evaluate` runs, inside the session-state lock: decide,
  contribute, compose, `respond` (pure; an error raises and saves nothing), then the save commits
  the deadline, together with any state `contribute` changed. Only after the save,
  and only when the native response delivers context, `settle` (external markers such as offer
  files) and the delivery events run. Omitted keyed items stay eligible; an item is consumed
  only when selected in a delivered response. An error or deadline fallback consumes nothing.
  "Delivered" means the response was constructed and the state saved; whether the runtime
  passes it to the model, and whether the model acts on it, is outside this guarantee (see
  [Verification](#verification)). A crash after the save may repeat an item.
- **Configuration.** `context_budget.session_bytes` (9000) and `note_bytes` (2000). The minimums
  are `compose.MIN_SESSION_BYTES` (1500) and `MIN_NOTE_BYTES` (1000). `cli.py config set` and `package --set` reject a lower value; a lower user or environment
  value at load is ignored in favour of the shipped one.
  Every shipped `SKILL.md` stays within 8000 bytes, where Codex truncates skill prompts.

## BRIEF store

`core.briefs` owns a store of Markdown files, one per responsibility, and `cli.py brief` (`core.brief_command`,
which an installed kit or plugin can also run as a script) works with it:

| Command | Effect |
| --- | --- |
| `create TITLE [--project DIR ... \| --general] [--stdin]` | writes a new file and prints its path; `--stdin` supplies the text after the header |
| `find [WORD ...] [--project DIR] [--state open\|concluded] [--page N]` | lists BRIEFs, most recently changed first and 20 to a page: the whole store's or a project's, and with words only those that contain every one |
| `show REF` | prints the current path and the text |
| `rename REF TITLE` | changes the title line |
| `move REF (--project DIR ... \| --general)` | changes the `Project:` lines and the folder |

Files are `paths.brief_dir` (`~/.context-guard/briefs`)`/<project>/brief-<12 hex digits>.md`. `<project>` is the
directory's name and a short digest of its path, so projects of the same name stay apart; work without a project is
in `general/`. A linked git worktree counts as its main checkout (`core.projects`), a submodule as its own project. Git
does not record where the main checkout of `git init --separate-git-dir` is and a bare repository has none, so linked
worktrees of those belong to the git directory, or to the directory holding it when it is named `.git`. Symbolic links
inside the store are neither followed nor written through.

All runtimes share the one store, so work continues in whichever is used next. `cli.py brief` also takes `--home DIR`. The
installed and packaged command always uses its own home, because a permission rule that lets a session run it (as on
Claude Code) allows any arguments.

The filename is the identity. It is generated, unused anywhere in the store, and never changes, so a reference
(`REF`: the filename or any earlier path) still finds the file after a rename or move. Creation opens the file
exclusively and never replaces one. Commands and direct edits can be mixed: a file without the generated name or
header is still found, and `rename` and `move` change only the lines they own. They refuse a file that was saved
while they worked, but editors take no lock, so a save in the instant before the replacement can be lost. An
interrupted `move` is completed by running it again. Commands create the store's
directories for their owner only and tighten existing ones, because the files hold the user's work.

`doctor` reports a store whose mode lets other users in, with
the command that makes it private. It does not read access control lists, which matter only for a `paths.brief_dir`
inside a directory that hands them down.

### At session start

`core.brief_context` lists saved BRIEFs once, when a session starts. In a project it lists only that project's BRIEFs:
those in its folder and those that name it in a `Project:` line. Elsewhere it lists the most recent ones in the whole store,
with the projects they name. Open BRIEFs come first, at most `brief_list.limit` (5), then at most two concluded
ones changed in the last 14 days, each part with the most recently changed first. An entry holds the title, state, date and
projects, the path and the opening paragraph. A header says that these are background records rather than a request to
resume work. There is no list when nothing qualifies or `brief_list.enabled` is false.

The list orients a session, and finding the rest is left to the agent. When BRIEFs are left out, by the limit or by the
context budget, the list ends with how many, and asks the agent to browse all the project's BRIEFs for earlier work
before working on a problem, with the `find` command that lists them. It says "all" because agents otherwise tend to stop
after the first page. The command needs no words, because an agent can recognize the same problem in other words and a
word search cannot. The list does not name the store's folder, because that leads some agents to search its files for
words instead.

### After a compaction

A compacted session does not get the list again. It gets the paths of the BRIEF it last wrote and the one it last read,
with a reminder to reread before relying on them, and nothing when it used none.

### BRIEF use

`core.brief_use` decides which BRIEF a tool call used. A native file tool names its path, and is itself a read or a write. A
shell command, patch or script is searched for generated BRIEF names (`brief-<12 hex digits>`, with or without `.md`), and
each is looked up in the store. A run of the `brief` command also uses the BRIEFs whose paths it prints on a line of their
own, which is how a new one is known; the results of `find` are indented and do not count. A BRIEF whose file changed in
the last ten seconds counts as written, any other as read. How the text uses a name is not analysed, so a mention can count as a
read, or a read as a write: that only changes the label on a pointer. A Markdown file you named yourself is recognised only
through file tools. A call counts as one use: the last BRIEF written, or the last read when none was. The session
remembers its filename, so the pointers after a compaction hold when the file has moved since. A subagent's use is logged
under its own session and leaves the parent's pointers alone.

### Files of earlier versions

BRIEFs replace the handoffs of earlier versions. With the default store, nothing reads, changes or removes
`~/.context-guard/handoffs/`, and no command imports it: delete the directory when you no longer want its files. If you
set `paths.brief_dir` to a directory that holds `handoffs/`, such as `~/.context-guard`, the Markdown files directly in
`handoffs/` count as part of the store: they are listed and found like BRIEFs, and `brief rename` and `brief move` change
the one you name. The settings `handoff_access`,
`handoff_list`, `handoff_refresh` and `paths.handoff_dir` have no effect. A script install or an access command removes
the access that an earlier one added for that directory, unless you edited it. On Codex and Genie, access to a
directory you had chosen with `paths.handoff_dir` looks like an edit: it is kept, and the install asks you to remove it.

## Delegation

context-guard ships no agents, models or permissions of its own. The orchestration entry says when to
delegate; the `delegation` skill says how to brief, coordinate and integrate the work of the runtime's
own agents, whose tools, models and effort levels the runtime's spawn tool describes. No runtime's spawn
tool sets permissions for one agent: an agent works under the parent session's, so a limit stated in a
brief is advisory. A mapping's `runtime_notes` fills the `delegation` skill's final section with the bullets for one
runtime: its setting requirements, how an agent starts, and what happens to a running agent and its
result when the parent's turn ends. Each adapter's `mapping.py` owns them. They state facts and give no
advice on waiting or ending a turn. The text is fixed at install, while settings and hook trust can change
later, so the notes hold whatever those are.

## Persistent guidance

One entry, `content/policy/orchestration.md`, carries the orchestration and continuity guidance. It has no
runtime slots and is delivered only through each runtime's native instructions; hooks inject no static
guidance on any path. The procedure lives in the `delegation` and `brief` skills, and hooks deliver only
dynamic context within `context_budget`: BRIEF lists and pointers, warnings, notices and offers.
Offers are low-priority keyed items that come after BRIEFs and are recorded only when delivered.

| runtime | location |
| --- | --- |
| Claude Code, Grok Build | owned file `rules/context-guard.md` |
| Copilot CLI | owned file `instructions/context-guard.instructions.md` (`applyTo: "**"`) |
| Codex, Genie, OpenCode | second marked block in the global `AGENTS.md`, independent of the engineering block |

- **Script install.** The entry is part of the `orchestration` component's target and follows the install
  engine's rules for owned files and marked blocks ([Install engine](#install-engine)).
- **Plugin.** A plugin cannot carry instructions, so a main session offers once, with the user's
  consent, `adapters/<runtime>/instructions.py install|uninstall [--home] [--profile] [--dry-run]`, run
  through the packaged launcher (`sh "<plugin root>/hooks/context-guard-hook" ...`) and recorded as the helper
  `<runtime>-instructions`. For a profile other than the default the offered command names it with `--profile`,
  so it changes that profile even in a shell without the variable that selected it. The offer is keyed to a
  digest of the entry, so changed text is offered once again. No offer is made while a script install provides
  the entry, the record is unreadable, or the current entry is already in place. Until the user accepts, there is no persistent
  guidance: the hooks do not stand in for it.
- **One owner.** While a script install records the orchestration component for a profile, the helper
  leaves the entry to it and says so. A script install adopts an entry the helper wrote, so
  one entry owns it and removing the script install removes it once. After that, a plugin user
  runs the helper again; the offer was already made, so none is repeated for the same text.
  Uninstalling the helper removes only what it recorded.
- **Conflicts.** An owned file or block the user edited is kept and reported (exit 1); nothing is replaced.
  `doctor` checks the entry of a script install. It lists plugin helpers without checking what they wrote. A
  symlinked `AGENTS.md` is never written through or replaced, because its target may be shared with runtimes the
  user did not select (for example `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` linked to one file), which
  would duplicate the guidance and let one runtime's removal break another's. A link whose target already holds
  the current block is not a conflict: the install does not claim it and uninstall leaves it. Otherwise the
  message names the target and prints the block: the user adds it there, or replaces the link with a file, and
  reruns. An agent does either only with the user's agreement. A file that became a link after the install
  is not written either, and later installs and updates keep the block recorded. While its target holds either
  marker line of the block, uninstall reports a conflict: remove the block from the target or replace the link
  with a file. Once the target holds neither, uninstall drops its record and leaves the link. On Codex and Genie
  an `AGENTS.override.md` in the profile replaces `AGENTS.md`, so an install, and `doctor` for a script install, note that neither block is
  loaded while it exists. A conflict never falls back to a hook.
- **Role agents of an earlier version.** Versions up to 0.6.0 installed role agents, by script or through a
  plugin helper. A script install of the orchestration component and either command of the instructions helper
  remove what the record says context-guard installed there: agent files, their registrations in the Codex and
  Genie `config.toml` and Copilot CLI's per-agent preferences. Edited ones stay as a conflict; agents of
  the user's own are not touched. A registration counts as unedited while it holds only the installed description
  and file path, as written, and the file is unedited too or gone; a file replaced by a symlink counts as edited.
  Comment lines around it stay. While a registration in the same profile's `config.toml` still names an agent file,
  both stay as a conflict: remove both, or, to keep the agent, rename the file and point `config_file` at its new
  name, then rerun. When the file is already gone, remove the registration or point it at another file. An edited
  Copilot CLI preference stays until its entry is removed or renamed. Only a script install or uninstall changes
  registrations, because only script installs wrote them. While a script install still records role agents, the
  helper leaves them to it and exits 1, naming them and the commands that update that install in the same home and
  profile. A plugin session offers the command once while the record holds agents of the retired plugin
  helper, because hooks never change the profile. It does not announce agents that a script install
  records: updating that install removes them.
- **Upgrading a plugin from 0.5.0.** The session hook no longer delivers the policy, and the persistent
  guidance is absent until the user accepts the offer.
- **Rolling a plugin back to 0.5.0 or earlier.** Run the helper with `uninstall` first. Those releases inject
  their policy through the session hook and cannot remove the native entry, so both would load.
- **Rolling a script install back to 0.5.0 or earlier.** For Codex and Genie, first run the current installer's
  `cli.py uninstall --runtime <runtime> --component orchestration`, then install the older version. An older
  installer leaves the block in `AGENTS.md` and drops its record, so its own policy and the block would both load
  and its uninstall would not remove the block. The other runtimes need no extra step.
- **Upgrading Codex or Genie from before 0.5.0.** Older records do not hold the text of the engineering block, so
  one that differs from the current text cannot be told from an edited one. It is kept and reported: remove the
  block by hand and rerun `install`. The 0.5.0 block has the current text and upgrades in place.
- **Claude CoWork** reads no user rules, so it gets the skills and hooks only.
- **Evidence.** Delivery to a runtime's primary and delegated agents and behavioural compliance are
  separate. Each runtime page lists what was observed.

User `CLAUDE.md` and project `AGENTS.md` files are never edited; the engineering component adds a marked
block to the Codex, Genie and OpenCode profile `AGENTS.md` ([Install engine](#install-engine)). Skills (`delegation`,
`brief`, `install-context-guard`) are native files owned through the installation record.
Formats, layout and CoWork limits are in [distribution.md](distribution.md).

### Build identity

`core/build_info.identify(source, declared)` describes what a package or kit install was built
from, as a JSON object without timestamps, so the same source gives the same bytes:

```json
{"version": "0.1.0", "commit": "<40 or 64 hex>", "dirty": false, "provenance": "git"}
```

Provenance is `git` (HEAD of the source's own work tree, with `dirty` over the shipped inputs),
`declared` (`cli.py package --source-revision`, without Git metadata) or `none`; the user-facing
contract is in [distribution.md](distribution.md#versions-and-build-identity).

Each git command has a 1 s timeout; git absence or failure reads as unknown. Every package carries
the identity as `build-info.json` at the plugin root, and the installation record's `kit` section
records the same fields.
`scripts/build_release.py` refuses, before writing any zip, a tree whose `build-info.json` is
missing or unreadable, names another version, has no full commit hash, is not `dirty: false`, or whose
plugins name different commits. Local `cli.py package` still packages dirty trees and records it.
Before attestation and again before publication, `scripts/publish_check.py` reads the identities
back out of every release zip and checks them against the authorized commit, and after upload it
checks the draft's asset digests against the verified files; `scripts/verify_attestations.py`
checks each asset's build provenance attestation. After publication, `scripts/publish_marketplace.py`
pushes the tree `scripts/build_marketplace.py` extracts from the published assets as the next
`marketplace` branch commit and tag. The release procedure is in
[distribution.md](distribution.md#releases).

## Events

`~/.context-guard/state/<runtime>/events.jsonl`, one schema, bounded to `events.max_lines`
(appends fail open):
`{ts, runtime, session, event, tokens, window, reminder?, detail{}}` with `event` in `prompt`,
`note` (a reminder is due; `reminder` is `growth`, `compaction` or `combined`), `note_delivered` (its text was
handed to the model in a native response),
`context_overflow` (bytes, capacity and omitted count when reserved text alone exceeded the
capacity), `brief_read` and `brief_written` (the file's path),
`subagent_spawn` (agent type, model
and effort, each only when the native payload states it),
`subagent_wake` (Codex: outcome `sent`, `skipped` or `failed`, reason, agent, name, matched, for
the idle-root wake after a background subagent finished; session is the root thread).

## Configuration

Precedence, low to high: `content/defaults.json`, `adapters/<rt>/config.json`,
`~/.context-guard/config.json` top level, its `runtimes.<rt>` section, then environment
`CONTEXT_GUARD_<SECTION>_<KEY>`. User and environment values must match the type of the
shipped value; malformed values are ignored, unknown keys kept. A user file that exists but is not a JSON
object (invalid JSON, another JSON type, undecodable bytes) counts as empty. A missing or blank file is absent. The user file is
written by `cli.py config set NAME VALUE`, which rejects a name absent from the
defaults and every adapter config, a
value of the wrong type and a whole section, so a typo fails instead of being silently ignored.

`cli.py config list|get|set|unset` works on dotted names (`context_budget.note_bytes`). `set` and
`unset` edit the user file under its lock: the shared top level, or `runtimes.<runtime>.<name>` with
`--runtime`, which is validated against the defaults and that adapter alone (the shared scope against the
defaults and every adapter). A value is JSON, otherwise a plain string. `unset` removes the key, prunes
the objects it leaves empty, accepts any key present in the file and reports "is not set" with exit 0 when
absent. A user file that is not a JSON object makes both fail with exit 2 and stay untouched. `list` and
`get` need exactly one `--runtime` and print the effective values, as the hooks load them, each with its
origin: `default`, `adapter`, `user`, `user runtimes.<runtime>` or `env <VARIABLE>`
(`get --show-origin` appends it). An invalid user value that the loader ignores never claims the origin.
Precedence is unchanged. `--set` is accepted only by `package`.

`context_budget` (`session_bytes` 9000, `note_bytes` 2000) is the UTF-8 byte capacity of composed
model-facing context; minimums and below-minimum behaviour are in
[Context composition](#context-composition). `reminders.growth_tokens` (150000, at least 1) and
`reminders.compaction_fraction` (0.75) set the [reminders](#policy); a lower `growth_tokens` is rejected or ignored
like a lower budget.

`brief_list.enabled` (default `true`) and `brief_list.limit` (5 open BRIEFs) control the list
[at session start](#at-session-start). `paths.brief_dir` (`~/.context-guard/briefs`) is the store of all runtimes: it is
read from the top level of the user file or `CONTEXT_GUARD_PATHS_BRIEF_DIR`, a value in a `runtimes.<rt>` section is
ignored, and `config set --runtime` refuses it. It is an absolute path or starts with `~/`, so that it never depends on
the working directory: `config set` and `package --set` refuse any other value, and one in the user file or environment
is ignored. When neither is set, a package built with
[`package --set paths.brief_dir=<directory>`](distribution.md) uses that directory, apart from the other runtimes. After changing the setting, move
the files yourself and rerun `install` or the access command, so that the access and the installed skill name the new
directory (Codex and Genie keep the old [sandbox entry](codex.md#brief-access) and ask you to add the new one). A
plugin's skill keeps naming the directory it was packaged with, while its hooks and `brief` command follow the setting:
package the plugin again with `package --set paths.brief_dir=<directory>`.

`brief_access.enabled` (default `true`) opens the store to agents: it is outside the workspace, where sandboxes and
permission modes ask before writing. Approving a tool itself can stay a separate control of the runtime, as on Copilot
CLI. Only the store is opened, so with the default one the rest of `~/.context-guard`, which also holds the kit and hook
code, stays closed. A store you choose is opened with everything in it: do not choose a directory that holds `kit/`. The script install includes the access, and
a plugin session offers `adapters/<rt>/access.py install` once. An install or access command that grants access also creates
the store. With `false`, install adds nothing, no offer is made, and a reinstall or uninstall removes unedited access.

`core/access.py` is the access command of Codex, Genie and Claude Code: its arguments, the order of the change, the
report, the exit codes and the offer marker. Each adapter's `access.py` supplies the grant and the profile. Copilot's
takes a workspace and has its own command line. `core/writable_roots.py` owns the `config.toml` edit that Codex and
Genie share, for the script install and the command, and when the edit is offered. `core/offers.py` makes a plugin's
one-time offers at session start and records those that were delivered.

| runtime | access |
| --- | --- |
| Claude Code | allow rules in `settings.json`: `Edit` and `Read` on the store, and `Bash` for the exact `brief` command ([claude-code.md](claude-code.md#brief-access)) |
| Codex, Genie | the store in `[sandbox_workspace_write].writable_roots` of `config.toml` ([codex.md](codex.md#brief-access), [genie.md](genie.md#brief-access)) |
| Copilot CLI | per workspace, only through `adapters/copilot/access.py install --home <home> --workspace <dir>`; neither the install nor a session offers it ([copilot.md](copilot.md#brief-access)) |
| OpenCode | none to configure: the plugin allows BRIEF files and the exact `brief` command when OpenCode would ask ([opencode.md](opencode.md#brief-access)) |
| Grok Build | none to configure: its approval mode decides writes, and the default mode asks ([grok.md](grok.md#brief-writes)) |

Hooks delete session state files in `paths.state_dir/<runtime>/` untouched for
`paths.prune_days` (30) days; each state file's lock goes with its json, and an orphaned lock
of the same age goes too.

Hooks resolve their home once in `main()` (`config.resolve_home`):
`CONTEXT_GUARD_HOME`, else the home of the installed kit they run from
(`<home>/.context-guard/kit`), else the user's home. A kit installed with `--home` into a
sandbox therefore keeps its state, events and BRIEFs there even when the runtime runs with
the real `HOME`; a source checkout or plugin package uses `CONTEXT_GUARD_HOME` or the user's home.
An installed kit whose `CONTEXT_GUARD_HOME` names a different home passes without touching
state or events (`config.foreign_home`): the runtime fires every registered kit, so a sandbox
run would otherwise also get duplicate events from the user's own installation.

## Install engine

`core/install.py` plans, then applies; adapters only describe their `InstallSpec`.

### Installation record

`~/.context-guard/installation.json` (`core/installation.py`) records everything context-guard
installed into a home, in three sections:

- `kit`: the shared kit, with its `source` checkout, build identity (see
  [Build identity](#build-identity)) and `installed_at`.
- `targets`: script installs. A target is identified by `(runtime, profile, component)`, where `profile` is
  the absolute, resolved runtime configuration directory the adapter's `profile_dir` selects from
  the environment (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GENIE_HOME`, `COPILOT_HOME`, `GROK_HOME`,
  `OPENCODE_CONFIG_DIR`, `XDG_CONFIG_HOME` or the default) and its `component` (`orchestration` or `engineering`). Each component of a profile is
  its own target, with its own ownership.
- `helpers`: plugin helper integrations run through the plugin launcher (persistent guidance,
  BRIEF access). A helper is identified by
  `(name, runtime, profile, workspace)`; `workspace` is null for profile-wide helpers.

Every entry, and the kit section, records its ownership: `files` (owned path to the sha256 of what
was written), `merges` (per shared JSON file: whether the install created it, its list `grants` and, for a
merge of an earlier version, the entries it wrote in a shared object), `edits` (per shared text file: whether the install created it) and `dirs` (directories it
created, pruned when empty on removal). A missing file means nothing is installed; the file is
deleted once it holds no kit, target or helper. BRIEFs, telemetry state and offer markers are
shared by every target and are not part of the record.

Mutating commands (`install`, `uninstall`, `update --apply` and every plugin helper) read the
record strictly under the home's directory lock: an unreadable or invalid record makes them exit 2
with a message naming the file, and they write nothing to it. `doctor` and `status` refuse the same
way. Hooks read it leniently and fail open: an unreadable record suppresses setup offers, kit
notices and auto update.

### Home and profile identity

Every command that uses the record (`install`, `uninstall`, `update`, `doctor`, `status` and the plugin
helpers) first identifies the installation, in `install.locate`. A preview and a real run make the same check.

One home can be named by several paths: through a symlink, as `/tmp` and `/private/tmp`, with `..`, or in another
letter case where the file system ignores case. They are one installation when they lead to the same directory on
disk. Owned files, hook commands and grants keep the spelling they were written with, so a command
uses the home as spelled in the kit's recorded paths, whichever spelling `--home` gives. The first install
decides it.

Two states are not matched across spellings:

- Without a kit, as when only plugin helpers ran, no home spelling is recorded. A Codex or Genie BRIEF access edit
  written under another spelling is indistinguishable from one the user edited, so it is left alone and uninstall
  reports it and exits 1. A helper run in another letter case does not find the recorded profile and changes nothing.
  Uninstall with the spelling used to install. If a kit was installed later under another spelling, its spelling is
  used instead: remove the reported edit from `config.toml` by hand, then uninstall again.
- Version 0.6.0 could install runtimes into one home under different spellings. This is unsupported: the kit's spelling
  is used for all of them, so an upgrade or uninstall can leave the old hook commands of the others behind.

A command exits 2, names the path and changes nothing when:

- `~/.context-guard` or the selected profile is behind a symlink that leads nowhere;
- a profile in the record is reached through a symlink. Recorded profiles are resolved paths, so the symlink appeared
  after the install and may lead to another installation. Put the original directory back in place of the link; if it
  was deleted, remove the link, then uninstall. To move a profile behind a link, uninstall, create the link, then
  install;
- the kit was recorded under a path that does not lead to this home. If the home moved, move it back, uninstall, move
  it again, then install; a link from the old path is not enough, because recorded profiles would be behind it. If
  `~/.context-guard` was replaced by a link to another installation's, put the original directory back.

Do not delete the record or the kit by hand in these states: uninstall needs them, and through a link they may belong
to another installation.

A profile or `~/.context-guard` that already was a link to an existing directory when context-guard was installed is
followed.

### Components and targets

There are two components. `orchestration` is hooks, the orchestration entry, skills and BRIEF access.
`engineering` is the engineering foundations: the kit's `content/engineering/` files and one
native instruction entry that references them by absolute path and tells agents to read the
applicable ones in full (`content/policy/engineering.md`, rendered by `core/render.py`). It adds no
hooks or state, and grants read access only where a runtime denies reading the kit
without one. The component also installs four on-demand skills, `investigation`, `design`,
`verification` and `review`. Their single source is `content/engineering/skills/<name>/SKILL.md`,
not `content/skills/`, which ships with orchestration and every plugin package. The entry's
`Capability guidance` section tells agents when they help. `render.engineering_skills` lays them out
verbatim at `<profile>/skills/<name>/SKILL.md`, the native user skills directory of every runtime, and
each adapter's `engineering_spec` adds them as owned files, so update, retirement, doctor and
uninstall follow the same rules as other owned files, including a skill of the user's own with the same
name ([Owned files: conflicts and recovery](#owned-files-conflicts-and-recovery)). How each runtime lists and
invokes them is in the [feature registry](feature-registry.md#engineering-skill-discovery-and-invocation). Plugin packages vendor `content/` as
source and do not deliver the engineering component. Each runtime's adapter builds the entry in `engineering_spec(kit,
profile)`:

| runtime | engineering entry |
| --- | --- |
| Claude Code | owned file `rules/context-guard-engineering.md`, plus the grant `Read(//<kit>/content/engineering/**)` in `settings.json` |
| Grok Build | owned file `rules/context-guard-engineering.md` |
| Copilot CLI | owned file `instructions/context-guard-engineering.instructions.md` (`applyTo: "**"`) |
| Codex, Genie, OpenCode | marked block in the global `AGENTS.md`, appended after a blank line and removed with it |

`install --runtime <rt> [--component ...]` installs the requested components (all by default)
into the profile the environment selects for each runtime; every (runtime, profile, component)
gets its own target and plan, and resources a target records but no longer renders are retired.
Targets of one command can change the same file (both Claude Code components write `settings.json`),
so install and uninstall plan each target against the record and files the previous targets left,
just before applying it; the plans printed first describe each target against the starting state.
A file edited in between becomes a conflict of the fresh plan, which is reported and sets the exit
code, and the kit stays while any target remains recorded.
`uninstall --runtime <rt> [--component ...]` removes the targets of the given components (all by
default) from the selected profile. A directory context-guard created is recorded by every target
with a path in it, so the last of them to go prunes it once empty. Removing the last target removes
the kit. A shared text file whose edit must not follow symlinks (the `AGENTS.md` block) is never
written when it is a symlink; [Persistent guidance](#persistent-guidance) says when that is a conflict
at install and at uninstall. A target that would own nothing because every part conflicted is not recorded. Install and update bring an unedited managed block to its current rendering;
install, update and uninstall keep an edited one as a conflict.
`doctor` and `status` report the kit and every recorded target of the selected runtimes in every
profile, and list helpers as managed by their plugin. Updating reinstalls every recorded target
with its recorded profile and component ([distribution.md](distribution.md#updating-script-installs-from-a-published-release)).

### Plan, conflicts and apply

1. **Plan** compares the rendered spec with disk and the record: create, update, remove,
   JSON merges (unrelated hooks and settings preserved), list grants and text edits.
   `core/hookfile.py` holds the hook command (`shlex`-joined python, script, event), hook
   ownership (the kit's hook script is one token of the command, so a wrapper or `hooks.py.bak` is
   not ours) and the grouped `{"hooks": {event: [{matcher?, hooks: [...]}]}}` merge used by Codex,
   Genie and Claude Code. A hook event that is not a list is a conflict; user groups and events are
   kept even when empty, and only what removing our handlers emptied goes.
2. **Conflicts.** An owned file whose hash differs from the record (user edited) is reported and
   kept, as is an unrecorded file that differs from the rendering; an unrecorded file identical to
   the rendering is adopted. An owned file path that is a symlink (dangling or not) is never
   written or removed through the link: it is a conflict too. So is any file, shared or owned, reached through a
   symlink that leads out of both the home and the runtime profile, or nowhere: nothing is written, created or
   removed through it, because what it leads to may belong to another install and what a dangling link stood for
   is unknown. (The `AGENTS.md` block is never written through any link, as above.) The conflict names the link and its target; the user removes the link or replaces it with a file or
   directory, then reruns. A link that stays inside is followed; for links at `~/.context-guard` and the profile themselves, see
   [Home and profile identity](#home-and-profile-identity). When `~/.context-guard/kit` or its venv is behind such a link, the script install or uninstall changes
   nothing and exits 2. Conflicts are never overridden: the
   user edits or removes the path, then reruns. Nothing is backed up, because the only user
   files an install rewrites are shared JSON and text files, and the merges and marked sections it
   rewrites in them are installer-owned. A file another record entry owns is left to
   that entry. When two profiles reach one file through symlinked directories, both entries record it and
   the last one removed deletes it, so removing one install never deletes a file another still needs. Writing it
   through one entry updates the recorded hash in every entry that owns it. JSON merges leave
   a file that already holds exactly our entries untouched, so user hooks added after ours keep
   their place. **Notes.** A text edit may leave out a part it cannot apply safely and say so
   through `TextEdit.notice`; the plan prints it as `[<rt>] note: <path>: <message>`, which is not
   a conflict and does not change the exit code.
3. **Grants** are single elements an install adds to a user-owned JSON list (Claude Code's
   BRIEF allow rules, Copilot CLI's `allowed_directories`, Claude Code's engineering read rule). Each recorded grant states whether this entry added the element; an
   element that was already present is recorded as not added and is never removed. Uninstall
   removes only the elements an entry added, plus the containers it created once they are empty.
   Uninstall and reinstall retire the recorded value even after configuration changed. When
   another live entry wants the same element, ownership passes to it instead and the element
   stays, together with the fact that the passing entry created the file, so the last owner removes
   a file context-guard created once reversing empties it. Ownership passes only with an applied
   change of a present element. When an entry's removal leaves a list or file because another entry
   changed it too, the containers and the file that entry created pass to that other entry, so the
   last entry to go removes them. Default keys a merge added are removed only while they still hold
   the default value.
4. **Apply** first records ownership of new merges, grants, edits, not yet existing owned files
   and created parent directories in the record (claim before apply). It writes each file to a
   temporary file beside it and renames it into place (a shared file through a symlink to its
   target, keeping the existing mode), so a hook importing a kit module during an install reads the old or the new
   file, never a partial one; files whose content would not change are not rewritten, and a
   rewritten JSON file keeps CRLF line endings. Owned files are removed
   after the shared files are changed, so an interruption leaves none of the changed settings naming a removed file. It then
   writes the entry once, atomically, the same way. **Dry run** prints the plan and writes nothing,
   the record included.
5. **Retirement** removes what the entry recorded and the current version no longer renders: files,
   directories that become empty, grants, and entries of a shared JSON object that the adapter declares
   as `InstallSpec.retired` with the recorded value. An entry edited since is a conflict: it and its record stay. So
   is a container on the way to the entries that is no longer an object: restoring or removing it lets the next run
   finish. A file that
   `InstallSpec.kept` names, because a shared file will still refer to it, is a conflict here and on uninstall: it
   and its record stay until the user removes the reference. A recorded change to
   a JSON file that the adapter neither renders nor declares is a conflict: the file and its record stay.
6. **Uninstall** reverses the entry: owned files are removed unless edited, merges and grants are
   unmerged semantically (the reversed object is written; a file the install created is removed
   when reversing empties it, but one the user has since replaced with a symlink is emptied through the link) and text edits revert exactly, including a missing final newline in
   `config.toml`. Conflicted parts stay in the entry for a later run. The uninstall also retires
   the operational resources only the removed install needed ([Resource retirement](#resource-retirement)).
7. **Doctor** re-renders, diffs against disk, checks hook commands and the interpreter.

**Atomicity and recovery.** Each file and the record are replaced atomically, but an install,
update or uninstall is not a transaction across files. Because ownership is claimed before
anything changes, an interrupted operation leaves every change it made revocable, and rerunning
the same command converges without losing ownership or removing user content. A replaced owned
file keeps its old digest in the record until the final write, so after an interrupted update it
reads as edited: `uninstall` then reports a conflict and names the recovery (rerun `install` or
`update --apply` to complete the interrupted operation, or remove the kept file by hand).

### Owned files: conflicts and recovery

An owned file, such as a skill, is managed while its content matches what context-guard last wrote. Every
outcome below is per file: a conflict makes `install` or `uninstall` exit 1, and the rest of the command proceeds.

| state of the path | `install` and update | `uninstall` | to resolve |
| --- | --- | --- | --- |
| managed, unedited | rewritten to the current text; restored if missing | removed | nothing |
| managed, then edited by you | kept, conflict | kept, conflict | To discard the edit, delete the file. To keep it, move it to a skill directory with another name. Rerun the command. |
| your own file, different content | kept, conflict, never recorded | not touched | To get the shipped file, rename yours, then rerun `install`. To keep yours under that name, see below. |
| your own file, identical content | adopted: managed from then on | removed | Before uninstalling, keep a copy under another name if you want one. |
| a symlink at the file itself | kept, conflict | kept if recorded, conflict | Replace or remove the link, then rerun. |
| below a directory symlink that leads out of the home and the profile, or nowhere | kept, conflict | kept if recorded, conflict | Replace or remove the link the message names, then rerun. |

To rename a skill, change both its directory and the `name` in its frontmatter so that they agree. For example, when the conflict names `~/.claude/skills/review/SKILL.md`:

```sh
mv ~/.claude/skills/review ~/.claude/skills/my-review   # then set `name: my-review` in its SKILL.md
uv run --python 3.14 python cli.py install --runtime claude --component engineering
uv run --python 3.14 python cli.py doctor --runtime claude
```

There is no option to overwrite a conflicting file or to leave out one skill. Keeping your own skill under
a shipped name is safe, but `install` and `doctor` keep reporting it and exit 1, and `update --apply` to a
release writes nothing for any target until it is resolved
([distribution.md](distribution.md#updating-script-installs-from-a-published-release)). Only the paths context-guard installs are
checked: a skill with the same name in a project or another skills directory is not reported.
[#64](https://github.com/SyntaxisDev/context-guard/issues/64) tracks these limits.

### Resource retirement

An uninstall plans these removals as ordinary changes, so dry runs list them:

- **Session state.** When the run removes the runtime's last orchestration, in every profile, and no plugin helper of the
  runtime is recorded, the files context-guard wrote in `paths.state_dir/<runtime>/` go: session files, the event log and
  what the adapter declares in `state_files`, each recognised by name. Every other file stays, such as a BRIEF store
  placed there. Offer markers (`state/offers/`) are never removed. A plugin used without a recorded helper is
  invisible to the record: its state is removed with the last script target and recreated on demand.
- **BRIEF store.** BRIEFs are never removed. The configured store goes when it is empty, with the last orchestration
  target of the home and only when no plugin helper is recorded.
- **Kit residue.** Removing the kit entry also removes `kit-update.log`, its lock and the
  `release-sources/` update staging directory.

`config.json` and its lock are never removed. A state directory or store that really lies outside `~/.context-guard`, with
links followed, is a place you chose, and stays.

### Kit

One shared copy at `~/.context-guard/kit` (`core/`, `content/`, `adapters/`, `cli.py`) with
`kit/.venv` created from `uv python find ">=3.14"` (or a `python3` >= 3.14). Hook command:
`<kit>/.venv/bin/python <kit>/adapters/<rt>/hooks.py <event>`.

The kit is retained while any script target remains; helpers never retain it. Removing the last
script target removes the kit files, the venv, bytecode caches, the update log and its lock, the
`release-sources/` update staging directory and the `kit` section, and keeps `config.json`,
BRIEFs, `plugins/` and helper entries. Script installs run hooks from the kit; plugin helpers belong to an externally managed
plugin, which `install` and `uninstall` never change.

On the `session` event (not `compact`), unless `kit_check.enabled` is false,
`policy.session_context` adds one line when `git rev-parse HEAD` (1 s timeout) in the recorded
`source` differs from the recorded commit; a missing source, commit or git failure adds nothing.
The line names the update command for this home: `<kit python> <source>/cli.py update --apply
--home <home>`. With `kit_check.auto_update` (default false) and at least one recorded script
target, the hook instead spawns that command in its own session without waiting, writes its output
to `~/.context-guard/kit-update.log`, and says the update starts in the next session. It runs
like any install, so edited files are skipped and listed in that log. A log younger than 10
minutes means an update is running or just failed; the hook then shows the manual notice instead.
The age check and touching the log happen under one lock (`kit-update.log.lock`), so sessions
starting together launch one update. `status` prints source, commit and `clean`/`dirty`/`unknown`,
`doctor` reports the stale kit. The CoWork plugin package is not checked; repackage and re-upload
it.

Hook trust is never written; each runtime reviews new hooks itself. Exit codes: 0 ok,
1 conflicts, doctor problems or nothing installed (doctor), 2 the command could not run.

## Failure contracts

- Missing, unreadable or changed telemetry, bad payloads, config errors and any unexpected
  exception at the hook boundary: **fail open** (pass, one stderr line for the unexpected case).
- Every hook finishes within `deadline.HOOK_WORK_SECONDS` (4 s) and passes on overrun.
- Installers preserve user files, dry runs write nothing, and trust is the runtime's call.

## Verification

Run `uv run --python 3.14 python -m unittest discover -s tests -t .`; it discovers the shared
tests and every `adapters/<runtime>/tests` suite. Installer checks use `--home` with a
temporary directory and unset the runtimes' directory variables, which `--home` does not override; they never use a live
home. Fixture tests prove contracts; hook execution inside a real runtime needs a live smoke run, `scripts/sandbox_smoke.sh`, which uses the real logins and sandboxes only the hook
and config wiring. Each runtime doc ends with an Unverified list of facts not yet observed.

The offline suite proves response construction: every composed response stays within its
declared capacity (or is a logged mandatory-only overflow), entries are
whole, fallbacks are accurate and once-only state follows the commit point. It does not prove
that a runtime delivers the response to the model or that the model follows it. Native limits
are recorded per runtime version from live mock-endpoint runs, source and docs. Open
cross-runtime questions:

- Skill activation: the orchestration entry names the `delegation` skill, but whether
  each runtime's model reads a named skill when instructed has not been measured.
- Native delivery of the persistent entry to a model is observed on Claude Code, Codex, Copilot CLI and OpenCode and
  not yet on Genie and Grok Build; each runtime page has the evidence. Whether models follow the entry has
  not been measured on any runtime.

Diagnostic event appends are best effort and never wait for another event-log writer.
Contention drops those diagnostic records so a committed hook response can still reach
the runtime within its deadline; session-state transactions remain serialized.

JSON permission retirement validates present containers before changing ownership.
Malformed settings keep their bytes and their installation record entries for a repair-and-retry uninstall;
missing containers remain explicit user removals.
