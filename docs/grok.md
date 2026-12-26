# Grok Build

context-guard supports the `grok` CLI through files Grok Build loads by itself: global rules, skills
and agents. It registers no hooks, because Grok Build gives a hook neither the context size nor a way
to put text into a session or prompt. The guidance, the skills and the roles are therefore supported;
context warnings, blocks and automatic handoff refreshes are not ([Gaps](#gaps)).

## Installed files

`cli.py install --runtime grok` writes only these files under `$GROK_HOME` (default `~/.grok`):

| file | component | loaded by |
| --- | --- | --- |
| `rules/context-guard.md` (the orchestration entry, [persistent guidance](architecture.md#persistent-guidance)) | orchestration | every session, parent and subagents ([limits](#evidence-and-limits)) |
| `skills/{delegation,handoff,install-context-guard}/SKILL.md` | orchestration | the parent session |
| `agents/{scout,investigator,reviewer,implementer,runner}.md` | orchestration | the Task tool, by `subagent_type` |
| `rules/context-guard-engineering.md` | engineering | every session, parent and subagents |
| `skills/{investigation,design,verification,review}/SKILL.md` | engineering | the parent session, on demand |

The engineering component also installs the `investigation`, `design`, `verification` and `review` skills as
owned files in `$GROK_HOME/skills/<name>/SKILL.md`, the native user skills directory. A skill of your own with
one of these names is never overwritten
([conflicts and recovery](architecture.md#owned-files-conflicts-and-recovery)).

A session lists the four skills with their descriptions, and `/review`, like the other three names, loads the
installed skill. When Claude Code's copies are also present, each skill is listed once and the Grok Build copy
is used.
[Invocation on every runtime and what was verified](feature-registry.md#engineering-skill-discovery-and-invocation).

`config.toml`, `AGENTS.md`, `hooks/` and your own rules, skills and agents are left alone. Rules are
plain Markdown: Grok Build ignores frontmatter in them, other extensions and subdirectories.

`GROK_HOME` must be absolute or start with `~/`. Set the same value when installing, checking and
uninstalling. Grok Build also reads agents from `~/.grok/agents` when `GROK_HOME` names another
directory, so agents installed in both places are both visible to that profile.

`grok inspect` lists the rules, skills and agents a session would load. There is no plugin package: a
Grok Build plugin cannot carry rules, so it would deliver roles without the persistent guidance that uses them.

## Roles

A role without a shell (`scout`) gets `readonly: true`, which makes Grok Build refuse its edits and
shell commands. The other roles need a shell, so their remaining limits are instructions; the `delegation`
skill lists the limits Grok Build does not enforce.

Tiers have no model by default, and roles run on the parent's model. To give a tier its own model, set
one that your Grok Build account offers and reinstall:

```sh
uv run --python 3.14 python cli.py config set tiers.cheap.model <model> --runtime grok
uv run --python 3.14 python cli.py install --runtime grok
```

context-guard ships no model because Grok Build does not report an unknown one in an agent file: the
role silently runs on the parent's model. Check a new value in a subagent's transcript. An agent file
cannot set the reasoning effort.

<!-- BEGIN generated: tiers -->
| tier | model |
| --- | --- |
| cheap | unset |
| standard | unset |
| deep | unset |
<!-- END generated: tiers -->

## Handoffs

The `handoff` skill writes and resumes handoffs when you ask or when the persistent guidance calls for it. No list
of open handoffs is delivered at session start; the skill searches the handoff directory instead.

Chat transcripts, for resuming a chat without a handoff, are JSONL files at
`$GROK_HOME/agent-host/projects/<workspace>/agent-transcripts/<session>/<session>.jsonl`; subagent
transcripts are in the `subagents/` directory beside each. Headless runs with a real model left only the
subagent transcripts there; `grok export <session>` prints the parent's messages and tool calls.

### Handoff writes

Grok Build has no separate boundary for files outside the workspace: reads there always work, and the
approval mode decides a write as it does inside the workspace. The auto and always-approve modes write
handoffs without asking. The default and accept-edits modes ask, and a headless run in them is refused.
The install does not change permissions. To allow only handoff writes, add this to
`$GROK_HOME/config.toml`:

```toml
[permission]
allow = ["Edit(~/.context-guard/handoffs/**)"]
```

The pattern is compared literally, so name the path without symlinks and use your own directory if you
changed `paths.handoff_dir`. With context-guard also installed for Claude Code, the imported permission
rules include its handoff allow rule; whether Grok Build honours it was not tested. `handoff_access.enabled` has no effect for Grok Build. The sandbox is off
by default; if you use a profile that limits writes, add the directory to its `read_write` list.

## Gaps

### No context measurements

Hook payloads and transcripts carry no token usage, so a hook has nothing to compare with a threshold.
Prompt and tool warnings, the prompt block, handoff refreshes and subagent budgets are unavailable.
Threshold and budget settings have no effect for Grok Build. The vendor documents a context size for the
status line, but that shows text to you, not to the model.

### Native compaction

Grok Build compacts by itself at 85% of the window by default. Its rules and skill list remain in
the next request after both manual and automatic compaction, so there is nothing to recover.

### No session or prompt context

Output of `SessionStart`, `UserPromptSubmit`, `SubagentStart`, `PreCompact` and `PostCompact` hooks
never reached the model in Grok Build 2.0.25, although the vendor documents it for some of them. Only `PreToolUse`, `PostToolUse`, `Stop` and `SubagentStop` can add context.
The guidance is a rule for this reason, and ranked handoffs and the optional runner, which starts at a
context threshold and reports through the prompt, are unavailable.

### Background agents

When a background agent finishes, Grok Build starts a new parent turn with its result, in the terminal
interface and in headless runs, so context-guard adds no waker. An agent that hangs never finishes and
does not wake its parent. A hook could mention it only on a later tool result, not to an idle parent or
at its next prompt, so there is no silent-agent note: ask the parent to check on it.

## Claude Code imports

Grok Build loads Claude Code's configuration by default: `CLAUDE.md`, rules, skills, agents, hooks, MCP
servers, enabled plugins and permission rules. With context-guard installed for both runtimes:

- The orchestration entry and the engineering rule appear twice; the entry is the same text on both
  runtimes, so the cost is context only.
- Skills and agents with the same name are listed once, and the Grok Build copy wins. Roles from the
  Claude Code plugin have other names (`context-guard:reviewer`), so they are listed beside the Grok
  Build roles.
- context-guard's Claude Code hooks start but do nothing: they recognise Grok Build and exit.
  Versions up to 0.3 do not, and can record Grok Build sessions in Claude Code's state. Installing for Grok
  Build does not update a Claude Code plugin, so update the plugin too, or disable it for Grok Build as
  shown below; `hooks = false` stops only hooks that do not come from a plugin.

Imports are your setting, and context-guard does not change or deduplicate them. To turn them off, edit
`$GROK_HOME/config.toml` or set the variable to `0`:

```toml
[compat.claude]
rules = false    # GROK_CLAUDE_RULES_ENABLED
skills = false   # GROK_CLAUDE_SKILLS_ENABLED
agents = false   # GROK_CLAUDE_AGENTS_ENABLED; also stops loading CLAUDE.md
hooks = false    # GROK_CLAUDE_HOOKS_ENABLED
mcps = false     # GROK_CLAUDE_MCPS_ENABLED

[plugins]
disabled = ["context-guard"]
```

`rules = false` alone removes the duplicated context-guard text. Each `[compat.claude]` switch covers
everything of its kind, not only context-guard's files. None of them turns off a Claude Code plugin,
whose agents, hooks and MCP servers still load: name each plugin in `[plugins] disabled`, which does not
affect Claude Code. Nothing found so far stops the import of Claude Code's permission rules.
`grok inspect` shows what remains.

Grok Build also loads rules and skills from `~/.cursor`. If context-guard was installed there by a version
that supported Cursor, uninstall it with that version first: this version refuses to install over it,
and its older guidance would load beside this one.

## Desktop app

The Grok Build desktop app is not a supported surface, and nothing is installed for it. According to its
application code it reads skills from `~/.grok/skills` while Settings > Agents > Third-Party Imports is
on, which is the default. It reads `~/.grok/rules` only behind a server-side switch that ships off, so
expect the skills there but not the orchestration entry or the engineering rule.

## Evidence and limits

Rule, skill, agent, permission, compaction, wake and import behaviour was observed with Grok Build 2.0.25
on macOS, offline, against a mock model that recorded each request. The plugin import and its switch were
observed only in `grok inspect`.

Four headless sessions with a real model (Grok 4.7, auto mode, one run each, prompts that did not mention
context-guard) showed:

- Engineering foundations: the parent read the relevant files before editing in all three coding tasks, and
  a reviewer subagent began reading them too.
- Skills: the parent loaded `delegation` before spawning and `handoff` before saving, without being told to.
- Delegation: the parent ended its turn after a background spawn and a new turn started when the agent
  finished. In a design, implement and review task it implemented the change itself and delegated only the
  review.
- Roles: `scout`, asked to edit a file and run a command, declined and changed nothing. It did not attempt
  either, so this run did not exercise the native refusal.
- Handoffs: two were written to the handoff directory without a prompt, one on request and one on the
  model's own initiative before the review.

These points are not established:

- The orchestration entry reaching a real model or a subagent, and its presence after compaction. Rule files
  in the same directory load in both, and `grok inspect` lists this one.
- A completed independent review, resuming a handoff in a new session, and handoff writes in the default
  mode with a real model.
- The tool set with other tool names that the vendor documents for some models.
- Sandbox profiles, which come from the vendor documentation.
- The desktop app, which was read and not run, and Windows and Linux.
