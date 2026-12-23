---
name: handoff
description: Write or resume a chat handoff so work continues in a fresh, small chat. Use when the user says "handoff", "wrap up", "new chat", "continue later", when a context-guard hook asks for it, after finishing a task or stage of multi-step work, or when resuming from a previous chat or its transcript.
---

# Handoff

A handoff is a short file that lets a new chat, in Claude Code or any other runtime, continue the work without re-reading the old one. It carries the findings and decisions, not the history.

## Rules

Handoffs live in `~/.context-guard/handoffs`, one file per task, named `<task-slug>-<suffix>.md`. On the first save, `<task-slug>` is 3–6 lowercase hyphenated words you choose to describe the task, never words copied from the opening prompt; keep the directory and the exact suffix from the hook message, and use `task` as the slug if the subject is unclear. After the first save keep that path; never start a second file for the same task. Without a hook message use a collision-resistant suffix. Put source runtime and chat ID inside, not in the filename. Set `Status: done` when finished.

Routine task handoff saves have standing user authorization. Save them without requesting permission again; reapproval is a regression. Test-home isolation is separate. Respect enforced filesystem approval decisions.

If the file-writing tool refuses `~/.context-guard/handoffs` as outside the workspace, without an approval prompt or a denial, and the sandboxed shell can write there, save with a plain shell command inside the sandbox (no escalated permissions) before asking for approval. A denied approval is an enforced decision: do not retry it through another tool.

When a required handoff read or write is blocked by a filesystem permission gate, request access to `~/.context-guard/handoffs` through the runtime's native approval flow, then retry after approval. This filesystem approval is separate from conversational confirmation of the task. Never silently skip a required handoff or claim an unsuccessful save succeeded. If access is denied or no approval flow is available, report the blocked operation and leave the handoff pending; do not bypass the gate or delete unsaved runner reports.

On continuation check `~/.context-guard/handoffs/pending/` for this workspace's runner reports, even without a handoff. Merge request, result, verified completion and remaining work into the matching handoff; create one if needed. Process success alone does not prove completion. Save first; delete only consumed reports. If saving fails, delete nothing.

## Writing a handoff

1. Path: keep the task's existing file. For a first save, follow the naming rule above with the directory and suffix from the hook message. Example name: `handoff-file-naming-<suffix>.md` for a task about improving handoff filenames.
2. Write from what is already in your context. Don't re-read files or re-run commands just for the handoff.
3. Keep it under ~40 lines, using this template:

```markdown
# <task title>

Status: open · Updated: <date time> · Source runtime: Claude Code · Source chat: <chat name or id>
Workspace: <absolute workspace root; for worktree tasks the worktree path>
Project: <optional, when the task is about another project than the workspace: its absolute path or its repository folder name>

## Goal

<one or two sentences: what "done" means>

## Where things are

- Repo / worktree / branch / PR: <paths and links>
- Key files: <path — why it matters>

## Decisions (and why)

- <decision> — <reason>; rejected: <option> because <reason>

## Done

- <verified facts and completed steps, with commit SHAs where relevant>

## Open / next steps

1. <next concrete step>

## Commands that work

- `<command>` — <what it does / where to run it>

## Don't

- <things not to redo, re-review, or touch>
```

4. Save it with a file-writing tool (or, per the rules, a sandboxed shell command that writes the whole file with `>`, `tee`, `cp` or `mv`, not an in-place edit such as `sed -i`) in the same turn it was asked for; never say a handoff is updated unless you wrote it in this turn. If a `[context-guard]` bookkeeping message, a context note or a finished task or stage prompted the handoff, write the file and do not mention it. If the user asked for it, reply with one short line such as "Handoff saved; a new chat will pick it up." Do not name the path unless the user asks for it.

## Resuming from a handoff

- Where session-start context is available, a new chat gets a ranked list of open handoffs with the likely match marked. If no list was delivered, list `~/.context-guard/handoffs` newest first and search it by keyword.
- A handoff marked "(likely match)" is the default: read it unless the request is clearly unrelated. Otherwise, if the request matches one, confirm the match in one line and read it; if two could match, ask which.
- Read the handoff first and trust "Done" and "Decisions" unless the code contradicts them; if it does, say so before acting.
- Re-read only the files needed for the next step.
- Keep updating the same file. When the task is finished, set `Status: done`.

## Resuming a chat that has no handoff

Use this when an old chat went cold and has no handoff. Do it from a NEW chat; reopening the old chat re-reads its whole context.

1. Find the transcript: Claude Code keeps chat transcripts as JSONL files under `$CLAUDE_CONFIG_DIR/projects/` (default `~/.claude/projects/`). Use the hook payload's `transcript_path` for the active session. Search by chat ID or a distinctive phrase.
2. Extract only the user and assistant text with a script (skip tool payloads). It is usually 20-50k tokens, compared with 300-600k of live context.
3. Write a handoff from it using the template above, then continue from the handoff.
