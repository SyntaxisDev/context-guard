# GitHub Copilot CLI

The Copilot adapter participates in registry discovery, shared conformance, recorded-payload
contracts and exact installed-command checks. Declared support is separate from executable
conformance. Handoff directory access requires explicit setup for each workspace; normal
installation does not infer a global grant. The [conformance guide](conformance.md)
defines the shared runtime contracts. Offline validation needs no live installation or trust change.

## Native mechanisms and evidence

Native sandbox observations use Copilot CLI 1.0.107. Recorded payloads and telemetry live in
`tests/fixtures/copilot/`, with provenance from `events.jsonl` hook-start inputs and hook-end
outputs. `output-contract.json` records the independently maintained SDK output contract.
Fixtures are collected explicitly through `scripts/record_payloads.py --runtime copilot
--copilot-home <sandbox-root>`; ordinary tests never collect them or read live runtime homes.

The kit registers flat command handlers in `$COPILOT_HOME/hooks/context-guard.json`, with
`bash` commands and `timeoutSec`. With no override, the root is `<home>/.copilot`. The installer
owns that one file and preserves other hook files; hook trust remains entirely with Copilot.
`sessionStart` returns `additionalContext` with ranked handoffs, pending reports and notices; it
carries no static guidance ([Persistent guidance](#persistent-guidance)). Native
resume payloads are recorded. Payload event names come from the registered command argument.

Command-hook `userPromptSubmitted` accepts
`additionalContext` and `decision: "block"` with a user-facing `reason`. Native headless
sentinel and refusal probes established this on `gpt-6-luna`: a refusal ran no model turn.
The adapter uses this single prompt hook; it does not also inject through
`userPromptTransformed`. A refusal reason is user-visible text, not model-facing delivery.
`agentStop` uses the same decision spelling to continue the agent with `reason` as the next
message. The observed loop guard is `stop_hook_active`; the SDK also documents `stopHookActive`.

Context size, measured on 1.0.111 against a local mock provider: `postToolUse` context from all
hooks is joined with blank lines, appended to the tool result after "Additional guidance from
postToolUse hooks:", and cut to 10,240 characters by dropping its tail without a marker. That
budget is shared with every other installed hook, so context-guard's notes (`note_bytes`, 2000)
leave the rest to them. A response that carries a compaction recovery composes within
`session_bytes`. `sessionStart` (a user message after the system message) and `userPromptSubmitted` (a `<system_reminder>` in the prompt message) showed
no cap up to 60,000 characters; the hooks reference bounds the `sessionStart` total at 10 MiB.

Telemetry uses a bounded tail of the native session event log. A root
`session.usage_record.data.usage.inputTokens` already includes cache reads and writes;
`maxPromptTokens` is the model window from telemetry, not a fixed runtime constant.
Missing or malformed telemetry fails open.
Usage-output files use different cache accounting and are not this telemetry source.

## Tiers

<!-- BEGIN generated: tiers -->
| tier | model | effort |
| --- | --- | --- |
| cheap | `gpt-6-luna` | `low` |
| standard | `gpt-6-sol` | `medium` |
| deep | `gpt-6.1-sol` | `high` |
<!-- END generated: tiers -->

## Tool events

Tool hook inputs are recorded for `view`, `task`, `skill`, root and child `bash`, and successful
`apply_patch` Add/Update operations. Patch arguments are strings; other recorded tool arguments
are objects. Successful patch and shell writes credit handoffs, reads credit access, and task
calls log spawns. Failed tools never credit writes. Unobserved patch delete/move operations are
not credited. Tool warnings return `additionalContext` without blocking. Both returned text
and `note_delivered` are checked; native probes separately established model-facing delivery.

## Compaction

Manual `preCompact` and `session.compaction_start` / `session.compaction_complete` records
are captured. A successful, applied completion is consumed once using its native event ID.
The next prompt/tool hook rearms warnings and redelivers the handoff list and pending reports as
optional groups composed within `session_bytes`. Setup
notices and silent-subagent notes are recorded only when delivered.
`sessionStart` context is lost on compaction (`github/copilot-cli#5225`) and re-injection by the
runtime is not established, which is why the adapter redelivers. Recovery survives
an interrupted hook or refused prompt: the adapter holds a flag, not text, for the latest compaction
only; a later compaction replaces or retires it, and a delivered `sessionStart` context supersedes it.
Local post-compaction token estimates are not provider usage; new request records supply
provider counts. Automatic compaction has not been forced in native testing.

## Subagents

Recorded native hooks carry `agentId`, `agentType` and `parentAgentId`, including the built-in
`general-purpose` agent. Child usage is selected by exact agent identity and native interaction
type from the root journal; parent usage never becomes child usage. `subagentStart` records
the genuine root/child relationship. Leaf and role budgets deliver one advisory note without
handoffs. Child prompt/tool activity rearms silence tracking; `subagentStop`
removes completed children. Parent prompt/tool responses deliver one silence notice per
inactive period and log it only with returned text. Refused prompts retain pending notices.
An idle parent receives the notice at its next prompt/tool opportunity; this mechanism does
not start a turn independently. Native completion wake remains separate from silence tracking.

## Background results

Native ACP evidence establishes an idle root, child completion, a new root turn without another
user submission, and model-visible child content. No adapter waker or polling is needed.
The recorder's explicit `--copilot-lifecycle-root` route captures scrubbed journal and ACP
chunks with source hashes. The independent driver computes wake from chronology, identities
and actual model output; removing idle/start/completion/model evidence or inserting a human
prompt fails validation. This replays a recorded native lifecycle, not a fresh host run
during ordinary offline conformance. Notification context also reached the model, asynchronously.

## Handoff access

Copilot grants directory access per workspace in `permissions-config.json`, so a profile-wide
install cannot know which workspaces to grant. `cli.py install` and the plugin therefore add no
handoff grant, no session offers the helper below, and `doctor` does not check for a grant.
Without one, handoff writes rely on the native approval prompt described at the end of this section.

Run the public helper explicitly for each workspace, using an existing user home, Copilot
configuration root and configured handoff directory. Paths are resolved to canonical existing
directories. The root is `$COPILOT_HOME`, defaulting to `<home>/.copilot`; the handoff store
comes from context-guard configuration, including environment overrides.

```sh
uv run --python 3.14 python adapters/copilot/access.py install --home /path/to/home --workspace /path/to/project --dry-run
uv run --python 3.14 python adapters/copilot/access.py install --home /path/to/home --workspace /path/to/project
uv run --python 3.14 python adapters/copilot/access.py uninstall --home /path/to/home --workspace /path/to/project
```

For a plugin package, replace the Python invocation with
`sh <plugin-root>/hooks/context-guard-hook adapters/copilot/access.py` and keep the same arguments.
Both `--home` and `--workspace` are required. Create the handoff directory before setup.
The helper changes only `permissions-config.json`
`locations[canonical workspace].allowed_directories`. It records a `copilot-workspace-access`
helper entry for the native profile and workspace in `~/.context-guard/installation.json`. The
directory is a grant: uninstall removes it only if the helper added it, preserving pre-existing
grants, foreign locations and intervening user edits, and removes the containers the helper created
once they are empty; dry runs write nothing. If the configured store changes, reinstalling
replaces the recorded directory with the new one, and uninstall removes the recorded directory.

The helper honours `handoff_access.enabled`. With `false`, `install` adds nothing, retires a
grant its helper entry owns for that workspace, prints that the setting is false, whether an owned grant was retired (or would be, on a dry run)
and how to enable it (including the `runtimes.copilot` override and the environment override, which take
precedence over the top-level setting), and exits 0 like the other runtimes' access helpers; if
retiring the grant reports a conflict, such as a malformed `allowed_directories`, it exits 1 and
keeps ownership for a retry. `uninstall` works whatever the setting.

Native Copilot CLI 1.0.107 observations established successful file creation in the granted
directory, denial in a sibling and persistence across a new process, using canonical existing
paths, with temporary-directory exemptions disabled and the same separate tool approval.
Offline conformance runs the real helper and independently reads the workspace grant.

Directory access and tool approval remain separate: this helper installs no tool approval,
unscoped `kind:write` rule, hook trust, `--add-dir` substitute or automatic instruction admission.
It does not grant access for other workspaces. Routine handoff saves have standing user
authorization, while native tool approval remains a separate control. Verification uses only
temporary homes.

The handoff skill instructs agents to request native filesystem approval when
a required handoff read or write is blocked, then retry after approval. In an interactive
Copilot session without a grant, the file operation can trigger the native directory-access
prompt. A denied request or a session without an approval flow, such as an SDK or headless run,
must be reported as blocked; the handoff remains pending. This guidance does not itself install
a grant or guarantee model compliance.

## Roles

Script installs write user agents named `context-guard-<role>` (`agents/context-guard-<role>.agent.md`),
because colons in user agent names are unproven in Copilot and invalid in Windows filenames; plugin
agents keep the native `context-guard:<role>` namespace. Tier model, effort and context preferences
are written under `settings.json` `subagents.agents.<effective-name>`, and the `delegation` skill names
roles the way their installation route does. Native plugin-agent probes
established namespaced model/effort resolution. Every permission limit is described as advisory;
parsed tool allowlists alone do not prove enforcement. Skills install under `skills/`, and an
actual native skill invocation delivered its content to the model.

## Persistent guidance

`install` writes the orchestration entry (`content/policy/orchestration.md`) as the owned file
`~/.copilot/instructions/context-guard.instructions.md` (`applyTo: "**"`), alongside the engineering
entry. Ownership, conflicts and upgrades are in
[Persistent guidance](architecture.md#persistent-guidance).

Verified with Copilot CLI 1.0.129 for the script install: the primary agent, a default subagent and a
`context-guard-scout` subagent each load the entry once, beside the engineering entry, and the primary agent
keeps it after `/compact`. Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` writes `~/.copilot/instructions/context-guard-engineering.instructions.md`
(`applyTo: "**"`), which references the kit's `content/engineering/*.md` by absolute path. Native
delivery was verified for the primary session and for role-less child agents. Custom agents receive
no custom instructions unless their frontmatter sets `include-custom-instructions: true`, which the
rendered role agents do, so roles read the entry too; this was verified natively. Reading the
foundations outside the working directory needs no grant in non-interactive runs (Copilot CLI
1.0.129). Retrieval is model behaviour: the default model read and applied them in the primary
session and in a `task` subagent, and a cheaper model skipped reading them on a trivial task.

The component also installs the `investigation`, `design`, `verification` and `review` skills as
owned files in `~/.copilot/skills/<name>/SKILL.md`, the native user skills directory. A skill of your own with
one of these names is never overwritten
([conflicts and recovery](architecture.md#owned-files-conflicts-and-recovery)).

A session lists the four skills with their descriptions, and the model loads one with the `skill` tool.
`/review` is Copilot's own command and runs its `code-review` agent, not this skill: ask for the `review` skill
in words. The other three load as `/<name>` in the interactive interface; `-p "/design"` is not expanded.
[Invocation on every runtime and what was verified](feature-registry.md#engineering-skill-discovery-and-invocation).

## Plugin package

```sh
uv run --python 3.14 python cli.py package --runtime copilot --out /tmp/copilot-package --marketplace context-guard
```

The plugin root is `/tmp/copilot-package/copilot/plugins/context-guard`, with
`.github/plugin/plugin.json`, flat `hooks/hooks.json`, agents and skills. The local catalogue
uses `.github/plugin/marketplace.json`, a path recognized by the pinned native loader.
Hook environment mapping expands `${PLUGIN_ROOT}` into the packaged launcher path. Package
rendering and the public CLI route are tested. A pinned 1.0.107 native package probe also
executed the expanded hook and returned a blind context marker in the model response.
Releases attach the Copilot plugin zip and the combined marketplace zip ([distribution.md](distribution.md#releases)).

From the `marketplace` branch ([distribution.md](distribution.md#marketplace-branch)):
`copilot plugin marketplace add <git-url|owner/repo>#marketplace`, then
`copilot plugin install context-guard@context-guard`. Update with
`copilot plugin marketplace update` and `copilot plugin update context-guard@context-guard`, which
installs in place, prints `v<old> -> v<new>` and re-copies the content even at the same version.
Roll back with `copilot plugin uninstall context-guard`, `copilot plugin marketplace remove
context-guard`, then add at `#marketplace/v<old>` (a commit SHA is refused) and install. Before rolling back to 0.5.0 or earlier,
[remove the persistent guidance](architecture.md#persistent-guidance).
To remove the plugin, first run the preference and persistent guidance helpers below with `uninstall` for each profile
that used them: they live in the plugin, and removing it leaves what they wrote.
Rerun the preference helper below after an update if the roles changed. A private repository needs
GitHub sign-in.

Use one installation route per profile. The packaged `delegation` skill names roles `context-guard:<role>`;
subagent tracking strips `context-guard:` or `context-guard-` only before a shipped role name. Model frontmatter travels with agents,
but per-agent effort/context preferences live in the host profile's `settings.json`, which a
package cannot install automatically. Apply or remove just those namespaced preferences:

```sh
sh <plugin-root>/hooks/context-guard-hook adapters/copilot/agents.py install --dry-run
sh <plugin-root>/hooks/context-guard-hook adapters/copilot/agents.py install
sh <plugin-root>/hooks/context-guard-hook adapters/copilot/agents.py uninstall
```

The helper honors `COPILOT_HOME` and `--home`, records its own `copilot-plugin-profiles` helper
entry for the profile, and changes no
hooks, agent files, trust or permissions. Uninstall preserves user-owned and edited settings.
Both main installation and the helper add an entry only where the user has none, so a
pre-existing entry stays the user's through reinstall and uninstall; uninstall removes the
`subagents.agents` and `subagents` containers once removing the owned entries empties them. Their
installation record entries also record each owned preference's last installed value: a changed tier replaces an unchanged
kit entry, and uninstall removes it even when the current tier differs. User-edited entries
stay the user's: they are kept and reported as notes without failing the run, and entries
with no recorded value are treated as user-owned.

Persistent guidance: a main session offers once, with your consent,
`sh <plugin-root>/hooks/context-guard-hook adapters/copilot/instructions.py install` (or `uninstall`),
which writes the orchestration entry for the profile ([Persistent guidance](architecture.md#persistent-guidance)).
Without it there is no persistent guidance. It supports `--dry-run`, `--home` and `--profile`.

## Unverified

- Copilot CLI loading an entry that the plugin helper installed; the helper writes the same file.
- Whether Copilot CLI re-injects `sessionStart` context after compaction: observed once, not
  investigated (`github/copilot-cli#5225`). The adapter's redelivery does not depend on it.
- Automatic compaction has not been forced in native testing.
- Interactive delivery of hook context; only headless sessions were probed.
- Windows runner execution.

## Runner

The optional runner pins model and reasoning effort, uses scratch `COPILOT_HOME`, disables
hooks/custom instructions/MCP/history synchronization/updates and denies tool categories.
Only account-selection metadata is copied; credentials remain in the existing auth store.
Tools can remain visible to the model, so a run with tool activity is discarded. Native
deny behavior was observed; shared classifier/calibration and command-validation checks pass.
Missing, empty or corrupt native tool-activity evidence also discards the answer.
The invocation currently uses POSIX `/usr/bin/env`; Windows runner execution is unverified.

## Native smoke

```sh
uv run --python 3.14 python scripts/copilot_smoke.py --dry-run --output /tmp/copilot-smoke-offline
uv run --python 3.14 python scripts/copilot_smoke.py --run --output /tmp/copilot-smoke-native
```

The native command is opt-in, authenticated and spends credits. It installs only into its
temporary sandbox, uses existing authentication and never writes trust. The smoke checks
handoff context, warning delivery, refusal and resend behavior, and whether a denied handoff
write leaves permissions unchanged. Interactive delivery remains unverified.
Without `--output`, each run creates a private temporary evidence directory. An explicit
output must be owned by the caller, not writable by others, and have no existing sandbox or
result file. Smoke subprocesses discard inherited `CONTEXT_GUARD_*` overrides.

The smoke counts unique native request event IDs. Usage exports across resumed turns are
cumulative and must not be summed.

## Validation

Run from the repository root, using temporary homes for installed and native checks:

```sh
uv run --python 3.14 python scripts/conformance.py --structure
uv run --python 3.14 python scripts/conformance.py --runtime copilot
uv run --python 3.14 python -m unittest discover -s adapters/copilot/tests -t .
uv run --python 3.14 python -m unittest tests.contract.test_recorded_payloads
uv run --python 3.14 python -m unittest tests.installed.test_installed_kit
uv run --python 3.14 python scripts/conformance.py --json /tmp/conformance.json
uv run --python 3.15 python scripts/conformance.py --structure
```

Conformance must remain nonzero when FAIL or NOT IMPLEMENTED results remain.
