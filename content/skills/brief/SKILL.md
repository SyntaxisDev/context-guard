---
name: brief
description: Use when investigating problems, developing plans, making consequential decisions, executing multi-step work, continuing earlier work or concluding a responsibility, or when a person wants to be brought up to speed. Preserve, maintain and recover the understanding needed to continue work across conversations, agents and runtimes.
---

# BRIEF

Preserve the understanding needed to continue work effectively across conversations, agents and runtimes.

## Create and maintain

Create a BRIEF early in substantial work. Investigations, evolving designs, multi-step plans, consequential decisions and implementation progress are natural occasions for preservation.

Maintain it as part of doing the work. Update it when findings emerge, decisions change, checklist items are completed or outstanding responsibilities change.

A small update is often sufficient. Preserve useful knowledge progressively rather than waiting to produce a comprehensive summary.

Routine requests that leave no useful knowledge or work state behind need no BRIEF. When uncertain, weigh the cost of preservation against the cost of reconstruction.

## Preserve understanding

Capture a BRIEF of the work:

- **Background:** The circumstances that brought us here and the last known state.
- **Rationale:** Important findings, decisions, tradeoffs and their reasoning. Distinguish established knowledge from assumptions and unresolved questions.
- **Intent:** The objective, priorities and constraints that guide the work.
- **Evidence:** References to authoritative sources, relevant artifacts and verification.
- **Future work:** Outstanding responsibilities, decisions, acceptance and useful next steps.

Give each element the attention it deserves. Preserve understanding rather than conversation history.

## Follow the work

A BRIEF represents a responsibility, not a conversation. Continue updating its record across sessions and rename it when its purpose evolves.

When another problem emerges, consider whether the original responsibility still exists independently. Maintain separate BRIEFs for work that may need independent continuation. Link related knowledge where useful.

Keep the current account coherent. Replace obsolete state while retaining rationale that remains valuable.

## Recover understanding

Find the BRIEF relevant to the user's intent. Use it to understand the problem, recover decisions and locate evidence.

A BRIEF describes what was known when it was written. Reconcile relevant claims and outstanding work with current evidence before acting. Update the BRIEF with the reconciled understanding, even when no new work has been performed.

Investigate missing knowledge when it matters to the next decision. Recover enough to continue effectively without reconstructing the entire history.

Inherited decisions and implementations deserve the same judgment as your own.

## When a person invokes this skill

Unlike when you load it for your own work, their default purpose is to be brought up to speed so that they can understand, judge and decide. The same holds when they ask for that in their own words. Follow a different purpose when they give one.

Recover the work as above, then explain the work itself, not the upkeep of its BRIEF. Begin with the problem and why it matters. Explain the findings and decisions that shaped the work, with their reasons; what is true now and what you could not confirm; and what needs their attention, if anything.

They may remember the area but not the details: explain or leave out terms and figures that arose along the way. Fit the detail and length to their need; a few sentences may do.

Bringing them up to speed does not authorize advancing or closing the work.

## Conclude work

Preserve useful outcomes even when no further work is anticipated. If no BRIEF exists, consider what a future continuation would benefit from knowing.

Keep outstanding responsibilities distinct from completed work and deliberately deferred improvements.

Recognize completion from available evidence and update the BRIEF accordingly. Preserve useful outcomes and rationale, retiring obsolete operational details.

Give lasting knowledge an appropriate durable home. Reference existing project documentation, issues, decisions and artifacts rather than maintaining competing accounts.

Leave the work easier to find, understand and continue than you found it.

## Work with the files

BRIEFs are Markdown files in `{{brief_dir}}`, one per responsibility, in a folder per project and in `general/` for work without one:

```markdown
# <Title>

State: open
Project: <absolute path of the project's main checkout>

<One or two sentences: what this responsibility is and where it stands.>

## Background
```

Add the other elements as headings when they have something to say. Read and edit the files directly; use the command for the rest:

```sh
{{brief_command}} find <words>
{{brief_command}} create "<title>" --stdin <<'BRIEF'
<the summary and sections; the command adds the title, State and Project>
BRIEF
```

The same command also takes `show <filename>`, `rename <filename> "<new title>"` and `move <filename> --project <directory>`.

- **Search:** Any list you were given is only a selection. Search for other work, including concluded work, and always before creating a BRIEF: the responsibility may already have one. `find` also takes `--project <directory>` and `--state open|concluded`. When several BRIEFs could match, judge from the available evidence. Ask the user only when the remaining doubt would materially affect a decision.
- **Create:** The command writes the header, generates the filename and prints the path. The filename stays the same for life, so `show` finds a BRIEF that was renamed or moved.
- **Project:** `create` uses the current directory's project, or no project outside one. Name others with `--project`, repeated for work that spans several, or use `--general`; `move` takes the same options and replaces the earlier projects. When unfinished work is somewhere else, such as a worktree, a branch or uncommitted changes, say where in the BRIEF.
- **State:** Use `concluded` when the responsibility is complete, abandoned or superseded, and say which. Use `open` again if it resumes.
- **Edits:** Reread the file and edit only what needs changing, rather than writing the whole file back. Another agent may have updated it.
- **Links:** Link related BRIEFs by filename and say why they matter.

## Save safely

Routine BRIEF saves are already authorized. The runtime's permission controls still apply, and a denial is final. A BRIEF does not extend the authority you were given: approvals recorded in it keep their original scope.

Say a BRIEF was saved only after the write succeeded. If it could not be saved, tell the user, or the agent that gave you the work, and include what matters in your response.

Never record credentials or other secrets; say where they are kept. Leave out personal information the work does not need.

## Work with other agents

Keep your own BRIEF when work another agent gave you may need independent continuation, and include its path in your report. Otherwise report what you learned and leave the coordinating agent's BRIEF to that agent.

## In {{runtime_name}}

{{brief_notes}}
