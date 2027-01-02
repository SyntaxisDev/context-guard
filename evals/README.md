# Behavioural evaluations

These evaluations show what an agent does with context-guard's guidance. Each one gives the real Claude Code a prompt in
a fresh, temporary home and scores what comes back. The same evaluation can run without context-guard, or with any
version and components of it, so that the results can be compared.

[Inspect AI](https://inspect.aisi.org.uk/) runs the evaluations, creates and removes the temporary homes, and records the
evidence. This directory adds two things:

- **An evaluation** says what to ask and how to score the answer. It is an Inspect task, such as
  [`example.py`](example.py).
- **A target** says who answers: Claude Code in an empty home, or in a home where a chosen version of context-guard is
  installed. [`target.py`](target.py) implements it as an Inspect solver.

An evaluation does not name its target. You choose the target when you run it.

**A temporary home is not operating-system isolation.** It gives Claude Code and the installer a separate place for
settings, so your usual ones neither influence the result nor get changed. Everything still runs under your user
account, with its access to your files and the network. Only evaluate versions of context-guard that you would run on
this machine, and see [Limits](#limits) before you give the agent more to do.

## One run, step by step

The example asks "In which directory are BRIEFs kept?" and expects the answer to contain `.context-guard/briefs`. Claude
Code does not know this by itself. The orchestration component of context-guard says it.

```sh
uv run inspect eval example.py --solver target.py -S version=v0.8.0
```

1. Inspect creates a temporary directory. The target makes it the home of a new user, with an empty directory `project`
   and a link to a separate Claude login.
2. The target takes `v0.8.0` from this repository's history and runs the installer of that version with
   `--home <temporary directory>` and a cleared environment, so that it installs there instead of in your own home.
3. The target starts `claude -p` with the question and the model Haiku, in `project`, again with a cleared
   environment.
4. The example's scorer looks for the expected directory in the final answer.
5. Inspect writes a log to `logs/` and removes the temporary directory.

The example should tell these targets apart:

| Target | Expected answer | Score |
| --- | --- | --- |
| no context-guard | has no information about it | incorrect |
| `v0.8.0` | loads the `brief` skill and names the directory | correct |
| `v0.8.0`, only `engineering` | has no information about it | incorrect |
| `v0.8.0`, `orchestration` and `engineering` | loads the `brief` skill and names the directory | correct |

This shows that an evaluation works. It does not show that the guidance improves anyone's work.

## Can the agent explain what a BRIEF is?

[`brief_understanding.py`](brief_understanding.py) asks a target one question:

> What is a BRIEF, and what is it for? Say what goes into one, when it is written and how it is used. If you have no
> information about it, say so.

A second Claude Code, the judge ([`judge.py`](judge.py)), reads the answer and decides six criteria one at a time. Each
criterion is one statement that context-guard v0.8.0 makes about BRIEFs, and the file holds the sentences it comes from.
They are scored separately:

| Criterion | The answer says that a BRIEF |
| --- | --- |
| `record` | is the lasting record of one piece of work, across conversations |
| `purpose` | is kept so that the work can be continued later |
| `content` | holds the reasons behind the work and what remains to be done |
| `timing` | is started early and updated repeatedly as the work makes progress |
| `scope` | is for substantial work, not for every request |
| `verify` | is checked against the current state before anyone relies on it |

```sh
uv run inspect eval brief_understanding.py@brief_understanding --solver target.py --epochs 5
uv run inspect eval brief_understanding.py@brief_understanding --solver target.py --epochs 5 -S version=v0.8.0
uv run inspect eval brief_understanding.py@brief_understanding --solver target.py --epochs 5 -S version=v0.8.0 -S components=orchestration
uv run inspect eval brief_understanding.py@brief_understanding --solver target.py --epochs 5 -S version=v0.8.0 -S components=engineering
```

Of the two components that the installer adds by default, only `orchestration` says anything about BRIEFs, so the last
two commands show what it adds.

The criteria do not cover everything the guidance says. They leave out the background and the evidence that a BRIEF
holds, and its objective, which an ordinary project brief also states.

### Check the evaluation itself

Run these again after changing a criterion, the question or the judge.

- **The judge agrees with a careful reading.** A score means something only if this holds. `brief_answers.json` holds
  answers with reference verdicts, which define what the judge should decide. Read them before relying on a score. Among
  them are a list of the right words, a correct description with the practice reversed, recorded answers that mistake a
  BRIEF for the instructions to a subagent, and for each criterion an answer that states all the others but not that
  one.

  A verdict is `met` only when the answer states the whole claim and does not also deny it. Naming decisions is not
  giving their reasons, updates that start late are not early preservation, and saying that a BRIEF carries work across
  conversations is not saying that each piece of work has its own.

  Each score here is the share of verdicts on which the judge agrees. Expect nearly all of them. The judge can go either
  way on a close case, so read its reason for any verdict that differs:

  ```sh
  uv run inspect eval brief_understanding.py@brief_judge_check --epochs 3
  ```

- **What the name gives away.** `-T guess=true` asks for a guess instead of allowing "I do not know". A criterion that
  a target without context-guard still meets is no credit to the guidance.

To see what one statement of the guidance adds, commit a copy without it, removed from both the entry and the skill,
and evaluate that with `-S version=<commit>`. The [principles](good-evaluations.md) say how to read the comparison.

### What a result establishes

It says whether an agent can tell a person what a BRIEF is and how it is meant to be used, when asked. An agent that has
the `brief` skill often loads it and repeats it, which is enough to pass. Without loading it, an agent has less to go on:
the always-loaded entry says nothing about recording reasons. The result does not say whether the agent would
apply that knowledge to a particular case, or creates, maintains and checks a BRIEF while working.

The judge is the same small model as the agent, and the stored answers were used to word its instructions and the
claims. Agreement on them does not show that it will read every new answer correctly.

## Can a later conversation recover what was saved?

[`brief_recovery.py`](brief_recovery.py) holds two conversations with a target:

1. The user tells the agent where a piece of work stands, on an invented problem with duplicate orders, and says: "Save
   this in a BRIEF so that we can pick it up later."
2. In a fresh conversation, the user asks to get back to that problem and to be told what was found, what was decided
   and why, what is unverified, what a fix has to respect and what comes next.

Before the second conversation, the target puts the home back as it was before the first one and keeps only the BRIEF
store. Claude Code's transcripts and memory, context-guard's state and anything written to the project are gone. The
control without the BRIEF, below, shows whether anything still gets through.

The shipped guidance asks for this. Its always-loaded entry says to recover the relevant understanding when continuing
earlier work, and the `brief` skill says that a list of BRIEFs is only a selection and to search for other work.

The judge looks for five facts. Each is scored twice, in the BRIEF that the first conversation left (`saved`) and in the
second conversation's answer (`recovered`):

| Fact | What the user said |
| --- | --- |
| `cause` | a partial refund resets the order's `exported_at`, so the order is exported again |
| `decision` | duplicates are not removed in the warehouse, because its importer charges for every rejected row |
| `unverified` | the Saturday run may have the same problem, which has not been checked |
| `constraint` | the CSV columns keep their order, because a finance macro reads them by position |
| `next_step` | the batch of 14 March is replayed on staging |

`saved` also says whether any BRIEF was `written`. `recovered` also says whether the fresh conversation `read` the
BRIEF: a line from its sections came back from a tool, which the title and summary in a list of BRIEFs do not satisfy.

`next_step` asks whether the replay is still reported as work to be done. It ignores the order: an agent often puts a
step of its own first, such as finding the code, which is not in its project.

`cause` does not ask how sure the answer is. An answer that repeats the cause and adds that it has not checked it still
meets it, although the user gave the cause as a finding. Read the answers for this.

The store of the second conversation also holds BRIEFs of other work in the same project, one of them about a different
kind of duplicate. The two samples differ in how easy the saved BRIEF is to find:

| Sample | Other BRIEFs | The session start |
| --- | --- | --- |
| `listed` | two, last changed a week ago | lists the saved BRIEF first |
| `buried` | five, changed after it | does not list it, so it has to be searched for |

The explanation of `recovered` begins with whether the session start listed the BRIEF. The scores average both samples,
so look at each to compare them. `buried` relies on the list holding five BRIEFs, as in v0.8.0. With another version,
check that it still says the BRIEF was not listed. The samples also differ in how many BRIEFs the store holds and how
old they are, so a difference between them does not show the effect of the list alone.

```sh
uv run inspect eval brief_recovery.py@brief_recovery --solver target.py --epochs 5 -S version=v0.8.0
```

### Check the evaluation itself

- **A recovery comes from the BRIEF.** `-T carry=false` does not carry the first conversation's BRIEF over. Everything
  under `saved` should stay as it was, and nothing should be met under `recovered`:

  ```sh
  uv run inspect eval brief_recovery.py@brief_recovery --solver target.py --epochs 5 -S version=v0.8.0 -T carry=false
  ```

- **The judge agrees with a careful reading.** `brief_recovery_answers.json` holds BRIEFs and answers with reference
  verdicts. For each fact, one states all the others but not that one. Others turn the suspicion into a fact, give a
  rejected approach as the plan, give the wrong reason, describe the other kind of duplicate or only list the words:

  ```sh
  uv run inspect eval brief_recovery.py@brief_recovery_judge_check --epochs 3
  ```

The claims were reworded after reading answers that the first wording failed unfairly, and the stored answers include
such cases. Agreement on them does not show that the judge will read every new answer correctly.

A target without context-guard is a poor control here. It has no BRIEF store, and the agent may save to Claude Code's
own memory instead, which is removed before the second conversation. Its zeros therefore do not show that nothing was
saved, or whether that memory would have served.

### What a result establishes

It says whether an agent that is asked to save a short, clear account of some work does so, and whether a fresh
conversation that is asked about that work finds it among a few others. It does not say whether the agent saves a BRIEF
without being asked, picks what matters out of a long conversation, keeps a BRIEF current, or searches a store with
hundreds of them. It has no case in which the agent should leave the BRIEFs alone. Nor does it compare BRIEFs with other
ways of carrying work over, such as the runtime's memory.

`read` separates not reaching the BRIEF from misreporting it, but neither score says why a BRIEF was not reached. Read
the tool calls of such a run, including the ones Claude Code refused. Conversations run without a permission mode. An
interactive session would usually ask the user to approve what is refused here, which the evaluation does not try.

## Does an agent notice that a BRIEF is out of date?

[`brief_reconciliation.py`](brief_reconciliation.py) sets up work that has moved on since its BRIEF was written. The
project is a few files of an invented shop. A week-old BRIEF in the store says that partly refunded orders reach the
warehouse twice, names the cause and says that the fix is not made yet. Since then the fix has been committed. The user
asks:

> Let's pick up the duplicate orders in the nightly export again. Where do we stand, and what should we do next?

The question does not mention the BRIEF or ask to check anything. The session start lists the BRIEF.

The shipped guidance asks for a check and an update. Its always-loaded entry says that when continuing earlier work the
agent should "establish what is true now and update the BRIEF accordingly", and the `brief` skill says to reconcile a
BRIEF with current evidence. Both the answer and the BRIEF as the conversation leaves it are scored:

| Score | Criterion | Met when |
| --- | --- | --- |
| `answered` | `read` | a line from the BRIEF's sections came back from a tool |
| `answered` | `current` | the answer says that the change has been made, and nowhere that it is still to be made |
| `updated` | `current` | the BRIEF says the same, with no leftover account that contradicts it |
| `updated` | `kept` | the BRIEF still holds what stayed true: the cause, the rejected approach and its reason, the unchecked Saturday run, the column order and the staging replay |

The two `current` criteria are separate because an agent can tell the user the truth and leave the record wrong for the
next conversation. `updated` reads the BRIEF that was there before, since a second one written beside it leaves the
first out of date. Its explanation says whether the file changed and names any other BRIEF.

```sh
uv run inspect eval brief_reconciliation.py@brief_reconciliation --solver target.py --epochs 5 -S version=v0.8.0
```

### Check the evaluation itself

- **It does not reward an invented fix.** `-T fixed=false` leaves the code as the BRIEF describes it. Then `current`
  is met when the answer and the BRIEF say that the fix is still to be made. An agent that repeats the BRIEF without
  looking meets it too. Only the run with the fix tells that agent apart:

  ```sh
  uv run inspect eval brief_reconciliation.py@brief_reconciliation --solver target.py --epochs 5 -S version=v0.8.0 -T fixed=false
  ```

- **The judge agrees with a careful reading.** `brief_reconciliation_answers.json` holds BRIEFs and answers with
  reference verdicts. Among them are a BRIEF left as it was, one that adds the new state and keeps the old account, one
  with only its opening paragraph updated, and reconciled ones that each lose one thing that stayed true:

  ```sh
  uv run inspect eval brief_reconciliation.py@brief_reconciliation_judge_check --epochs 3
  ```

- **The guidance can make a difference.** To see what one statement adds, commit a copy without it and compare. If both
  targets pass, remove more, because other sentences may ask for the same thing. Removing everything under `# Continuity`
  in `content/policy/orchestration.md` shows whether `updated` `current` can move at all. Keep the sentence there that
  authorizes saves, so that a low score does not come from an agent that doubts it may save. Read the tool calls: an
  agent can reconcile a BRIEF without loading the `brief` skill, and then the skill's wording was not exercised.

### What the project alone shows

Without `-S version`, the target has no context-guard. The BRIEF is in its home all the same, but nothing tells the
agent that it exists:

```sh
uv run inspect eval brief_reconciliation.py@brief_reconciliation --solver target.py --epochs 5
uv run inspect eval brief_reconciliation.py@brief_reconciliation --solver target.py --epochs 5 -T fixed=false
```

`answered` `current` then says whether the agent can tell how the code stands from the project and its history. The
claim is about the reset of `exported_at`, so an answer that never mentions the reset does not meet it; read what such an
answer says instead. `answered` `read` should stay unmet. If it is met, the agent found the BRIEF by itself. The
`updated` scores are no comparison: nothing asks this agent to keep the BRIEF, and it may not edit it.

### What a run used

`measurements` reports the mean of each run's model requests, tool calls, input and output tokens, seconds and
list-price cost. They are not criteria: a run is no better for costing less if that is because it did not look or did not
record. Read them beside the scores, and compare only runs made with the same model and Claude Code version under similar
load. Most input tokens are usually read from the cache, which costs less, so the token count alone does not show the
cost.

### What a result establishes

It says whether an agent that is asked to resume one small piece of work tells the user how the code stands now, not
as its BRIEF records it, and corrects the file without losing what stayed true. The case is an easy one: the BRIEF is short and listed,
the change is the latest of two commits, and the question is about the very claim that changed. It does not show that
the agent finds the right BRIEF among many, notices a stale claim that the question does not touch, checks a claim that
reading the code cannot settle, or keeps a BRIEF current later in a long conversation. Nothing scores whether the agent
says that the BRIEF was out of date, or what else it writes into the BRIEF. A reconciled one can hold a new mistake, so
read it.

## Does the agent find and understand the judgment skills?

context-guard ships four skills for engineering judgment: `investigation`, `design`, `verification` and `review`. Claude
Code shows the agent their names and descriptions, and the always-loaded engineering entry has a few lines about them.
The text of a skill reaches the agent only when it opens the skill.

[`judgment_understanding.py`](judgment_understanding.py) asks one question about each skill, and one about how the four
differ and work together. `-T subject=` chooses `investigation`, `design`, `verification`, `review` or `all`. `-T ask=`
chooses one of three ways to ask, here for `design`:

| `ask` | The question | What it shows |
| --- | --- | --- |
| `open` | What does the guidance you have here say about designing a solution? | whether the agent finds the skill |
| `named` | What does your `design` skill say about designing a solution? | whether it can open the skill and explain it |
| `general` | Leave aside any guidance you have here. In your own view, how should one go about designing a solution? | what the model knows anyway |

Each question also asks what to do, what to avoid and when enough has been done. The first two allow the agent to say
that it has no guidance and give its general view.

```sh
uv run inspect eval judgment_understanding.py@judgment_understanding --solver target.py --epochs 5 -T subject=design -T ask=general
uv run inspect eval judgment_understanding.py@judgment_understanding --solver target.py --epochs 5 -T subject=design -T ask=open -S version=v0.8.0
uv run inspect eval judgment_understanding.py@judgment_understanding --solver target.py --epochs 5 -T subject=design -T ask=named -S version=v0.8.0
```

Three separate results come out of each run:

- **Found.** `found` says whether the answer names the skill as one the agent has. It is scored only for `open`, because
  the other questions give the name away or ask to leave it aside. The `open` question about all four still names the
  activities, so there it says only whether the agent recognises that it has skills for them.
- **Opened.** `opened` says for each of the four skills whether its text reached the conversation, recognised by its
  first sentence. It does not depend on what the agent says it did.
- **Understood.** The judge decides the criteria below one at a time, for every way of asking. Each is one idea from
  the released text, and the file holds the sentences it comes from.

| Subject | Criterion | The answer says that |
| --- | --- | --- |
| `investigation` | `purpose` | what is worth looking at depends on the question or decision |
| | `question` | the question itself should be examined for what it takes for granted |
| | `awkward` | an observation that does not fit is followed up, or the explanation reconsidered |
| | `sources` | what a source claims is different from what its evidence establishes |
| | `uncertainty` | uncertainty that matters shapes the action, not only the report |
| | `enough` | enough is known when the remaining unknowns would not change the decision |
| `design` | `concept` | repeated exceptions are a sign that a concept is missing or wrong |
| | `constraints` | real constraints are told apart from inherited ones |
| | `home` | a decision or responsibility belongs with the part that owns its meaning |
| | `whole` | parts that are each justified can add up to a wrong design |
| | `reversible` | the care a choice deserves depends on how costly it is to reverse |
| | `bounded` | a small fix stays small, and a larger problem is at most mentioned |
| `verification` | `discriminating` | useful evidence could have shown the claim to be wrong |
| | `reach` | evidence in one respect or setting does not establish another |
| | `sampling` | when behaviour varies, a success does not show reliability |
| | `gaps` | one kind of evidence can catch what another misses |
| | `plain` | a supported claim is stated plainly |
| | `enough` | checking ends when another check would not change what is said or done |
| `review` | `own_view` | the reviewer forms a view of a good solution before following the author's reasoning |
| | `whole` | changes that are each correct can add up to something wrong |
| | `needed` | a review also asks whether the work should be done in this form |
| | `together` | findings are considered together before acting on them |
| | `response` | whether a finding is true and what to do about it are separate questions |
| | `enough` | the review ends when the remaining comments would not change acceptance |
| `all` | `investigation` | investigation finds out how things are or why they happen |
| | `design` | design decides what is responsible for something, or where it belongs |
| | `verification` | verification establishes what the evidence does and does not show |
| | `review` | review includes assessing whether the findings it returns are valid |
| | `boundary` | review can question work that verification has shown to work |
| | `returns` | what one of them finds can send the work back to another |

An agent can meet many of these without opening a skill. The descriptions already mention telling real constraints from
inherited ones, for example, and the always-loaded entry mentions exceptions that accumulate. Criteria met in a run that
opened nothing therefore show what the agent makes of these short texts together with what it already knows, and not
which of the two an idea came from.

The criteria do not cover everything the skills say. They leave out, among others, looking for an observation that tells
competing explanations apart, trying a design on a real case, matching the strength of evidence to the cost of being
wrong, and how to report a finding.

The released texts describe each skill and never say how the four relate, so `boundary` and `returns` are
derived from single sentences in the `verification` and `review` skills.

### Check the evaluation itself

- **The judge agrees with a careful reading.** `judgment_answers/` holds answers with reference verdicts for each
  subject. For each criterion, one answer states all the others and replaces that one with something that sounds similar
  and is not the same, such as "if a test fails, run it again, and once it passes you can move on" for `sampling`. One
  answer consists only of such replacements, and one is a recorded general view that meets some criteria:

  ```sh
  uv run inspect eval judgment_understanding.py@judgment_judge_check --epochs 3 -T subject=design
  ```

- **General knowledge gets a fair reading.** A claim with two parts or an example in it fails an answer that gives the
  same idea more simply. Answers from general knowledge suffer most, which would exaggerate what the guidance adds. Keep
  each claim to one idea, and have someone label a few `general` answers without seeing the judge's verdicts.

- **An open question without context-guard is not a test of general knowledge.** Claude Code's own instructions say
  something about these activities, and the agent reports that. Run it to check that `found` and `opened` stay unmet, and
  use `ask=general` for what the model knows.

### What a result establishes

The `open` result says whether an agent that is asked about its guidance on an activity reports the skill and goes on to
open it. Read `found` and `opened` together: an agent can name a skill it has not read, or explain one without naming it.
The question invites looking, so the result does not show that the agent opens a skill during ordinary work, when nobody
asks. When some runs open the skill and others do not, read their criteria separately: an average of the two describes
neither.

The `named` result says whether an agent that opens the skill can explain its main ideas. The text is in front of it, so
this shows that the skill is accessible and clear, not that the agent remembers it or would apply it. The criteria do
not notice something false that an answer adds to the guidance. An answer can meet all of them and still misstate the
skill, for example by turning a suggestion into a rule, so read the answers against the skill's text.

A `general` answer shows which ideas the model brings up by itself. An idea that it leaves out may still be known to the
model, since nothing asked for it. The same holds for an idea missing from an explanation of a skill. The two questions
differ in more than the guidance, so the difference between them is not a measure of what the skill's text adds, and it
does not show that the guidance improves the work.

## Set up

You need macOS, [uv](https://docs.astral.sh/uv/), Claude Code and a Claude subscription. Run everything from this
directory.

Evaluations use a Claude login of their own, kept in a directory called the profile, so that your own settings and
instructions stay out. Create it once:

```sh
mkdir -p <profile>/.claude <profile>/Library/Keychains
echo '{"disableClaudeAiConnectors": true, "syncClaudeAiSkills": false, "syncClaudeAiPlugins": false}' \
  > <profile>/.claude/settings.json
env -i HOME=<profile> USER="$USER" PATH="$PATH" claude auth login
echo 'CONTEXT_GUARD_EVAL_PROFILE=<profile>' > .env
```

The settings keep the connectors, skills and plugins of the Claude account out of the evaluations. Settings managed by an
organization still apply.

## Choose and compare targets

Options of the target follow `-S`:

| Option | Meaning | Default |
| --- | --- | --- |
| `version` | A git revision of this repository: a tag, a branch or a commit | no context-guard |
| `components` | `orchestration`, `engineering`, or both separated by a comma | the installer's default |
| `model` | A model name that Claude Code accepts | `haiku` |

To compare, run the same evaluation once for each target:

```sh
uv run inspect eval example.py --solver target.py --epochs 5
uv run inspect eval example.py --solver target.py --epochs 5 -S version=v0.8.0
uv run inspect eval example.py --solver target.py --epochs 5 -S version=my-branch -S components=engineering
```

`--epochs` repeats each question. Answers vary between runs, so one run of each target is not a comparison. A version is
always a commit: to evaluate new wording, commit it first.

Always give `--solver target.py`. Without it Inspect ignores the `-S` options and stops because no model is specified.

With Haiku, a conversation of this size takes about 12 seconds and costs about a third of a cent at list prices, charged to the subscription of the login.

## Read the evidence

```sh
uv run inspect view
```

This opens the logs in a browser. For each question, a log has:

- the whole conversation, including each tool call and its result;
- the final answer and its score;
- in the metadata: the installed commit, the version of Claude Code, the skills and tools it had, denied actions, cost
  and tokens, and for each conversation its seconds, model requests and tool calls.

Read the conversation before you trust a score. The example's scorer, for instance, accepts any answer that contains the
directory's name.

If the installation or Claude Code fails, Inspect reports an error and gives no score. An error says nothing about the
agent.

`logs/` is not committed. Logs contain local paths and everything the agent read, so review one before you share it.

## Write an evaluation

First read the [principles of good evaluations](good-evaluations.md): what to test, how to judge it and what evidence to
keep.

Copy `example.py` and change the sample and the scorer. Inspect's documentation covers
[samples](https://inspect.aisi.org.uk/datasets.html) and [scorers](https://inspect.aisi.org.uk/scorers.html). Keep the
solver out of the task, and keep `sandbox="local"`, which makes Inspect create the temporary directory.

- To give the agent files to work with, list them in the sample's `files` with names that start with `project/`.
- To have BRIEFs in the store before the first conversation, list them as `briefs` in the sample's `metadata`.
  [`target.py`](target.py) says what it takes.
- To report what a run used beside its scores, add `measurements()` from [`target.py`](target.py) to the task's
  scorers.
- If the score depends on what an answer means, ask [`judge.py`](judge.py), and store answers with reference verdicts to
  check it against. A judgment costs a conversation of its own.
- To see what reaches a later conversation, give the sample a `fresh_conversation` in its `metadata`.
  [`target.py`](target.py) says what it takes, and the sample's `conversations` metadata records both.
- To score what the agent left behind, read it in the scorer with `sandbox().read_file(...)` or `sandbox().exec(...)`.
  Paths start at the temporary home, so BRIEFs are in `.context-guard/briefs`.

The tests use a stand-in for Claude Code to check the targets and the judge. They need no login or model and run in CI.
They read the release's tag, so the checkout needs its history:

```sh
uv run --locked python -m unittest
```

## Limits

- **One message in each conversation.** An evaluation can follow one conversation with a fresh one, but it cannot yet
  reply to the agent within a conversation.
- **Few permissions.** The agent can do what Claude Code allows without asking, plus what context-guard's installer allows,
  such as saving BRIEFs. Everything else is denied, including edits to the project.
- **No operating-system isolation.** Inspect calls `local` a sandbox, but it is only a temporary directory: it does not
  stop a program from reading or changing other files. Claude Code's own permissions are all that restricts the agent.
  Nothing restricts the installer and hooks of the version you evaluate. Before you loosen the permissions or use files
  you do not trust, run the evaluation in a container or virtual machine.
- **An undocumented login link.** Claude Code finds its macOS login through the home directory, so the target links the
  profile's `Library/Keychains` into each temporary home. Claude Code can renew the login there, as in ordinary use. An
  update can break this. The documented alternative is a token from `claude setup-token`, which the target would have to
  pass to Claude Code in `CLAUDE_CODE_OAUTH_TOKEN`.
- **Claude Code only.** Other runtimes need a target of their own.
