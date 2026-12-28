---
name: delegation
description: Judgment for collaborating with other agents. Use when work ahead would crowd the conversation, independent perspectives or parallel exploration would help, work grows, or substantial settled execution remains; and when organizing, briefing or integrating delegated work.
---

# Delegation

The coordinating conversation holds the user's intent, decisions and the shape of the whole. Another agent can give one part its full attention or approach it without your assumptions.

## See what collaboration would bring

Consider what another agent could contribute and whether that contribution is worth the handover.

- **Room.** Move extensive discovery out of the coordinating conversation when what matters here is the conclusion and its evidence.
- **Independence.** You cannot look at your own reasoning for the first time. Someone who has not followed it can. For important judgments, a different model or an independent method can reveal shared blind spots.
- **Breadth.** Two approaches developed seriously can teach more than imagining both. Explore where the result could change your understanding or decision.
- **Execution.** Once decisions are settled, entrust substantial, checkable work to an agent that can carry them out from a brief. Use a script when it can reliably do the work.

Keep work that relies on the evolving conversation or is quicker to do than to hand over.

## Give a whole responsibility

Divide work around meaningful outcomes. Keep together work that depends on the same understanding. If parts turn on a shared decision, settle it first or give them to one agent. Concurrent work needs boundaries that allow each contribution to proceed without interfering with the others.

Describe the outcome and leave the method to the agent unless the method is already decided. Choose the question with care: asked whether a fix is correct, an agent will seldom say that it belongs somewhere else. Ask about the problem as well as the fix when that distinction matters.

## Share what you know

An agent may arrive without this conversation. Give it what it needs to make progress:

- the purpose and intended outcome, in the user's words where they matter;
- what is established and what is suspected, with references to evidence;
- what has been decided and why, and what remains for the agent to decide;
- its responsibility, authorized actions and relevant constraints;
- what a good result looks like and what to bring back.

For a clear task, a few sentences may suffice. When seeking an independent judgment, give the purpose, criteria and material while withholding your conclusion.

## Choose the capability the work needs

Match model and reasoning effort to the task's complexity, uncertainty and consequences, and how well its result can be checked. Well-specified work can go to a smaller, faster model; demanding judgment may benefit from a stronger one. Choose from the available options deliberately rather than simply carrying over your own settings.

When a result falls short, find out what was missing. A stronger model does not make up for something the brief left out.

## Stay in the work

While agents work, advance the whole through useful independent work. If new information or a change in the user's request affects an assignment, redirect it or stop the affected work. Continue with the same agent when its accumulated understanding helps; start fresh when an unanchored view or a different responsibility would help.

## Make one result of it

Read contributions for what they change in your understanding. A report tells you what an agent concluded; its evidence tells you how far to rely on it. Examine the evidence that the outcome rests on, especially where consequences are significant or hard to undo. Build on sound work.

When contributions disagree, find out whether they saw different things or answered different questions. Several findings may have one cause worth addressing instead. An agent that stopped early may still have left useful work.

Bring the contributions together, check the combined outcome and settle the decisions that remain. Give the user a coherent account of the result, its evidence and what remains open.

## In Claude Code

- When your instructions include the orchestration entry, it is the user's standing request to choose model and effort for delegated work. Follow the Agent tool's setting requirements.
- An ordinary agent starts from your brief. A `fork` copies the conversation and keeps your model and effort.
- A background agent's completion starts a new turn with its result. A one-shot process (`claude -p`) waits only a limited time for agents still running after your last turn, then discards their unfinished work.
- Consider the Workflow tool when it suits the work. Suggest it to the user and obtain the opt-in the tool requires before invoking it.
