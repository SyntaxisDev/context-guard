# GitHub Copilot CLI

The Copilot adapter participates in registry discovery, shared conformance, recorded-payload
contracts and exact installed-command checks. Declared support is separate from executable
conformance. BRIEF access requires explicit setup for each workspace; normal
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
`sessionStart` returns `additionalContext` with the BRIEF list and notices; it
carries no static guidance ([Persistent guidance](#persistent-guidance)). Native
resume payloads are recorded. Payload event names come from the registered command argument.

Command-hook `userPromptSubmitted` accepts `additionalContext`; native headless sentinel
probes established this on `gpt-6-luna`. The adapter uses this single prompt hook; it does not
also inject through `userPromptTransformed`.
`postToolUse` carries tool notes, and `subagentStart` only records which sessions are subagents
([Subagents](#subagents)). No `agentStop` hook is registered.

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

## Tool events

Tool hook inputs are recorded for `view`, `task`, `skill`, root and child `bash`, and successful
`apply_patch` Add/Update operations. Patch arguments are strings; other recorded tool arguments
are objects. Successful patch and shell calls record BRIEF reads and writes, and task
calls log spawns. Failed tools record nothing. Unobserved patch delete/move operations are
ignored. Tool warnings return `additionalContext` without blocking. Both returned text
and `note_delivered` are checked; native probes separately established model-facing delivery.

## Compaction

Manual `preCompact` and `session.compaction_start` / `session.compaction_complete` records
are captured. A successful, applied completion is consumed once using its native event ID.
The next prompt/tool hook rearms warnings and points at the BRIEFs the session was using,
composed within `session_bytes`. Setup
offers are recorded only when delivered.
`sessionStart` context is lost on compaction (`github/copilot-cli#5225`) and re-injection by the
runtime is not established, which is why the adapter does not wait for a new `sessionStart`. The compaction is recorded as
recovered in the same state transaction that builds the response, so a failed or late hook leaves
it for the next one. Only the latest compaction counts, and a `sessionStart` hook that answers in time
also records it, because its own context holds those BRIEFs instead of the list.
Local post-compaction token estimates are not provider usage; new request records supply
provider counts. Automatic compaction has not been forced in native testing.

## Subagents

Recorded native hooks carry `agentId`, `agentType` and `parentAgentId`, including the built-in
`general-purpose` agent. `subagentStart` records the genuine root/child relationship, so that later
child tool payloads, which carry only `sessionId`, are recognised as a subagent's. Skills install under
`skills/`, and an actual native skill invocation delivered its content to the model.

The `task` tool requires `agent_type` and accepts `model` and `reasoning_effort`. With Copilot CLI 1.0.129 a
`general-purpose` agent ran with the settings the call named; an explicit setting wins over a configured
per-agent preference, which wins over the parent's. A built-in type can bring its own defaults: `explore` agents
spawned without settings ran on another model than the parent. An invalid effort is not rejected: the agent ran at medium.
The native wake after a background agent does not carry its result, so the parent fetches it with `read_agent`.

## Background results

Native ACP evidence establishes an idle root, child completion, a new root turn without another
user submission, and model-visible child content. No adapter waker or polling is needed.
The recorder's explicit `--copilot-lifecycle-root` route captures scrubbed journal and ACP
chunks with source hashes. The independent driver computes wake from chronology, identities
and actual model output; removing idle/start/completion/model evidence or inserting a human
prompt fails validation. This replays a recorded native lifecycle, not a fresh host run
during ordinary offline conformance. Notification context also reached the model, asynchronously.

## BRIEF access

BRIEFs live in `~/.context-guard/briefs` (`paths.brief_dir`), outside the workspace. Copilot grants directory access
per workspace in `permissions-config.json`, so a profile-wide
install cannot know which workspaces to grant. `cli.py install` and the plugin therefore add no
grant, no session offers the helper below, and `doctor` does not check for a grant.
Without one, BRIEF saves rely on the native approval prompt described at the end of this section.

Run the public helper explicitly for each workspace, using an existing user home, Copilot
configuration root and workspace; it creates the store. The root is `$COPILOT_HOME`, defaulting to `<home>/.copilot`; the
store comes from context-guard configuration, including environment overrides.

```sh
uv run --python 3.14 python adapters/copilot/access.py install --home /path/to/home --workspace /path/to/project --dry-run
uv run --python 3.14 python adapters/copilot/access.py install --home /path/to/home --workspace /path/to/project
uv run --python 3.14 python adapters/copilot/access.py uninstall --home /path/to/home --workspace /path/to/project
```

For a plugin package, replace the Python invocation with
`sh <plugin-root>/hooks/context-guard-hook adapters/copilot/access.py` and keep the same arguments.
Both `--home` and `--workspace` are required.
The helper changes only `permissions-config.json`
`locations[canonical workspace].allowed_directories`. It records a `copilot-brief-access`
helper entry for the native profile and workspace in `~/.context-guard/installation.json`. The
directory is a grant: uninstall removes it only if the helper added it, preserving pre-existing
grants, foreign locations and intervening user edits, and removes the containers the helper created
once they are empty; dry runs write nothing. If the configured store changes, reinstalling
replaces the recorded directory with the new one, and uninstall removes the recorded directory. Either command first
removes the handoff-directory grant that an earlier version's helper added for the workspace.

The helper honours `brief_access.enabled`. With `false`, `install` adds nothing, retires a
grant its helper entry owns for that workspace, prints that the setting is false, whether an owned grant was retired (or would be, on a dry run)
and how to enable it (including the `runtimes.copilot` override and the environment override, which take
precedence over the top-level setting), and exits 0 like the other runtimes' access helpers; if
retiring the grant reports a conflict, such as a malformed `allowed_directories`, it exits 1 and
keeps ownership for a retry. `uninstall` works whatever the setting.

Native Copilot CLI 1.0.107 observations established successful file creation in the granted
directory, denial in a sibling and persistence across a new process, using canonical existing
paths, with temporary-directory exemptions disabled and the same separate tool approval.
Headless runs of 1.0.129 with file edits approved read and changed a BRIEF in the store with the grant and were denied
without it.
Offline conformance runs the real helper and independently reads the workspace grant.

Directory access and tool approval remain separate: this helper installs no tool approval,
unscoped `kind:write` rule, hook trust, `--add-dir` substitute or automatic instruction admission.
It does not grant access for other workspaces. Routine BRIEF saves have standing user
authorization, while native tool approval remains a separate control. The `brief` command needs an approval of its own
even in a granted workspace, because its script lies outside the workspace: in headless runs of 1.0.129,
`--allow-tool shell`, `--allow-all-tools` and `--add-dir <kit>` each left it denied, and `--allow-tool shell` with
`--allow-all-paths` ran it. The helper does not grant the kit directory, which would let a session change the installed
hook code. When the command is denied, BRIEFs can still be read, searched and edited with the file tools.

In an interactive session without a grant, a file operation in the store can trigger the native directory-access prompt.
A session without an approval flow, such as an SDK or headless run, cannot save there. The `brief` skill tells the
agent that a denial is final and to report a BRIEF it could not save, with what matters in it. This guidance does
not guarantee model compliance.

## Persistent guidance

`install` writes the orchestration entry (`content/policy/orchestration.md`) as the owned file
`~/.copilot/instructions/context-guard.instructions.md` (`applyTo: "**"`), alongside the engineering
entry. Ownership, conflicts and upgrades are in
[Persistent guidance](architecture.md#persistent-guidance).

Verified with Copilot CLI 1.0.129 for the script install: the primary agent, a default subagent and a
custom-agent subagent each load the entry once, beside the engineering entry, and the primary agent
keeps it after `/compact`. Loading the entry does not show that a model follows it.

## Engineering foundations

`install --component engineering` writes `~/.copilot/instructions/context-guard-engineering.instructions.md`
(`applyTo: "**"`), which references the kit's `content/engineering/*.md` by absolute path. Native
delivery was verified for the primary session and for the default child agents. A custom agent receives
no custom instructions, neither this entry nor the orchestration one, unless its frontmatter sets
`include-custom-instructions: true`; this was verified natively. Reading the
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
`.github/plugin/plugin.json`, flat `hooks/hooks.json` and skills. The local catalogue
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
To remove the plugin, first run the persistent guidance helper below with `uninstall` for each profile
that used it: it lives in the plugin, and removing the plugin leaves what it wrote. A private repository needs
GitHub sign-in.

Use one installation route per profile.

Persistent guidance: a main session offers once, with your consent,
`sh <plugin-root>/hooks/context-guard-hook adapters/copilot/instructions.py install` (or `uninstall`),
which writes the orchestration entry for the profile ([Persistent guidance](architecture.md#persistent-guidance)).
Without it there is no persistent guidance. It supports `--dry-run`, `--home` and `--profile`.

Agent preferences that 0.6.0 or earlier wrote to `settings.json` through its agents command stay after the plugin
updates. The same command, with `install` or `uninstall`, removes them; a main session offers it once.
[What it removes and keeps](architecture.md#persistent-guidance).

## Unverified

- Copilot CLI loading an entry that the plugin helper installed; the helper writes the same file.
- Whether Copilot CLI re-injects `sessionStart` context after compaction: observed once, not
  investigated (`github/copilot-cli#5225`). The adapter's recovery does not depend on it.
- Automatic compaction has not been forced in native testing.
- Interactive delivery of hook context; only headless sessions were probed.

## Native smoke

```sh
uv run --python 3.14 python scripts/copilot_smoke.py --dry-run --output /tmp/copilot-smoke-offline
uv run --python 3.14 python scripts/copilot_smoke.py --run --output /tmp/copilot-smoke-native
```

The native command is opt-in, authenticated and spends credits. It installs only into its
temporary sandbox, uses existing authentication and never writes trust. The smoke checks
BRIEF list and warning delivery, and whether a denied BRIEF write leaves permissions
unchanged. Interactive delivery remains unverified.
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
