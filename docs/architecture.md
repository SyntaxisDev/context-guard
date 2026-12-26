# Architecture

context-guard warns about growing chat context, keeps task handoffs, and routes work to
role-based subagents. One runtime-neutral core and one content source serve Grok Build, Codex,
Genie, Claude Code and GitHub Copilot CLI through thin adapters.

```text
content/   policy, roles.json + role bodies, skills, defaults.json   (what users receive)
           engineering/ principles, project foundations, skills/      (installed by the engineering component)
core/      config, observation, policy, compose, handoffs, state, events,     (runtime-neutral logic)
           render, install, install_spec, instructions, kit, package, deadline, processes, runner/
adapters/<runtime>/  hooks.py, mapping.py, config.json, runner.py, tests/
           (extras: codex rollout.py, tools.py; claude transcript.py, plugin.py)
cli.py     install | uninstall | doctor | status | package
```

![context-guard architecture](architecture.svg)

Data flows `content -> core.render -> adapter mapping -> native files`, and
`native hook payload -> adapter observe -> core.policy -> Decision -> adapter respond`.
Python is 3.14+, standard library only. `core/` never imports an adapter and never names a
runtime home; every home and path is passed in. An adapter never reads another runtime's home.

A runtime whose hooks cannot feed the policy, currently Grok Build, has no `hooks.py`: its adapter is a
declaration, a mapping and a config, and it installs only native files ([grok.md](grok.md)).

Every feature has a declared disposition in every registered adapter. Where a runtime has no native mechanism,
its adapter supplies the closest equivalent, or `docs/<runtime>.md` states the gap and why.
Shared guidance text holds for every runtime; runtime-specific wording comes from mapping placeholders.

## Adapter contract

No dispatcher superclass. Each adapter supplies functions; `mapping` and `config.json` are the only pieces
an adapter without hooks has:

| piece                                                            | responsibility                                                                                                                             |
| ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `observe(payload) -> Observation`                                | native payload to `Observation` (tokens, window, model, `is_subagent`, `compacted`, cwd, prompt, `ToolUse`). `ValueError` means fail open. |
| `respond(decision) -> payload`                                   | `Decision` to the runtime's response shape; any error means pass.                                                                          |
| `mapping.runtime_mapping`/render                                 | tier profiles, override syntax, native permissions, parent-resume capability, skills dir.                                            |
| `mapping.install_spec(home, kit, python, config) -> InstallSpec` | kit-owned files, JSON merges (hook events and matchers, `deadline.HOOK_TIMEOUT_SECONDS`), text edits, kit signatures.                      |
| `config.json`                                                    | tiers plus runtime-specific telemetry and hook settings.                                                                                   |
| `runner.py`                                                      | provider for the optional runner.                                                                                                          |
| `contribute(obs, state) -> Contribution`                         | optional adapter context for the composer: mandatory text, keyed items, `mark`, `settle`. Read only on the state.                  |
| `hold(decision, state) -> None`                                  | optional state-only callback after composition; it cannot change the composed decision.                                                    |

