# context-guard

Context warnings, BRIEFs of ongoing work and delegation support for AI coding runtimes: Grok Build,
Codex, Genie, Claude Code, GitHub Copilot CLI and OpenCode. One core and one content source; thin per-runtime adapters.

- Reminds the agent as chat context grows, at every 150,000 tokens and once as it nears compaction, and suggests
  updating the BRIEF. Context size never blocks a prompt or tool call. Grok Build gives hooks no context size, so it
  gets no reminders.
- Keeps BRIEFs, Markdown files that record what a piece of work is for, what was decided and what remains, so any
  later chat can use them. A new session lists the project's recent ones, and a compacted one is pointed at those it was
  using. A `brief` command creates, finds, shows, renames and moves them ([the store](docs/architecture.md#brief-store)).
- Delivers short persistent orchestration and continuity guidance through each runtime's native instructions;
  they ask the agent to delegate when it helps and to choose each agent's model and effort, so installing
  context-guard makes that request on your behalf. What you say in a conversation takes precedence.
  The `delegation` skill covers briefing, coordinating and integrating work given to the runtime's own
  subagents, while `brief` covers writing, finding and using BRIEFs. Hooks add only dynamic context.

![context-guard architecture: one content source and core, thin adapters, native files and hooks for six runtimes](docs/architecture.svg)

Purpose, current capabilities and intended direction are in [docs/direction.md](docs/direction.md).
See [docs/architecture.md](docs/architecture.md) and the runtime pages
[Grok Build](docs/grok.md), [Codex](docs/codex.md), [Genie](docs/genie.md),
[Claude Code](docs/claude-code.md), [Copilot CLI](docs/copilot.md), [OpenCode](docs/opencode.md).
The [conformance guide](docs/conformance.md) explains registry discovery, adapter-owned drivers,
structural validation and behavioral checks. The [feature registry](docs/feature-registry.md)
defines declared support separately from executable conformance results.
[Behavioural evaluations](evals/README.md) show what an agent does with the guidance.

## Install

There are two ways to install, and each runtime should use only one: an installed kit and a
plugin in the same runtime would both run their hooks. Both need Python 3.14+ on the machine;
without it the hooks do nothing. Grok Build is supported by the script installer only.

### Script installer

Requires [uv](https://docs.astral.sh/uv/) and Python 3.14+. From the repository root:

```sh
uv run --python 3.14 python cli.py install --runtime all --dry-run   # preview, writes nothing
uv run --python 3.14 python cli.py install --runtime grok   # or codex, genie, claude, copilot, opencode, all
uv run --python 3.14 python cli.py status --runtime all
uv run --python 3.14 python cli.py doctor --runtime all
uv run --python 3.14 python cli.py uninstall --runtime all
```

Options: `--runtime` (repeatable; `grok`, `codex`, `genie`, `claude`, `copilot`, `opencode` or `all`), `--home DIR` (use
another home, for testing; see below for the runtimes' own directories), `--component orchestration|engineering` (install and uninstall; repeatable, every
component by default; see below), `--dry-run`. Settings are changed with `config set` ([Configuration](#configuration)), not at install time.
Exit codes: 0 ok, 1 conflicts, doctor problems or (doctor) nothing installed, 2 the command could not run.

Components install and uninstall independently. `orchestration` is hooks, the persistent orchestration entry, skills and
BRIEF access; on Grok Build it is the entry and skills. `engineering` is the engineering foundations (good code, good testing, good
documentation, project foundations): the kit's `content/engineering/` files plus one native
instruction entry per runtime that tells agents to read them in full (on Claude Code, also an allow
rule to read them). It also installs four on-demand skills, `investigation`, `design`, `verification`
and `review`, in the runtime's native skills directory; the entry tells agents when they help. It adds no hooks
or session state. A skill of your own with one of these names is never overwritten: it is reported
as a conflict until you rename or remove it, and blocks release updates meanwhile
([how to resolve it](docs/architecture.md#owned-files-conflicts-and-recovery)). Some runtimes have their own `/review`
([how to invoke the skills](docs/feature-registry.md#engineering-skill-discovery-and-invocation)). For example,
`install --runtime all --component engineering` installs only the foundations and these skills.

Claude Code uses `CLAUDE_CONFIG_DIR` (default `~/.claude`), Codex uses `CODEX_HOME`
(default `~/.codex`), Genie uses `GENIE_HOME` (default `~/.genie`), Copilot uses
`COPILOT_HOME` (default `~/.copilot`), Grok Build uses `GROK_HOME` (default `~/.grok`), and OpenCode uses
`OPENCODE_CONFIG_DIR` (default `opencode` in `$XDG_CONFIG_HOME` or `~/.config`). Set the same variable
when installing, checking or uninstalling a profile. `~/.context-guard/installation.json` records
each installed profile as its own target; BRIEFs and the kit remain shared under
`~/.context-guard`, and the kit stays while any target is installed. Updating covers every recorded
profile at once.

```sh
CLAUDE_CONFIG_DIR="$HOME/.claude_personal" uv run --python 3.14 python cli.py install --runtime claude
```

`--home` changes context-guard's user home; it does not override these native directory
variables, because the runtime itself reads the directory its variable names. With a variable set, `--home <dir>` puts
the kit in `<dir>` and the hooks, guidance and skills in the variable's directory. For sandbox checks, unset the
variables or point them inside the temporary home; otherwise the check changes the profile you use.

Installation copies one kit to `~/.context-guard/kit` with a pinned Python 3.14 venv; hooks
call that interpreter. Start a new session afterwards and, in
Codex and Genie, trust the new hooks in `/hooks`: context-guard never writes hook trust. `doctor` checks
the install; in a runtime with hooks, after a prompt, `~/.context-guard/state/<runtime>/events.jsonl` ends with a `prompt`
record. Unrelated hooks and settings are preserved; see
[docs/architecture.md](docs/architecture.md#install-engine). For Codex, Genie and Claude Code the install
also lets the agent save BRIEFs without an approval prompt: the BRIEF store (only that
directory) goes into Codex and Genie's sandbox `writable_roots`, or into Claude Code allow rules together with the `brief`
command. Opt out with `config set brief_access.enabled false`, then reinstall; details in
[docs/codex.md](docs/codex.md#brief-access), [docs/genie.md](docs/genie.md#brief-access) and
[docs/claude-code.md](docs/claude-code.md#brief-access). Grok Build's approval mode decides BRIEF writes;
[docs/grok.md](docs/grok.md#brief-writes) has the rule that allows them. Grok Build also imports Claude
Code's configuration by default, which duplicates the guidance when both are installed
([how to turn it off](docs/grok.md#claude-code-imports)).

On OpenCode the install adds a plugin file, which OpenCode loads without a trust prompt. The plugin also answers
OpenCode's permission questions about BRIEFs, so a configuration that asks before edits does not ask for each save
([BRIEF access](docs/opencode.md#brief-access)). The persistent guidance goes into OpenCode's global `AGENTS.md`; while
that file does not exist, OpenCode reads `~/.claude/CLAUDE.md` instead
([what changes](docs/opencode.md#persistent-guidance)).

Copilot local packaging is described in [Copilot packaging](docs/copilot.md#plugin-package). Durable
BRIEF access is configured per workspace through an explicit helper;
[the Copilot contract](docs/copilot.md#brief-access) states the boundary.

The handoff files of earlier versions, in `~/.context-guard/handoffs/`, are left as they are and no longer read,
unless you choose a BRIEF directory that holds them ([details](docs/architecture.md#files-of-earlier-versions)).

### Updating

For a script install from GitHub, check for a published release with
`~/.context-guard/kit/.venv/bin/python ~/.context-guard/kit/cli.py update`. Add
`--apply` to install it. See [script release updates](docs/distribution.md#updating-script-installs-from-a-published-release).

For updates from a local checkout, run `<checkout>/cli.py update --apply` with the kit's Python,
where `<checkout>` is the checkout the kit was installed from; it reinstalls every recorded runtime and profile. The
session-start notice and `status`/`doctor` report when the checkout has a newer commit and print
that command. Run `config set kit_check.auto_update true` to run it in the background.
See the Kit section of [docs/architecture.md](docs/architecture.md#install-engine).

### Plugins from GitHub Releases

Each [release](https://github.com/SyntaxisDev/context-guard/releases) attaches, for each runtime except Grok Build, a plugin
zip `context-guard-<runtime>-<version>.zip` (plugin at the zip root), one combined marketplace zip
`context-guard-marketplace-<version>.zip` (the runtimes' native listings plus `plugins/<runtime>/`), and
`SHA256SUMS`.

A plugin cannot carry instructions, so a main session offers, once and with your consent, the command that
installs the persistent guidance; without it there is none
([details](docs/architecture.md#persistent-guidance)). The offer waits for a later session when the context
budget has no room for it. To install without waiting, run this from any directory, with `claude`, `codex`,
`genie`, `copilot` or `opencode` as `<runtime>`; `uninstall` removes it:

```sh
sh "<plugin root>/hooks/context-guard-hook" adapters/<runtime>/instructions.py install
```

- Claude CoWork: upload the Claude plugin zip (CoWork loads plugins only and reads no user rules, so it
  gets skills and hooks but no persistent guidance). Claude Code: unzip the
  combined marketplace zip, then
  `claude plugin marketplace add <dir>` and `claude plugin install context-guard@context-guard`.
  A main session offers the optional BRIEF-access command once; rerun it after each plugin update.
  Verification, updates and removal: [docs/claude-code.md](docs/claude-code.md#plugin).
- Codex: unzip the combined marketplace zip, then `codex plugin marketplace add <dir>` and
  `codex plugin add context-guard@context-guard`; trust the hooks with `/hooks`. For the persistent
  guidance, run the command above, and for BRIEF saves without sandbox approval the access command
  (a main session offers each once); plugin root, verification, updates and removal:
  [docs/codex.md](docs/codex.md#installing-the-plugin).
- Genie: unzip the combined marketplace zip, then `genie plugin marketplace add <dir>` and
  `genie plugin add context-guard-genie@context-guard`; trust the hooks. A main session offers the
  persistent-guidance command and the optional BRIEF-access command once each. From a checkout,
  `scripts/plugin_live.sh install --only genie` packages and installs the plugin and the
  persistent guidance. Full behavior and the idle-parent wake gap:
  [docs/genie.md](docs/genie.md#plugin).
- Copilot CLI: unzip the combined marketplace zip, then `copilot plugin marketplace add <dir>` and
  `copilot plugin install context-guard@context-guard`; a main session offers the command above once. Plugin
  layout: [docs/copilot.md](docs/copilot.md#plugin-package).
- OpenCode: `opencode plugin add 'github:SyntaxisDev/context-guard#marketplace::path:plugins/opencode/context-guard'`, or
  unzip the OpenCode plugin zip and add its absolute path to `plugins` in `opencode.json`. Added from the branch, the
  plugin updates itself; a main session offers the command above once. Updates, pinning and removal:
  [docs/opencode.md](docs/opencode.md#plugin-package).

To build the same packages from a checkout, with settings baked in through `--set section.key=value` (the only command that takes `--set`; the values go into
the package, not into a user config):

```sh
uv run --python 3.14 python cli.py package --runtime all --out dist [--marketplace context-guard]
```

Layout, marketplace listings, release builds and CoWork limits are in
[docs/distribution.md](docs/distribution.md).

## Configuration

`~/.context-guard/config.json` (top level, optional `runtimes.<name>` overrides) refines
shipped defaults in `content/defaults.json` and `adapters/<runtime>/config.json`.
Environment variables `CONTEXT_GUARD_<SECTION>_<KEY>` override everything, for example:

```sh
CONTEXT_GUARD_REMINDERS_COMPACTION_FRACTION=0.5
CONTEXT_GUARD_BRIEF_LIST_LIMIT=10
```

The settings for reminders ([Policy](docs/architecture.md#policy)):

| Setting | Default | Effect |
| --- | --- | --- |
| `reminders.growth_tokens` | `150000` | A growth reminder at every multiple of this many tokens (at least 1). |
| `reminders.compaction_fraction` | `0.75` | One compaction reminder at this fraction of the runtime's context window; a value above 1 turns it off. |

The settings for BRIEFs:

| Setting | Default | Effect |
| --- | --- | --- |
| `brief_access.enabled` | `true` | Installs set up saving BRIEFs without an approval prompt, and plugin sessions offer it once. Reinstall after changing it. |
| `brief_list.enabled` | `true` | A new session lists recent BRIEFs. |
| `brief_list.limit` | `5` | Most open BRIEFs listed; at most two recently concluded ones follow. |
| `paths.brief_dir` | `~/.context-guard/briefs` | Where BRIEFs are kept, for all runtimes: an absolute path or one starting with `~/`. A `runtimes.<name>` section cannot set it. After changing it, move the files and reinstall. |

`cli.py config` inspects and edits that file by dotted setting name (`events.max_lines`):

```sh
uv run --python 3.14 python cli.py config list --runtime grok
uv run --python 3.14 python cli.py config get events.max_lines --runtime grok --show-origin
uv run --python 3.14 python cli.py config set events.max_lines 1000
uv run --python 3.14 python cli.py config set reminders.growth_tokens 120000 --runtime claude
uv run --python 3.14 python cli.py config unset reminders.growth_tokens --runtime claude
```

`list` and `get` need one `--runtime`. `list` prints each effective value with the layer that supplied it, and
`get --show-origin` does the same for one value; the layer is one of:
`default`, `adapter`, `user`, `user runtimes.<runtime>` or `env <VARIABLE>`. `set` and
`unset` write the shared top level, or `runtimes.<runtime>` with `--runtime`. A value is JSON, otherwise
a plain string; `set` rejects an unknown name, a wrong type or a value the setting cannot hold, such as one below its minimum, and
writes nothing. `unset` removes the key so the lower layer applies again. Precedence is unchanged.

State, events and BRIEFs live under `~/.context-guard/` (layout in
[docs/architecture.md](docs/architecture.md)). Hooks keep state in the home of the kit they run from (`<home>/.context-guard/kit`, so a kit
installed with `--home <dir>` stays in `<dir>`); `CONTEXT_GUARD_HOME=<dir>` overrides it for a
checkout or plugin, while an installed kit from another home then passes without acting.

## Tests

Commands, test layers and the live smoke (`scripts/sandbox_smoke.sh`, which spends model calls)
are described in [AGENTS.md](AGENTS.md). Tests use temporary homes; never test against a live
installation. `scripts/plugin_live.sh` is the exception: it swaps the script install in your real
home for the plugins and checks them in each runtime (`--dry-run` prints what it would do).

## License

Apache License 2.0; see [LICENSE](LICENSE) and [NOTICE](NOTICE).

<!-- BEGIN generated: declared-support -->
Declared support (capability declarations, not test results).

Gap links explain the reason and kind; universal guarantees cannot be opted out.

| Capability | claude | codex | copilot | genie | grok | opencode |
| --- | --- | --- | --- | --- | --- | --- |
| `persistent_guidance` | supported | supported | supported | supported | supported | supported |
| `session_context` | supported | supported | supported | supported | [runtime_limit](docs/grok.md#no-session-or-prompt-context) | supported |
| `prompt_warning` | supported | supported | supported | supported | [runtime_limit](docs/grok.md#no-context-measurements) | supported |
| `tool_warning` | supported | supported | supported | supported | [runtime_limit](docs/grok.md#no-context-measurements) | supported |
| `compaction_recovery` | supported | supported | supported | supported | [not_applicable](docs/grok.md#native-compaction) | supported |
| `background_result_wake` | supported | supported | supported | [runtime_limit](docs/genie.md#unsupported) | [not_applicable](docs/grok.md#background-agents) | [not_applicable](docs/opencode.md#subagents) |
| `brief_access` | supported | supported | supported | supported | [not_applicable](docs/grok.md#brief-writes) | supported |
<!-- END generated: declared-support -->

Copilot's `brief_access` needs its explicit per-workspace helper: installation adds no grant,
no session offers the helper and `doctor` does not check it
([Copilot BRIEF access](docs/copilot.md#brief-access)).
