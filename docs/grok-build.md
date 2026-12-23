# Grok Build

Shared behaviour is in [architecture.md](architecture.md). This page lists only what differs.

## Runtime surfaces

Grok Build (formerly Cursor) is one product with several local surfaces. This adapter covers the two
that share `~/.cursor`, its `hooks.json` contract and its plugin format:

| Surface | Executable | Home configuration | Adapter support |
| --- | --- | --- | --- |
| Desktop app (Agents Window and editor) | `cursor` | `~/.cursor` | supported |
| Legacy CLI | `cursor-agent` | `~/.cursor` | supported |
| Terminal UI | `grok` | `~/.grok` | not supported |

The vendor's [home folder table](https://docs.grok.com/build/agents-window/customize-cursor#what-each-surface-reads-from-your-home-folder)
lists what the first two read: both load hooks, skills and local plugins from `~/.cursor`, and only the
desktop app loads `~/.cursor/agents`. The product rename did not change these paths, the executable names
or the `CURSOR_*` variables.

`grok` 2.x is the [successor](https://docs.grok.com/build/whats-new) to `cursor-agent` and to the
earlier Grok CLI, with a different contract: its own hook files and event names, and no model context from
the output of [passive hooks](https://docs.grok.com/build/features/hooks), which context-guard's warnings
need. It also scans `.cursor` directories for compatibility, so it may load files installed for the other
surfaces; that combination is untested. On this page "Grok Build" means the two supported surfaces.

### User rules

The script install writes the policy and the engineering guidance as always-applied `.mdc` files in
`~/.cursor/rules`. A plugin-only install creates neither: its policy is the plugin's own
`rules/context-guard.mdc`, which this section does not cover, and it has no engineering rule.

The CLI has no separate lookup for `~/.cursor/rules`: it reads `.cursor/rules` in the workspace and in
each parent directory. These rules therefore reach the primary agent and `Task` subagents only when
the workspace is inside the home directory (checked with `cursor-agent` 2026.12.15). For a workspace
elsewhere, copy them into its `.cursor/rules`.

The vendor describes `~/.cursor/rules` as
[user rule files](https://docs.grok.com/build/agents-window/help/customization/rules) that stay on
the machine, but recommends the in-app User Rules setting for rules that apply to every project in the
desktop app.

## Directory overrides

Grok Build documents `CURSOR_CONFIG_DIR` for its CLI configuration file, but does not establish
that it relocates user hooks, rules, agents or chat storage. context-guard therefore keeps
these install paths under `<home>/.cursor`; it does not interpret that variable as a runtime
home override. Custom telemetry locations remain configurable through the Grok Build adapter's
telemetry settings. This gap needs confirmation of Grok Build's hook and extension discovery
contract before an override can safely relocate the installed files.

| item | Grok Build |
| --- | --- |
| Telemetry | Chat record `composerData:<conversation_id>` in Grok Build's `state.vscdb` (read-only, 1 s timeout): `contextTokensUsed`, `contextTokenLimit`. Path from `telemetry.state_db` or the per-platform default. `cursor-agent` chats are not in that database; when it has no record, the CLI's own store `<telemetry.cli_chats>/<workspace hash>/<conversation_id>/store.db` (default `~/.cursor/chats`, found by conversation id, read-only) is used: `meta` row `0` holds hex-encoded JSON whose `latestRootBlobId` names a protobuf blob in `blobs`; its field 5 is the context usage message with tokens used (field 1) and context window (field 2). `telemetry.window_fallback` applies when no window is known. Any changed shape, invalid count or undecodable protobuf means no telemetry (fail open). |
| Events | `sessionStart`, `preCompact`, `beforeSubmitPrompt`, `preToolUse` (matcher `Task`, spawns only), `postToolUse`, `stop` (`loop_limit` 1) in `~/.cursor/hooks.json`, each with the shared hook timeout (5 s), registered by `mapping.py` and merged without touching other hooks; a file that already holds exactly these entries is left as is. `subagentStart`/`subagentStop` are not registered: they can only pass. |
| Subagent detection | `parent_tool_call_id` on tool hooks. `sessionStart`, `beforeSubmitPrompt` and `stop` do not fire inside subagents, so leaf observations come from tool hooks only. `is_background_agent` is a cloud agent, not a subagent. Leaf state and telemetry are keyed by `conversation_id`, which assumes each subagent has its own conversation id (as in every recorded subagent payload). A subagent carrying its parent's id would read the parent's tokens and share its state: the budget note would follow the parent's size, and a leaf observation under the note threshold would re-arm the parent's fired tiers. |
| Compaction | `preCompact` records a pending session/generation; only its matching explicitly completed, non-loop stop confirms it. The next model-context opportunity (`postToolUse` or `sessionStart`) delivers the recovery header and handoff facts and rearms warning tiers once. Low usage alone never confirms recovery or rearms tiers. |
| Channel | Policy in `~/.cursor/rules/context-guard.mdc` (`alwaysApply`, reaches subagents; see [User rules](#user-rules) for the CLI's workspace condition); handoff list through `sessionStart` `additional_context` (fire-and-forget, best effort), which always starts with the marker line `context-guard hooks: active.` so the plugin rule can tell running hooks from missing ones. The marker is the composer's reserved prefix, so it stays first under overflow. Session context uses `context_budget.session_bytes`, post-tool notes `note_bytes`. The client drops a post-tool `additional_context` above 10,000 UTF-16 code units whole, so every capacity is capped at 10,000 bytes when composing a `postToolUse` response (notes and compaction recovery alike) and a `beforeSubmitPrompt` note (which waits for a tool result to carry it), whatever larger budget is configured; UTF-8 bytes never undercount UTF-16 units. A `postToolUse` response whose reserved text alone still exceeds 10,000 UTF-16 units is not sent: the hook passes, nothing is consumed, and a held note waits for `sessionStart`, which has no known cap. Context added by other installed `postToolUse` hooks merges into the same limit and is outside this cap. |
| Notes | `beforeSubmitPrompt` cannot add model context, so a prompt note is held (also across a `stop` that sends no follow-up) and delivered as `additional_context` after the next tool result or at the next `sessionStart`; a tool-result note goes out as `additional_context` at once. Each delivered note is logged as `note_delivered`; a held note is dropped when its tier re-arms, when a tool result writes the handoff, or, for a tier note, when `stop` sends its refresh follow-up, which supersedes it; a held untiered note (a runner report) waits for the next response that can carry it. A held note larger than `note_bytes` (its prompt composition overflowed, with the warning, routed notes and report frames over `note_bytes`) is delivered whole as mandatory text, like any overflowing mandatory text, rather than waiting for a capacity it can never fit, unless that response would exceed the client's 10,000-unit limit (see Channel). Block: `{"continue": false, "user_message"}`. Stop refresh: `followup_message`. |
| Unreturned subagents | A foreground Task result is lost when the parent turn is aborted or Grok Build retries the parent request after a dropped connection; the subagent may keep running. `adapters/grok_build/subagents.py` records each spawn under the parent's Task `tool_use_id` (role, parent conversation, spawn time, transcript directory `<parent transcript dir>/subagents`, and from the subagent's tool hooks its agent id and last activity, kept to the minute). A foreground spawn closes when the parent's Task `postToolUse` reports `status` `success` (output without a status counts as returned). A background spawn (`"isBackground": true` in that result, which also names its `agentId`) is detached instead: it is tracked until the subagent's own `stop` reports `completed` (mapped through the parent call its tool hooks recorded) or, because Grok Build does not send that hook for background subagents (none fired in 3.26), until its transcript `<transcript dir>/<agent id>.jsonl` ends with a `{"type": "turn_ended", ...}` record. Grok Build 3.26 sends `"transcript_path": null` on the Task `preToolUse` and `postToolUse` and on subagent tool hooks, so a spawn recorded without a transcript directory takes it from the parent's later hooks that carry one (only the last 4 KiB are read, only for detached spawns idle for a minute or spawns past the silence threshold). At any parent `stop` with `loop_count` 0 (completed, aborted or error), each foreground spawn still open is logged as `subagent_unreturned` (role, agent, status) and a note naming the role, agent id, last activity and transcript is queued. A parent `postToolUse` of a non-Task tool that started more than 30 s after a still-open foreground spawn (start = now − `duration` ms) means the parent moved on without its result: the spawn is detached, logged as `subagent_orphaned` (role, agent) and an orphan note queued; tools started within 30 s of the spawn may run beside it in the same step and are ignored, as are Task results. On each parent `postToolUse` and `sessionStart`, every open or detached spawn whose last activity (else its spawn time) is older than `subagents.silence_minutes` (10) and whose transcript does not show a finished turn gets one note per silence period (role, agent id, minutes, transcript, what to check) and a `subagent_silent` event (role, agent, minutes). Queued notes are appended once to the parent's next tool-result or `sessionStart` `additional_context`; subagents never get them. |
| Agents | `~/.cursor/agents/<role>.md`, frontmatter `name, description, model, readonly`; `model` is the tier's plain `call` slug (an option list such as `[effort=low]` is not a valid id: Grok Build silently falls back to the parent's model; Grok Build has no per-agent context size, so `-long` variants differ only in name). Grok Build strips `model` from plugin agents, which then inherit the parent's model, but keeps it for disk agents, which win over a same-named plugin agent in the desktop app. `hooks_install.py install` therefore also writes the role files to `~/.cursor/agents` (owned by its helper entry unless the script install already owns them; `uninstall` removes only the files it owns). `cursor-agent` (CLI) reads only the workspace `.cursor/agents` and plugin agents, never `~/.cursor/agents`. |
| Capability limits | Only `readonly` is enforced, and it is set when `shell` is false (it also removes the shell). `network`, `mcp`, `git_push` and `write` for shell roles are advisory; the policy's role table lists them as limits Grok Build does not enforce. No per-agent tool list exists. |
| Per-spawn override | Task `model` slug; effort is encoded in the slug suffix. No per-call context window. The `delegation` skill tells the orchestrator to pass the tier's slug as `model` on every Task (the user authorises it), because plugin agents inherit the parent's model and the CLI ignores `~/.cursor/agents`. A Task without `model` is logged as `subagent_spawn` with the role's default tier and its `call` slug and suffix effort. |
| Shell handoff access | `Shell` commands resolve relative handoff paths against `tool_input.cwd`, else the first workspace root. |
| Transcripts | `~/.cursor/projects/<workspace>/agent-transcripts/`. |
| Live smoke | `cursor-agent -p` fires neither `beforeSubmitPrompt` nor `stop`, so `scripts/sandbox_smoke.sh` drives one interactive `cursor-agent` session with two prompts through `scripts/grok_build_interactive.exp` (needs `expect`). |

## How the orchestrator is woken

Grok Build wakes the parent natively: when a background Task subagent finishes, Grok Build starts a new parent turn with its result, without a user message, so the shared policy's "end your turn and pick up each result as a new turn" holds as written. context-guard adds only fallback notes for the cases the runtime cannot report: a background subagent silent past `subagents.silence_minutes` (its transcript shows no finished turn), a foreground subagent whose result never arrived, and one the parent moved on from (see Unreturned subagents above). The notes reach the parent on its next tool result or `sessionStart`; an idle parent fires no hook, so it sees them at its first tool result after the user next writes (`beforeSubmitPrompt` cannot add context).

The independent shared wake driver replays a recorded `cursor-agent` capture using
`adapters/grok_build/tests/native_lifecycle.py`. It requires a correlated background
Task and agent identity, a completed root generation before the actual child token
read, actual native child output, a matching **subagent** completion notification
(a shell notification is insufficient), and distinct root assistant text
in a new completed generation with no further terminal input. Native messages have
per-session order and blob identities; root text messages are correlated in order
with completed hook generations, rather than inventing native message timestamps.
The replay establishes native wake but does not establish compliance with the child's
requested delay.
Fixtures are generated only by `scripts/record_payloads.py --runtime grok-build
--grok-build-lifecycle-root <capture>`; this explicit route reads capture artifacts only.
It hashes projected artifacts separately from reported original DB/WAL hashes;
projected events are not a database snapshot. Replay is neither fresh host execution
nor desktop app wake verification, and absent subagent lifecycle hooks remain a native gap.

`scripts/plugin_live.sh check --run` checks the wake with `cursor-agent -p --output-format stream-json --force` (`--force` lets the subagent run `sleep`): print mode waits for background subagents after the parent's turn and runs the parent's follow-up turn itself, then prints one `result`. The case passes when a Task call reports `isBackground: true` and that final reply quotes the subagent's token. The desktop app's wake is not covered headlessly; `scripts/plugin_live.sh checklist` lists it as a manual step.

## Plugin

`cli.py package --runtime grok-build` renders a Grok Build plugin (`adapters/grok_build/plugin.py`; packaging itself is in [distribution.md](distribution.md)):

| path | content |
| --- | --- |
| `.cursor-plugin/plugin.json` | `name` `context-guard`, `version`, `description`; no `hooks` |
| `hooks/context-guard-hook` | the shared launcher; no `hooks/hooks.json` is shipped |
| `rules/context-guard.mdc` | the installed policy rule (`alwaysApply: true`) followed by a `Hooks` section: the hooks install command and when to offer it |
| `agents/<role>.md`, `skills/<name>/SKILL.md` | as installed; Grok Build does not namespace plugin agents, so names stay plain. `install-context-guard` is not shipped |
| `core/`, `content/`, `adapters/grok_build/` | vendored code, including `adapters/grok_build/hooks_install.py` |

The desktop app (3.25) loads plugin hooks only when Settings → Agents → Third-Party Imports ("Include Third-Party Plugins, Skills, and Other Configs") is on. With it off, rules, skills and agents still load and the Hooks output channel logs `Claude Code hooks disabled (thirdPartyExtensibilityEnabled off)`, but `~/.cursor/hooks.json` is still read. The same setting imports Claude Code and Codex configuration, which duplicates other configs. So the plugin registers no hooks, and turning the setting on can never run them twice; the user registers them once in `~/.cursor/hooks.json`.

### Registering the hooks

1. Install the plugin (marketplace, or a release zip unzipped into `~/.cursor/plugins/local/context-guard`).
2. Register the hooks and the role agents (which pin each role to its tier model in the desktop app, see Agents above). The simplest way is to ask the Grok Build agent to enable the context-guard hooks: the shipped rule knows its own path and runs the command below. By hand:

   ```sh
   sh "<plugin root>/hooks/context-guard-hook" adapters/grok_build/hooks_install.py install
   ```

   `<plugin root>` is the directory holding `.cursor-plugin/` and `rules/context-guard.mdc`: `~/.cursor/plugins/local/context-guard` for a local install, `~/.cursor/plugins/cache/<marketplace>/context-guard/<version or commit>/` for a marketplace install (`ls -d ~/.cursor/plugins/cache/*/context-guard/*/` lists it).
3. Reload the window (Developer: Reload Window).
4. Turn Settings → Agents → Third-Party Imports off unless you use it for something else: context-guard does not need it, and it imports duplicate Claude Code and Codex configuration.
5. Verify: `~/.cursor/hooks.json` has `sessionStart`, `preCompact`, `beforeSubmitPrompt`, `preToolUse`, `postToolUse` and `stop` entries running `~/.context-guard/grok-build-hooks/hooks/context-guard-hook`; after the next prompt in a new chat, the Hooks output channel shows them running and `~/.context-guard/state/grok-build/events.jsonl` ends with a `prompt` record.

While the hooks are not registered, the rule's `Hooks` section has the main agent offer this step once, ever. The signal is the `sessionStart` context: the hooks always send one, starting with `context-guard hooks: active.`, so a main chat without it has no running hooks (or none that reached the model). In such a chat the agent checks for the marker file `~/.context-guard/state/offers/grok-build-hooks` (under `$CONTEXT_GUARD_HOME` instead of `~` when that is set): if it exists the agent says nothing; otherwise it offers the step in its reply and creates the marker with a file-writing tool. `hooks_install.py install` also creates the marker, and `uninstall` keeps it, so a user who installed and later removed the hooks is not offered them again. Delete the marker to be offered the step again. Subagents ignore the section.

From the `marketplace` branch ([distribution.md](distribution.md#marketplace-branch)): the Grok Build
app reads `.cursor-plugin/marketplace.json` at the root of a git marketplace and accepts a git URL
or `owner/repo` with an optional ref, so the intended source is the `marketplace` branch, whose `.cursor-plugin/marketplace.json` lists the Grok Build package at `plugins/grok-build/context-guard`.
Grok Build has no plugin CLI, so this flow is unverified, including whether the dashboard or team import
can select that branch. Step 2 is still needed after every plugin update.

Updating: rerun step 2 after a plugin update to refresh the copy the hooks run from; until then they keep running the previous version (an unchanged copy is left as is).

Removing: run the same command with `uninstall`, from the plugin or, once the plugin is gone, from the copy: `sh ~/.context-guard/grok-build-hooks/hooks/context-guard-hook adapters/grok_build/hooks_install.py uninstall`. Then remove the plugin and reload the window.

A marketplace install lives in a versioned cache directory that a plugin update replaces, so the registered commands cannot name the plugin root. `hooks_install.py` copies the code the hook runs (vendored `core/`, `content/`, `adapters/grok_build/`, `LICENSE`, `NOTICE`) plus the launcher into `~/.context-guard/grok-build-hooks/` and registers the installer's events, matchers, `loop_limit` and timeouts, each as `sh ~/.context-guard/grok-build-hooks/hooks/context-guard-hook adapters/grok_build/hooks.py <event>` (absolute path). The copy keeps working when the plugin moves or is removed; rerun `install` after a plugin update to refresh it. It also writes the rendered role files to `~/.cursor/agents/`. It records the copy, those agent files and the `hooks.json` merge in its own `grok-build-hooks` helper entry in `~/.context-guard/installation.json`, keeps every other hook, reports edited copy files as conflicts and keeps them, writes nothing with `--dry-run`, and acts on another home with `--home`. `uninstall` removes only what it wrote (agent files included), including the bytecode caches the hooks left in the copy: `hooks.json` keeps its other entries, or is deleted if the install created it and nothing else is left. The helper never keeps the script kit installed.

The vendored hook reads the baked `adapters/grok_build/config.json` and resolves its home as `CONTEXT_GUARD_HOME`, else the user's home. A marketplace listing (`--marketplace NAME`) goes to `.cursor-plugin/marketplace.json` beside `plugins/`. To try a release zip, unzip `context-guard-grok-build-<version>.zip` into `~/.cursor/plugins/local/context-guard` and follow the steps above.

An installed context-guard Claude plugin registers its hooks in Grok Build when Third-Party Imports is on; the Claude adapter ignores payloads carrying `cursor_version`, leaving those events to the Grok Build hooks.

Use one path per machine: the script install and `hooks_install.py` both register hooks in `~/.cursor/hooks.json`, so both would fire on every event and double notes, state and logs. `hooks_install.py install` warns when the script install is present; uninstall one before enabling the other.

## Compaction recovery

The adapter registers [`preCompact`](https://docs.grok.com/build/agents-window/hooks#precompact) as observation only.
It records a pending generation under the native session identity. Only a `stop` with the same
session and generation, explicit `status: completed` and zero loop count confirms completion.
Cancelled, failed, missing-status and mismatched stops cannot confirm it. Duplicate initiations
and stops cannot rearm warnings or redeliver recovery for a consumed generation. Only one
pending/ready recovery is tracked at a time; overlapping initiations are ignored and their
identities retired so duplicate callbacks cannot later become new recoveries. A lower token
reading alone never rearms warnings.

Confirmed recovery waits for the next main-session `postToolUse` or `sessionStart` response.
Task pre-hooks and prompts cannot carry it. Recovery context (a mandatory header, no policy: the rule carries it) holds the open handoff
listing and pending reports, composed with warnings and child notes within `session_bytes`, capped at 10,000 bytes on
`postToolUse` (the client limit, see Channel), in the same state transaction; omitted notes stay queued for a later response. Recovery rearms warning tiers, so it also drops a
held tier note that was not selected: the rearmed tier supersedes it. A held untiered note (a
runner report) stays held for the next response that can carry it.
The plugin's static hooks offer stays in its rule, since recovery runs only once hooks are
registered. Successful rendering commits consumption and clears fired tiers once;
render failure or deadline fallback before commit preserves retry. Persisted response state
is the hook's delivery boundary; host receipt and model compliance cannot be acknowledged by hooks.

The CLI recovery fixture covers manual `/summarize`, a matching completed stop,
an independently rendered Summary and later recall of Read-hook `additional_context`.
Delivery and recall do not guarantee instruction compliance or handoff writes.
The CLI may choose a different summarization model from the explicit conversation model.
Desktop app and automatic compaction recovery remain unverified; the adapter uses the nearest
equivalent lifecycle and context channel there, conditional on those hooks being emitted.

The source-backed recipe fixtures are generated only with
`scripts/record_payloads.py --runtime grok-build --grok-build-capture <captured-hooks.jsonl>`.
Their hashes identify the original hook JSONL capture, not original native database bytes;
sanitized database snapshots are separate evidence and are not read by this recorder.

## Policy size and fixed limits

Grok Build delivers the policy as the always-applied rule file `~/.cursor/rules/context-guard.mdc`
(channel `rule_file`), not as injected session context. The install-time check that the policy fits
`context_budget.session_bytes` (`render.injected_policy`, used for Claude Code, Codex, Genie and
Copilot) therefore does not apply here: the rule does not consume the session context capacity.
`mapping.POST_TOOL_CONTEXT_LIMIT` (10,000) is a fixed constant of the Grok Build client's post-tool
`additional_context` limit, not a setting; Codex and Genie instead read `hook_output.session_context_limit`.

## Handoff writes outside the workspace

Handoffs live in `~/.context-guard/handoffs` (`paths.handoff_dir`), outside the workspace.

In runs started from the Grok Build SDK (for example T3 Code), the native Write tool rejects any path
outside the workspace. With `handoff_access.enabled` (default `true`) the install appends the
canonical handoff directory (only that directory) to `additionalReadwritePaths` in
`~/.cursor/sandbox.json`, so the agent can save a handoff into the shared handoff directory with a
plain sandboxed shell command, without escalated permissions. A
configured directory that contains `~/.context-guard` (which covers `~/.context-guard` itself, the
home, its ancestors and `/`) is refused as a conflict and the grant is not written (the rest of the
install still applies and is recorded), because the grant would then cover the kit, hooks and state.

The file is not scoped to context-guard. In SDK 1.5.5, an SDK run that passes an API key and does
not disable sandboxing takes `~/.cursor/sandbox.json`, when it exists, as its default policy and turns
sandboxing on even when the caller asked for none. T3 Code's Grok Build-backed title and commit-message
generation refuses to run while the file exists ("Cursor text generation cannot enforce workspace
isolation with a custom ~/.cursor/sandbox.json"); choose another text-generation provider in T3 or
set `handoff_access.enabled` to `false`.

How `@cursor/sdk` 1.5.5 (bundled by T3 Code 0.1.17) applies it:

- The SDK permission provider supplies no `Write` allow list and no approval channel, so `cli.json`
  grants do not apply and the native Write tool rejects out-of-workspace paths.
- The per-user policy is always `<HOME>/.cursor/sandbox.json`. Its `additionalReadwritePaths` are
  added to each shell command's policy, which `cursorsandbox` enforces: the shell may write the
  workspace and the granted directory, and not sibling directories in the home.
- The per-user `disableTmpWrite` is ignored (a workspace `.cursor/sandbox.json` keeps it), so the
  shell may still write temporary directories; a handoff directory under one is not confined to the grant.
- The desktop app is not covered, and later SDK versions can change any of the above.

Use one installer per Grok Build home: the plugin hook install (`hooks_install.py`) is the supported
path, the script install (`cli.py install --runtime grok-build`) the alternative. Each keeps its own
entry in the installation record and retires only what it recorded, so to switch, uninstall the
current one first. Running both against one home is unsupported because both register hooks, so
each event runs twice; `hooks_install.py install` warns when the script install is recorded. If
both are present, each agent file belongs to whichever installed it first: removing the other
installer leaves it, while removing its owner deletes it until the remaining installer is rerun.
The `sandbox.json` grant stays until both are removed.

Either installer first creates the handoff directory (never in a dry run) because Grok Build's sandbox can
fail to start when a read-write path it is given does not exist (Linux; see the Grok Build forum report
"sandbox missing additional read write paths kill sandbox"); uninstall never deletes it, as it
holds user data. The install records the granted directory in its installation record entry, so uninstall and a
disabled reinstall remove that recorded entry even after `paths.handoff_dir` changed, and an
enabled reinstall with a changed directory replaces the old entry with the new one. Other keys and entries are preserved, an entry that was already present is never duplicated or
removed by uninstall, an install-created file is deleted on uninstall, and malformed JSON or a
non-list `additionalReadwritePaths` is reported as a conflict and left untouched. To opt out,
set `"handoff_access": {"enabled": false}` in `~/.context-guard/config.json` (or run
`cli.py config set handoff_access.enabled false`), then reinstall; that retires the recorded entry,
and either installer prints how to turn it back on. A `runtimes.grok-build.handoff_access` override and the
`CONTEXT_GUARD_HANDOFF_ACCESS_ENABLED` environment variable take precedence over the top-level
setting, so the printed hint names both. `doctor` reports a missing grant like any other drifted merge.

The install records ownership of the `sandbox.json` entry before writing it, so an interrupted install
stays revocable by a retry and `uninstall`. If a first install is interrupted and you then list the same
directory in `sandbox.json` yourself, `uninstall` removes that entry too: recording ownership first
accepts this, because the alternative leaves a writable grant that nobody can revoke. An install
interrupted while it swaps a recorded directory A for a changed one B records both until a rerun
completes the swap.
A `config.json` that exists but cannot be read (invalid JSON, a JSON value that is not an object, or
undecodable bytes) disables the grant (an environment override can still enable it), so a typo in an
opt-out never re-publishes it; fix the file and reinstall. This is specific to Grok Build: its adapter config
lists `handoff_access` under `fail_closed_on_unreadable_user_config`, so a disabled install retires
only the grant it added. Other runtimes treat an unreadable file as empty. This covers only an unreadable file: a blank
file counts as absent, and a readable object with a mistyped setting, such as
`"handoff_access": {"enabled": "false"}` (a string, not a boolean), is ignored and keeps the enabled default.

Before downgrading to a context-guard version that predates this grant, retire it with the current
version (`uninstall`, or set `handoff_access.enabled` to `false` and reinstall): the older installer
neither records nor retires it.

Limitations:

- The grant covers only the sandboxed `Shell`. The native Write tool in SDK runs still rejects
  out-of-workspace paths; the policy tells the agent to save with a plain sandboxed shell command.
- Desktop app External-File Protection is unchanged, and whether it prompts for the desktop app file tool is
  unverified.
- There is no SessionStart offer for the helper below.

`cursor-agent` users can additionally install a project permission, which helps only the `cursor-agent`
Write tool (SDK runs ignore it) and respects `handoff_access.enabled`: with the flag false, `install`
adds no grant, retires one this helper owns, prints how to enable it and exits 0, or 1 when
retiring the grant reports a conflict such as malformed permission lists (ownership is kept for a
retry); `uninstall` always works.

```sh
uv run --python 3.14 python adapters/grok_build/access.py install --workspace /absolute/project --home /explicit/home
```

From a packaged plugin, use `sh "<plugin root>/hooks/context-guard-hook" adapters/grok_build/access.py`
with the same arguments. Both `--workspace` and `--home` are required existing directories;
workspace aliases and the configured existing handoff directory resolve canonically. Directory
names containing permission pattern syntax are rejected rather than broadening the grant.
Configuration uses defaults, adapter config, the explicit home's user config (including `runtimes.grok-build`),
then `CONTEXT_GUARD_PATHS_HANDOFF_DIR`. The helper adds only
`Write(<canonical handoff directory>/**)` to `permissions.allow` in the project's
`.cursor/cli.json`. `CURSOR_CONFIG_DIR` does not relocate this project file. It grants no Shell
permission and changes neither global CLI settings nor hook trust. Ordinary installation does not
install this optional project grant, and the helper gets no SessionStart offer.

Use `--dry-run` to inspect without writing, and `uninstall` with the same home and workspace
to retire the recorded grant, even if configuration has since changed. After the configured
handoff directory changes, reinstalling replaces the recorded grant with the new one. Ownership is a `grok-build-workspace-access`
helper entry for the canonical project in the explicit home's `.context-guard/installation.json`.
Other entries, denies and user edits are
preserved. Preexisting grants remain user-owned; uninstall removes only the grant the helper
added and the containers it created once they are empty, and deletes the file when the helper
created it and nothing else is left. Malformed native JSON or permission containers are reported without replacement.
Readonly filesystem errors are reported. Potential overlapping project Write denies are diagnosed
and retained; runtime readonly, protected paths, ignore rules and higher-level native restrictions
remain overrides, so an installed grant alone is not proof of effective access.

The project grant allows external Writes without approval; an ungranted external Write
can prompt for approval and explicit denies still block writes.
OS temporary directory exemptions can independently permit ungranted writes: this grant is
an auto-approval mechanism, not an exclusive filesystem boundary.

The desktop app uses Settings → Agents → External-File Protection, which the helper does not change.
Desktop app file-tool approval remains unverified. Desktop app sandbox `additionalReadwritePaths` applies to
terminal access and does not establish approval for native file-tool writes.

## Engineering foundations

`install --component engineering` writes the always-applied rule `~/.cursor/rules/context-guard-engineering.mdc`,
which references the kit's `content/engineering/*.md` by absolute path. It is delivered as described
in [User rules](#user-rules). With the rule loaded from a project's `.cursor/rules`, the primary agent
and a `Task` subagent in `cursor-agent` 2026.12.15 each read the foundations outside the workspace
without a grant and applied conventions found only in them.

## Tiers

Agent files and the Task `model` both use the plain `call` slug (valid ids: `cursor-agent --list-models`).

<!-- BEGIN generated: tiers -->
| tier | call |
| --- | --- |
| cheap | `claude-haiku-5-5-thinking-low` |
| standard | `claude-sonnet-5-5-medium` |
| deep | `claude-opus-5-5-high` |
<!-- END generated: tiers -->

## Gaps

- Grok Build has no compaction hook that can carry context: `preCompact` is observation only, so
  recovery waits for the next `postToolUse` or `sessionStart` response.

## Unverified

- Which workspaces load `~/.cursor/rules/*.mdc` in the desktop app has not been checked.
- `parent_tool_call_id` is undocumented (present in observed payloads and wire protos); based on a small sample.
- That every subagent gets its own `conversation_id` rests on the same small sample.
- `sessionStart` additional-context size limit and delivery ordering are unknown: no client-side cap appears in `cursor-agent` 2026.11.11, and server-side handling cannot be checked offline. Post-tool `additional_context` is capped in the client: the merged output of one hook step above 10,000 UTF-16 code units is dropped whole with a warning.
- The CLI store layout (`meta`/`blobs` tables, root blob field 5) is undocumented and observed on `cursor-agent` 2026.10.01; the numbers matched the CLI's own context display.