Hook flow, all inside `deadline.run_within(..., pass)`: read stdin, load config, `observe`,
`policy.evaluate` (the commit point, see [Context composition](#context-composition)), `respond`. Saving the session state commits the deadline: the save happens
only while at least `deadline.COMMIT_RESERVE_SECONDS` remain, and afterwards the deadline no
longer interrupts, so the response matching the saved state is the one printed. Each adapter
`main()` is the process boundary: any other exception prints the native pass response and one
stderr line. Adapters persist their own data under `state.adapter` / `state.learned_window`.

## Policy

Tiers are `note`, `firm`, `block`: each fires at `min(fraction * window, cap)`
(defaults 0.55/150k, 0.75/200k, 0.92/260k). When the window is unknown only the caps apply;
unknown tokens fail open.

- **Once per tier.** State records the highest tier fired; a jump fires only the highest.
- **Block** happens only on prompt events. The message states tokens and limit. An identical
  (stripped) resend passes, is logged as `resend`, and is followed by silence until a higher tier.
  Session state keeps a sha256 of the blocked prompt, never prompt text; no prompt text reaches
  the handoff path or hook messages. A prompt a host injects to hand back a subagent's report
  (`[Subagent hand-back]`, `<task-notification>`) is never blocked, since nobody resends it; the
  block tier fires as firm instead, as for tool calls.
- **Re-arm.** Compaction (`compacted` or the `compact` event), or live context back under the
  note threshold, resets fired tiers. A zero token reading is unknown telemetry and never re-arms.
- **Pass-through prompts.** `[context-guard]` prompts pass silently; handoff requests
  (a prompt starting with `handoff`, "write/save/update a handoff", "wrap up", "start a new
  chat") pass and log `handoff_requested`. A prompt that only mentions handoffs is an ordinary
  prompt and still gets tier warnings.
- **Handoff writes.** Any write into the handoff store, requested or not, credits the session:
  it records the turn and the current tokens as the last handoff, adopts that file as the
  session's handoff path and acknowledges a pending request. Writes are Codex and Genie `apply_patch` and shell or code-mode commands, and Claude `Write`/`Edit`/`MultiEdit`/
  `NotebookEdit` and `Bash`; a shell command writes when the handoff is a `>` or `>>` target,
  any `tee` operand (options such as `-a` allowed), or the destination (last operand) of `cp`,
  `mv` or `install`; a write wins over a read in the same command. Notes ask for the write in the same turn and forbid claiming an update not written.
- **Stop refresh.** At or above the note threshold, at most once per turn and never in a turn
  that wrote the handoff. A turn whose note or handoff request got no write is refreshed at
  once, saying the handoff was not written this turn and naming the saved path or first-save
  pattern (`source: unwritten`). Otherwise the stop hook asks for an update when tokens grew by `refresh_tokens`
  since the last write or refresh request and `min_seconds` passed since that request
  (`source: refresh`), so an ignored refresh is not repeated without growth.
- **Leaf mode** (`is_subagent`): no handoff list, notes or refresh. Once at the
  subagent's budget one advisory note (never a block): checkpoint to the progress file (done, left, processes
  started); with nothing produced yet (no edit, no finding) keep working, otherwise report
  what is done and what is left, say explicitly if the remainder cannot be split, then stop
  unless finishing is a few steps away. The budget is the role's optional `budget_tokens` in `roles.json` when the adapter
  knows the role (`Observation.role`: the native `agent_type`), else `subagent_budget.tokens` (80k). The `delegation` skill tells the parent
  how to continue: re-spawn from the summary, step up a tier or variant, split, or finish it,
  and to treat budget stops and crashes as internal (never surfaced to the user, never a reason
  for a new chat). Before re-spawning a dead subagent the parent lists what it left running or
  locked and names it do-not-touch in the new brief. Role bodies ask every subagent to list
  external side effects first in its progress file.
- **Result synthesis.** The orchestration entry makes the parent responsible for the integrated
  result and for keeping the user informed of consequential progress, decisions and blockers.

| event                | decisions         | meaning                                                     |
| -------------------- | ----------------- | ----------------------------------------------------------- |
| `session`, `compact` | pass, context     | handoff list, pending reports, notices and offers           |
| `prompt`             | pass, note, block | note for the model; block stops the prompt                  |
| `tool`               | pass, note        | context after a tool call (notes up to `firm`, leaf budget) |
| `stop`               | pass, context     | bookkeeping follow-up                                       |

## Context composition

`core/compose.py` builds every model-facing context string once per response; nothing is
appended or shortened afterwards. Text is never clipped: an item is either whole or absent.

- **Capacity.** UTF-8 bytes (`compose.size`), from `context_budget`: `session_bytes` for session
  and compact context and for any response that carries a compaction recovery, `note_bytes` for
  other prompt and tool notes. Both sit below each runtime's known per-output cap (the native
  limits and their evidence are in each runtime doc). Separators count.
- **Selection.** Reserved text always appears: mandatory
  text (the tier or refresh note, routing labels, an adapter recovery header) and each
  group's header, trailer and worst-case fallback line. Optional items fill the rest by priority
  `pending > recovery > handoff > notices and offers`; an item that does not fit whole is
  skipped and lower priorities still try. A group's entries (reports, handoffs) are kept as a
  contiguous ranked prefix and the fallback line states the omitted count.
- **Overflow.** When the reserved text alone exceeds the capacity, only that is emitted, no
  optional item is selected and one `context_overflow` event records bytes, capacity and the
  omitted count.
- **Pending reports.** Session and compact context and prompt-time runner routing
  (`runner.reports`, budgeted by `note_bytes`) share one group of runner reports for the exact resolved workspace with a final status (done, failed, timed out). Its
  fallback line names the directory, the exact workspace and the final-status rule so the agent
  can list the omitted ones itself. Delivery never consumes or edits a report; the agent merges
  and deletes only the exact reports it consumed.
- **Commit point.** `policy.evaluate` runs, inside the session-state lock: decide, route,
  contribute, compose, `hold`, `respond` (pure; an error raises and saves nothing), `mark`
  (in-state markers of selected items), then the save commits the deadline. Only after the save,
  and only when the native response delivers context, `settle` (external markers such as offer
  files) and the delivery events run. Omitted keyed items stay eligible; an item is consumed
  only when selected in a delivered response. A pass or deadline fallback consumes nothing.
  "Delivered" means the response was constructed and the state saved; whether the runtime
  passes it to the model, and whether the model acts on it, is outside this guarantee (see
  [Verification](#verification)). A crash after the save may repeat an item.
- **Configuration.** `context_budget.session_bytes` (9000) and `note_bytes` (2000). The minimums
  are `compose.MIN_SESSION_BYTES` (1500) and `MIN_NOTE_BYTES` (1000). `cli.py config set` and `package --set` reject a lower value; a lower user or environment
  value at load is ignored in favour of the shipped one.
  Every shipped `SKILL.md` stays within 8000 bytes, where Codex truncates skill prompts.

## Handoffs

`core.handoffs.listing_group` ranks and never filters by relevance: entries whose `Workspace:` or
optional `Project:` header matches the session first, with the likely match marked `(likely match)`, duplicates removed (path and identity),
`Status: done` hidden, `handoff_list.limit` (5) candidates, each with a complete path and a
display title bounded to 80 characters (shortened with `…`), then "N more in <dir>; search by
keyword" for entries the capacity omits. Outside a git project, home or scratch directories a single pointer line replaces
the list. Writes and reads inside the store are detected from tool events.

**Naming.** Files live flat in `~/.context-guard/handoffs/` as `<task-slug>-<suffix>.md`. The suffix
is the first 16 hex digits of the sha256 of the runtime name and session id. Until a file exists,
the session's provisional path is the neutral `task-<suffix>.md`, derived from that identity alone,
and note, firm and refresh messages present the pattern `<dir>/<task-slug>-<suffix>.md` with the
first-save rule shared with the handoff policy and skill: the model chooses a 3–6-word lowercase
slug describing the task, never copied from the opening prompt, keeps the directory and the
exact suffix, and falls back to `task-<suffix>.md` when the subject is unclear. Once saved, messages
name the saved path and ask to keep it. `saved_task_path` adopts the single regular file carrying
the session's suffix whatever its slug, so a semantic first save is found by suffix and listed once;
with two or more such files, the requested path is kept. A written store file becomes the session's
handoff path while it exists; a remembered path with no file falls back to the provisional one.
Pending runner reports resolve their optional `handoff` target through `saved_task_path`.

**Project.** A handoff may carry `Project: <absolute path or name>` next to `Workspace:`. Ranking
treats a matching project like the same workspace; without the header ranking uses `Workspace:`
alone. An absolute path matches a session whose project root or working directory equals it or is
inside it. A bare name (no `/`) matches only the final component of the session's git project root,
so a worktree whose directory has another name does not match it, and two checkouts with the same
folder name both do; use an absolute path to tell them apart. Relative and `~` paths, substrings and
other paths sharing a basename never match. Pending report lookup stays keyed by exact workspace.

## Roles, capabilities, tiers

`content/roles/roles.json` declares per role `shell, write, network, mcp, git_push`,
`default_tier`, `allowed_tiers` and an optional `budget_tokens` (reviewer and investigator
120k, implementer 150k, scout and runner 60k), plus optional `variants`
(`name, role, tier, context`).

| role         | shell | write | network | mcp | git_push | default  | allowed               |
| ------------ | ----- | ----- | ------- | --- | -------- | -------- | --------------------- |
| scout        | no    | no    | no      | no  | no       | cheap    | cheap                 |
| investigator | yes   | no    | yes     | yes | no       | standard | cheap, standard, deep |
| reviewer     | yes   | no    | yes     | no  | no       | deep     | standard, deep        |
| implementer  | yes   | yes   | no      | yes | no       | standard | standard, deep        |
| runner       | yes   | yes   | yes     | yes | yes      | cheap    | cheap, standard       |

A role says what a subagent may do; a tier (`cheap|standard|deep`) says what it runs on.
Adapter `config.json` maps tiers to native model profiles. The `delegation` skill holds the role
table (capabilities, advisory limits and each role's default-tier model), per-spawn override
syntax, delivery rules, briefs, decomposition and recovery; the orchestrator prefers role
defaults and splits bounded work before stepping up. The handoff procedure lives in the
`handoff` skill; context-check and pending-report procedures arrive in their respective hook notes. `write: false` roles may write
evidence only under `/tmp`. Capabilities map to native permissions only where the runtime
can enforce them (see each runtime doc); the rest is stated in the agent text, and the role
table has a column of the limits this runtime does not enforce (the adapter's
`enforced_limits`), so it never claims enforcement that does not exist.

The mapping also declares `parent_resume`: `native` when the runtime starts a new parent turn
after background completion, `adapter` when context-guard supplies that wake, and `none` when
neither can. Shared rendering uses only this capability. With `native` or `adapter`, the parent
may end its turn and handle each result in a new turn. With `none`, required delegated work keeps
the parent active through one long event wait; only fire-and-forget work may outlive the turn,
with delayed delivery stated explicitly.

## Persistent guidance

One entry, `content/policy/orchestration.md`, carries the orchestration and continuity guidance. It has no
runtime slots and is delivered only through each runtime's native instructions; hooks inject no static
guidance on any path. The procedure lives in the `delegation` and `handoff` skills, and hooks deliver only
dynamic context within `context_budget`: ranked handoffs, pending reports, warnings, notices and offers.
Offers are low-priority keyed items that come after handoffs and are recorded only when delivered.

| runtime | location |
| --- | --- |
| Claude Code, Grok Build | owned file `rules/context-guard.md` |
| Copilot CLI | owned file `instructions/context-guard.instructions.md` (`applyTo: "**"`) |
| Codex, Genie | second marked block in the global `AGENTS.md`, independent of the engineering block |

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
  reruns. An agent does either only with the user's agreement. On Codex and Genie an `AGENTS.override.md` in the
  profile replaces `AGENTS.md`, so an install, and `doctor` for a script install, note that neither block is
  loaded while it exists. A conflict never falls back to a hook.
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
- **Claude CoWork** reads no user rules, so it gets the skills, agents and hooks only.
- **Evidence.** Delivery to a runtime's primary and delegated agents and behavioural compliance are
  separate. Each runtime page lists what was observed.

User `CLAUDE.md` and project `AGENTS.md` files are never edited; the engineering component adds a marked
block to the Codex and Genie profile `AGENTS.md` ([Install engine](#install-engine)). Skills (`delegation`,
`handoff`, `install-context-guard`) and agents are native files owned through the installation record.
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
`{ts, runtime, session, event, tokens, window, tier?, detail{}}` with `event` in `prompt`,
`note`, `note_delivered` (a note's text was handed to the model in a native response), `block`, `resend`,
`context_overflow` (bytes, capacity and omitted count when reserved text alone exceeded the
capacity), `handoff_requested` (source `user`, `refresh` or `unwritten`), `handoff_written`, `handoff_read`,
`subagent_spawn` (role, tier, model,
effort), `subagent_budget` (role, budget), `subagent_silent` (role, agent, minutes without activity; wording shared in `core/subagent_notes.py`),
`subagent_wake` (Codex: outcome `sent`, `skipped` or `failed`, reason, agent, name, matched, for
the idle-root wake after a background subagent finished; session is the root thread).

## Configuration

Precedence, low to high: `content/defaults.json`, `adapters/<rt>/config.json`,
`~/.context-guard/config.json` top level, its `runtimes.<rt>` section, then environment
`CONTEXT_GUARD_<SECTION>_<KEY>`. User and environment values must match the type of the
shipped value; malformed values are ignored, unknown keys kept, except that a new entry in a
nested section of objects (tier profiles) must be an object. A user file that exists but is not a JSON
object (invalid JSON, another JSON type, undecodable bytes) counts as empty. A missing or blank file is absent. The user file is
written by `cli.py config set NAME VALUE`, which rejects a name absent from the
defaults and every adapter config (except a new object entry in a section of objects), a
value of the wrong type and a whole section, so a typo fails instead of being silently ignored.

`cli.py config list|get|set|unset` works on dotted names of any depth (`tiers.standard.model`). `set` and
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
[Context composition](#context-composition).

`handoff_access.enabled` (default `true`) lets the agent write handoffs without a runtime
approval: handoffs live in `paths.handoff_dir`, outside the workspace, where sandboxes and
permission modes ask before writing. Codex and Genie get the directory in
`[sandbox_workspace_write].writable_roots` of `config.toml`, Claude Code an `Edit(//<dir>/**)`
allow rule in `settings.json`; the script install includes it, and plugin users get a one-time
SessionStart offer of `adapters/<rt>/access.py install`. Only the handoff directory is granted,
never `~/.context-guard` (which also holds the kit and hook code). With `false`,
install adds nothing, no offer is made, and a reinstall or uninstall removes an unedited grant.

Copilot grants directories per workspace, so its install adds no handoff grant and no session
offers one; `adapters/copilot/access.py install --workspace <dir>` adds it explicitly, honouring
`handoff_access.enabled` in the same way ([copilot.md](copilot.md#handoff-access)). Grok Build has
no boundary outside the workspace to open, so its install adds no grant; its approval mode decides handoff writes, and
the default mode asks ([grok.md](grok.md#handoff-writes)).

Hooks delete session state files in `paths.state_dir/<runtime>/` untouched for
`paths.prune_days` (30) days; each state file's lock goes with its json, and an orphaned lock
of the same age goes too.

Hooks and the runner worker resolve their home once in `main()` (`config.resolve_home`):
`CONTEXT_GUARD_HOME`, else the home of the installed kit they run from
(`<home>/.context-guard/kit`), else the user's home. A kit installed with `--home` into a
sandbox therefore keeps its state, events and handoffs there even when the runtime runs with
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
  the environment (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GENIE_HOME`, `COPILOT_HOME`, `GROK_HOME` or the
  default) and its `component` (`orchestration` or `engineering`). Each component of a profile is
  its own target, with its own ownership.
- `helpers`: plugin helper integrations run through the plugin launcher (handoff access, plugin
  agents, workspace access). A helper is identified by
  `(name, runtime, profile, workspace)`; `workspace` is null for profile-wide helpers.

Every entry, and the kit section, records its ownership: `files` (owned path to the sha256 of what
was written), `merges` (per shared JSON file: whether the install created it, its list `grants` and, where a merge owns individual preference values, the values it last
wrote), `edits` (per shared text file: whether the install created it) and `dirs` (directories it
created, pruned when empty on removal). A missing file means nothing is installed; the file is
deleted once it holds no kit, target or helper. Handoffs, telemetry state and offer markers are
shared by every target and are not part of the record.

Mutating commands (`install`, `uninstall`, `update --apply` and every plugin helper) read the
record strictly under the home's directory lock: an unreadable or invalid record makes them exit 2
with a message naming the file, and they write nothing to it. `doctor` and `status` refuse the same
way. Hooks read it leniently and fail open: an unreadable record suppresses setup offers, kit
notices and auto update.

### Components and targets

There are two components. `orchestration` is hooks, the orchestration entry, roles, skills and handoff access.
`engineering` is the engineering foundations: the kit's `content/engineering/` files and one
native instruction entry that references them by absolute path and tells agents to read the
applicable ones in full (`content/policy/engineering.md`, rendered by `core/render.py`). It adds no
hooks, roles or state, and grants read access only where a runtime denies reading the kit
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
| Codex, Genie | marked block in the global `AGENTS.md`, appended after a blank line and removed with it |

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
the kit. A shared text file whose edit must not follow symlinks (the `AGENTS.md` block) is reported
as a conflict and left alone when it is a symlink; a target that would own nothing because every part
conflicted is not recorded. Install and update bring an unedited managed block to its current rendering;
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
   written or removed through the link: it is a conflict too. Conflicts are never overridden: the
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
   handoff allow rule, Copilot CLI's `allowed_directories`, Claude Code's engineering read rule). Each recorded grant states whether this entry added the element; an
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
   file, never a partial one; files whose content would not change are not rewritten. It then
   writes the entry once, atomically, the same way. **Dry run** prints the plan and writes nothing,
   the record included.
5. **Uninstall** reverses the entry: owned files are removed unless edited, merges and grants are
   unmerged semantically (the reversed object is written; a file the install created is removed
   when reversing empties it) and text edits revert exactly, including a missing final newline in
   `config.toml`. Conflicted parts stay in the entry for a later run. The uninstall also retires
   the operational resources only the removed install needed ([Resource retirement](#resource-retirement)).
6. **Doctor** re-renders, diffs against disk, checks hook commands and the interpreter.

**Atomicity and recovery.** Each file and the record are replaced atomically, but an install,
update or uninstall is not a transaction across files. Because ownership is claimed before
anything changes, an interrupted operation leaves every change it made revocable, and rerunning
the same command converges without losing ownership or removing user content. A replaced owned
file keeps its old digest in the record until the final write, so after an interrupted update it
reads as edited: `uninstall` then reports a conflict and names the recovery (rerun `install` or
`update --apply` to complete the interrupted operation, or remove the kept file by hand). A merge that records the
values it wrote (Copilot CLI's agent preferences) claims the values it is about to write in the
entry's `pending` list, so the recorded and the new values both count as owned until the final
write: a rerun completes the update and `uninstall` removes either.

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

- **Session state.** `paths.state_dir/<runtime>/` is removed when the run removes the runtime's
  last orchestration, no other profile of the runtime keeps orchestration, no plugin helper of
  the runtime is recorded, the directory is a real directory (not a symlink) inside
  `~/.context-guard`, and the configured handoff store neither equals, contains nor lies inside
  it. Otherwise it is left alone. Offer markers (`state/offers/`) are never removed. A plugin
  used without a recorded helper is invisible to the record: its state is removed with the last
  script target and recreated on demand.
- **Kit residue.** Removing the kit entry also removes `kit-update.log`, its lock and the
  `release-sources/` update staging directory.

`config.json`, its lock and `handoffs/` are never removed.

### Kit

One shared copy at `~/.context-guard/kit` (`core/`, `content/`, `adapters/`, `cli.py`) with
`kit/.venv` created from `uv python find ">=3.14"` (or a `python3` >= 3.14). Hook command:
`<kit>/.venv/bin/python <kit>/adapters/<rt>/hooks.py <event>`.

The kit is retained while any script target remains; helpers never retain it. Removing the last
script target removes the kit files, the venv, bytecode caches, the update log and its lock, the
`release-sources/` update staging directory and the `kit` section, and keeps `config.json`,
`handoffs/`, `plugins/` and helper entries. Script installs run hooks from the kit; plugin helpers belong to an externally managed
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

## Internal runs

Runner child runs (classifier, planner, calibration labelling) start the runtime CLI with
`CONTEXT_GUARD_INTERNAL=1` (`core.runner.provider.environment`). Every hook that sees it
returns the native pass response before reading state or telemetry, so these child runs
neither get notes nor write events or handoffs.

## Optional runner

`core/runner/`, off by default. Each switch works on its own:

Genie 0.2.1 cannot run this optional subsystem because `genie exec` has no isolated model or
configuration override; its provider fails open. Core warnings, handoffs and delegation remain
active. See [genie.md](genie.md#unsupported).

- `runner.enabled`: hand mechanical prompts to the runner. It turns on the classifier routing it
  needs; `classifier.enabled` is not required.
- `classifier.enabled`: classify prompts and add a delegation note (mechanical) or a fresh-chat
  note (new task); no job runs.
- `calibration.enabled`: log prompt decisions and periodically tune the prefilter.

Subagent prompts, prompts starting with `!`, bookkeeping prompts and handoff requests are never
routed. One contract on
every runtime: the adapter's provider _plans_ commands, `mechanical.execute_plan`
_validates_ the whole plan (fail closed: configured exact commands or a narrow Git grammar,
no shell metacharacters), then a detached worker _executes_. Scheduling is two-phase so a
job never runs beside a prompt that went through anyway: the hook stages the job (only when
`SCHEDULE_RESERVE_SECONDS` of its deadline remain), prints and flushes its blocking response,
and only then marks the job `scheduled`, outside the deadline. A worker whose job is still
`staged` after `CONFIRM_SECONDS` (15 s) marks it `cancelled`. The classifier is consulted only
when tokens reach the note threshold and inside the hook deadline. Reports reach the chat
through the handoff store's `pending/` directory.

- **Prefilter** (`prefilter.py`): a cheap recall-oriented check on the prompt (single line, length,
  question wording, `classifier.keywords`) that decides whether the classifier is asked at all.
- **Prompt services** (`prompt_services.py`): run the prefilter and, when the runner or classifier
  is on, ask the classifier and cache its label.
- **Calibration** (`calibration.py`): see below.

Validation (`mechanical.py`) accepts only exact `runner.commands` entries or this Git grammar:
`status`, `diff`, `log` with fixed flags, `branch --show-current`, `add <paths>`, `commit -m <msg>`
and a bare `push`; `add`, `commit` and `push` also need an affirmative request in the prompt.
`add` paths must resolve inside the workspace and must not start with `-` or `:`; Git runs with
`GIT_LITERAL_PATHSPECS=1`, so globs and pathspec magic are literal. `git commit` and `git push`
run the repository's own hooks. Any argument with shell characters, a shell or `env` as the
program, or `-c`/`-e`/`--eval`/`--command` rejects the whole plan.

**Calibration.** With `calibration.enabled`, each prompt's decision (prefilter result, label,
tokens, model, the prompt cut to `classifier.max_chars` + 1 characters and its full length, which
calibration's length check uses) is appended to `decisions.jsonl`, bounded to `calibration.window` lines.
Nothing is logged with calibration off. Once `first_run_prompts` decisions exist and
`interval_days` have passed since the last run, a prompt spawns a detached `hooks.py --calibrate`.
It labels unlabelled prompts in batches, tunes `keywords`, `short_keywords`, `short_max_words` and
`max_chars` on half of them and drops changes that score worse on the other half. With `mode`
`propose` it writes `calibration/proposal.json` and the next prompt carries a one-time note; the
user replies `calibration apply`, `calibration auto` (apply and switch to `auto`) or
`calibration keep` (discard and stay on `propose`). With `mode` `auto` the update goes straight to
the runtime's user config, the note says so once, and `calibration keep` switches back to
`propose`. Such a reply is intercepted only while calibration is on and a proposal is pending or
was just applied; otherwise it is an ordinary prompt.

Entry points of each adapter's `hooks.py`: `--worker <job.json>` plans and executes one staged
job; `--calibrate` runs calibration now; `--calibrate --dry-run` prints the result from existing
labels without model calls or writes.

| key                                                                                                           | default                     | meaning                                                                                                            |
| ------------------------------------------------------------------------------------------------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `runner.model`, `classifier.model`                                                                            | `""`                        | planner and classifier model; empty means the adapter's cheap tier                                                 |
| `runner.commands`                                                                                             | `[]`                        | exact argv lists the planner may use, e.g. `[["make", "test"]]`; `argv[0]` is a program name on `PATH`, not a path |
| `runner.max_commands`                                                                                         | 8                           | commands per plan (at most 8)                                                                                      |
| `runner.timeout_seconds`                                                                                      | 300                         | execution time per job (at most 1800)                                                                              |
| `runner.plan_timeout_seconds`                                                                                 | 60                          | planner call                                                                                                       |
| `runner.cooldown_seconds`                                                                                     | 60                          | minimum gap between scheduled jobs                                                                                 |
| `classifier.timeout_seconds`                                                                                  | 20                          | classifier call, further bounded by the hook deadline                                                              |
| `classifier.cache_entries`                                                                                    | 5000                        | cached labels                                                                                                      |
| `classifier.max_chars`, `max_question_words`, `polite_words`, `keywords`, `short_keywords`, `short_max_words` | see `content/defaults.json` | prefilter rules (`prefilter.py`)                                                                                   |
| `calibration.mode`                                                                                            | `propose`                   | `propose` or `auto`                                                                                                |
| `calibration.first_run_prompts`                                                                               | 1000                        | logged decisions before the first run                                                                              |
| `calibration.interval_days`                                                                                   | 30                          | days between runs                                                                                                  |
| `calibration.window`                                                                                          | 10000                       | decision lines kept and read                                                                                       |
| `calibration.sample_rejected`                                                                                 | 2000                        | prefilter-rejected prompts sampled for labelling                                                                   |
| `calibration.batch_size`                                                                                      | 50                          | prompts per labelling call                                                                                         |
| `calibration.max_fp_per_tp`                                                                                   | 3                           | extra classifier calls accepted per extra chore caught                                                             |
| `calibration.min_mechanical`                                                                                  | 20                          | labelled mechanical prompts needed to tune                                                                         |
| `calibration.model`                                                                                           | `""`                        | labelling model; empty means `classifier.model`, then the cheap tier                                               |

State lives in `paths.state_dir/<runtime>/`: `decisions.jsonl`, `classifier_cache.json`,
`calibration/` (`proposal.json`, `report.md`, `last_run.json`, `run.log`, locks) and `runner/`
(`<job>.json` record and `<job>.log` output per job, `last.json` for the cooldown).

## Failure contracts

- Missing, unreadable or changed telemetry, bad payloads, config errors and any unexpected
  exception at the hook boundary: **fail open** (pass, one stderr line for the unexpected case).
- Runner command validation: **fail closed**.
- Every hook finishes within `deadline.HOOK_WORK_SECONDS` (4 s) and passes on overrun.
- Installers preserve user files, dry runs write nothing, and trust is the runtime's call.

## Verification

Run `uv run --python 3.14 python -m unittest discover -s tests -t .`; it discovers the shared
tests and every `adapters/<runtime>/tests` suite. Installer checks use `--home` with a
temporary directory, never a live home. Fixture tests prove contracts; hook execution inside a real runtime needs a live
smoke run, `scripts/sandbox_smoke.sh`, which uses the real logins and sandboxes only the hook
and config wiring. Each runtime doc ends with an Unverified list of facts not yet observed.

The offline suite proves response construction: every composed response stays within its
declared capacity (or is a logged mandatory-only overflow), entries are
whole, fallbacks are accurate and once-only state follows the commit point. It does not prove
that a runtime delivers the response to the model or that the model follows it. Native limits
are recorded per runtime version from live mock-endpoint runs, source and docs. Open
cross-runtime questions:

- Skill activation: the orchestration entry names the `delegation` skill, but whether
  each runtime's model reads a named skill when instructed has not been measured.
- Native delivery of the persistent entry to a model is observed on Claude Code, Codex and Copilot CLI and
  not yet on Genie and Grok Build; each runtime page has the evidence. Whether models follow the entry has
  not been measured on any runtime.

Diagnostic event appends are best effort and never wait for another event-log writer.
Contention drops those diagnostic records so a committed hook response can still reach
the runtime within its deadline; session-state transactions remain serialized.

JSON permission retirement validates present containers before changing ownership.
Malformed settings keep their bytes and their installation record entries for a repair-and-retry uninstall;
missing containers remain explicit user removals.
