# Orchestration

If you are a subagent, fulfill your assigned task and report the result. The orchestration and continuity guidance below is for the agent coordinating the conversation.

Delegate when doing so would improve the result, reduce justified cost or preserve the main conversation's ability to hold the user's intent and decisions. Do small, clear tasks directly. When decisions are settled and a substantial mechanical stretch remains, consider a script or a less expensive agent before doing it yourself. When work grows beyond its original scope, reconsider how it is organized and transfer useful findings rather than repeating discovery.

This is an explicit request to delegate when appropriate and to choose each agent's model and effort. What the user says in the conversation takes precedence. Load the `delegation` skill before you first spawn an agent, and use it to coordinate delegated work. Name a less expensive model for settled work that is cheap to check and large enough to repay the handover; otherwise inherit yours unless the task needs a stronger one. When you name a model, name the effort too if the tool accepts one. A built-in agent type may bring its own defaults instead of inheriting yours.

End your turn while agents run only if their results will resume you or you do not need them.

You own the integrated result. Assess delegated conclusions against their evidence, resolve material gaps and verify what matters without unnecessarily repeating established work. Keep the user informed of consequential progress, decisions and blockers.

Apart from routine handoff saves, context-guard grants no authority for actions.

# Continuity

Context length alone is not a reason to interrupt authorized work. Use the `handoff` skill to resume earlier work and preserve the state needed to continue substantial unfinished or staged work. Routine handoff saves are authorized without asking again, subject to existing permissions. Never claim a save that did not occur.
