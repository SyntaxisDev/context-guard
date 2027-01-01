# Principles of good evaluations

An evaluation shows what an agent does with context-guard's guidance. It is a test, so the
[principles of good testing](../content/engineering/good-testing.md) apply. These principles add what is different here:
behaviour comes from a model and varies between runs, the guidance is only one thing that shapes it, and deciding
whether an outcome is good often takes judgment. [The README](README.md) explains how to run and write an evaluation.

## Design

- **Start from a contract and a decision.** Say which behaviour the guidance asks for, where it says so, and what a
  result could lead you to change. Take the definition of success from that text or from a real failure, and write it
  before reading any output.
- **Know which claim you are testing.** Guidance reaching the model, the agent explaining it, applying it when asked,
  applying it unprompted, the work getting better and the extra cost are separate claims. Evidence for one does not
  establish another. Testing the simpler claims first shows where a behaviour breaks.
- **Give a fair opportunity without giving the answer.** Ask as a user would, and name no more than the claim allows: a
  request that names the behaviour shows whether the agent can do it, not whether it chooses to. Make sure the agent has
  the turns, permissions and files it needs. When information must be carried from one place to another, use particulars
  that cannot be guessed and close every other route.
- **Evaluate what users run.** Use the shipped installation and an unmodified runtime. A changed permission, a rewritten
  request or a hand-placed copy of the guidance changes what is tested. When one is unavoidable, the result has to say
  so.
- **Change one thing in a comparison.** A home without context-guard lacks its permissions as well as its guidance, so
  it cannot isolate the effect of a text. Choose the control that rules out the rival explanation, such as the same
  installation without one instruction. To decide whether a long text is worth having, compare it with a short one.
- **Include restraint.** Guidance also fails by causing unwanted work. Where that is plausible, add a similar situation
  in which the behaviour should not appear, and count needless work against the guidance even when the result is right.
  The agent needs the means to do that work, or holding back shows nothing.
- **Start with one question.** Build the smallest evaluation that answers it. Add shared machinery when a real
  evaluation needs it, and prefer what the runtime and the evaluation framework already do.

## Assessment

- **Score outcomes, not incidental actions.** Judge what the agent answered or left behind, including whether someone
  else can use it. Loading a skill, running a command or starting an agent is a success only when that action is the
  contract. Read the actions anyway: they explain failures and expose problems that a score misses.
- **Keep different results apart.** Score properties separately when one could hide another, such as a correct fix and
  needless changes. A criterion that is not met differs from one that needs a person's judgment, one that the run never
  got far enough to test, and a run broken by its environment, which says nothing about the agent.
- **Try the scorer in both directions.** Whether it is code, a model or a person with a rubric, give it outcomes that
  should pass, including good ones in an unexpected form, and near misses that should not: the right words with the
  meaning reversed, passing tests with a broken caller, or everything except one criterion. Clearly good and clearly bad
  examples are not enough. Keywords cannot judge meaning. A model that judges must run without the guidance installed
  and must not know which target answered.
- **Compare before crediting the guidance.** A pass shows that the behaviour happened, not why: the model's habits, the
  runtime, the request, the task's files or another delivered text may produce it too. To claim that an instruction has
  an effect, compare runs with and without it. Without it, the behaviour may become worse, become better or stay the
  same. No difference does not fail the contract or the evaluation. It means that this case has not shown the
  instruction to add anything, which is a reason to ask what else produces the behaviour, not proof that the instruction
  can go. If another delivered text asks for the same thing, also compare without both, and question whether both need
  to say it.
- **Check that the evaluation can move.** If a model fails even when told directly what to do, its results say nothing
  about the guidance. If every guided run passes, the case can guard against breakage but cannot rank two wordings.
- **Read the conversation before trusting a score.** Correct a criterion that fails behaviour meeting the contract or
  passes behaviour that does not, and say that it changed after results were seen. Never change one to improve a result.

## Development and regression

- A failure of released guidance is a useful baseline. Keep the evaluation as strict as the contract.
- Once a case has shaped a wording, it guards against regression but no longer shows that the wording generalizes. That
  needs a case its author did not see. Likewise, agreement on the examples used to word a scorer does not show how it
  reads new ones.
- Compare like with like: the same case, scorer, model and runtime version. Repeat a difference before believing it, and
  report counts rather than rates from a few runs. One clear violation can still be reason enough to act.
- A result speaks only for the runtime and model that produced it.
- Spend in proportion to the decision. Check the scorer on stored outcomes and judge stored runs again before paying for
  new ones.
- When a contract changes, revise the cases that test it. Retire a case whose contract is gone.

## Evidence

- **Run what a consequential decision rests on from committed definitions.** Commit the evaluation, its cases and
  criteria, and any altered copy of the guidance before the runs that will be relied on. A log records the commits it ran
  from and whether there were uncommitted changes, but not what those changes were. Keep those commits recoverable for as
  long as the logs: after a branch is deleted, as following a squash merge, git can eventually discard them. A local tag,
  or a `git bundle` kept with the logs, is enough, so private or experimental definitions need not be pushed. Develop an
  evaluation as loosely as you like, then commit it and run it again.
- **Record what was actually tested**: the guidance revision, runtime, model, request, files, criteria and judge.
  Confirm them from the run, not from the command, and confirm that the guidance was delivered. An ignored option can
  turn a comparison into the same run twice.
- **Keep what was seen, not only the verdict**: the conversation and what the agent left behind. A corrected scorer can
  then judge old runs, as long as the scenario is unchanged and the record holds what it reads. Keep the earlier verdict
  beside the new one, and mark invalid runs with the reason. Logs are not committed and are lost with their worktree, so
  keep those that a decision rests on somewhere private, such as `evals/logs/` in the main checkout.
- **State what a pass does not establish** beside each evaluation. Put results, with their counts and conditions, in the
  pull request or issue that relies on them, including what was left undecided or untested.
- **Keep private material out.** This repository is public: reduce a real incident to a small invented case instead of
  copying from the session.
