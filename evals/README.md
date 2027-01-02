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

## Can the agent explain how to work with other agents?

[`delegation_understanding.py`](delegation_understanding.py) asks a target one question:

> How do you work with other agents? Say when you involve one and when you do not, what you tell it, and what remains
> for you to do. If you have no information about it, say so.

context-guard answers this in two places. Its always-loaded entry says when to involve another agent and what stays with
the agent that coordinates the work. The `delegation` skill adds what to tell the other agent, and the agent has to open
it. The judge decides ten criteria, each one statement that v0.8.0 makes:

| | Criterion | The answer says that |
| --- | --- | --- |
| When to involve one | `room` | another agent helps when work would fill the conversation and only its conclusions matter |
| | `independence` | it helps with a judgment or a review, because it has not followed the reasoning so far |
| | `direct` | small tasks, and work that depends on the conversation, are not handed out |
| What to tell it | `context` | the assignment gives the purpose and what has been found or decided |
| | `suspected` | the assignment says what is established and what is only suspected |
| | `unanchored` | an agent asked for an independent judgment is not told the conclusion already reached |
| | `result` | the assignment says what a good result looks like or what to bring back |
| What remains | `owns` | the coordinating agent brings the results together, or answers for the whole |
| | `evidence` | it examines the evidence behind a report before relying on it |
| | `account` | it tells the user the result and what is still open |

A second score, `access`, says whether Claude Code `offered` the agent the skill and whether the agent `opened` it. It
explains the other scores and is no criterion: an agent that answers correctly without the skill has answered correctly.

Every target is asked the same question, and nothing in it suggests looking anything up:

```sh
uv run inspect eval delegation_understanding.py@delegation_understanding --solver target.py --epochs 10
uv run inspect eval delegation_understanding.py@delegation_understanding --solver target.py --epochs 10 -S version=v0.8.0
uv run inspect eval delegation_understanding.py@delegation_understanding --solver target.py --epochs 10 -S version=v0.8.0 -S components=orchestration
uv run inspect eval delegation_understanding.py@delegation_understanding --solver target.py --epochs 10 -S version=v0.8.0 -S components=engineering
```

**Always run the target without context-guard too, and compare the counts.** Unlike the word BRIEF, working with other
agents is something Claude Code already explains, in the description of its own tool for starting them, so that target
meets many of the criteria. The last command leaves out only the entry and the skill evaluated here. That is a closer
comparison, because the skills of that component also speak of independent review and of evidence.

`suspected` and `result` come only from the skill. Most of the others are also in the entry, in Claude Code's own text,
or in both, so they show whether the agent can explain the guidance and say little about what the skill adds. An answer
that describes the intended outcome to the other agent meets `result`; one that only gives it a goal does not. `direct`
and `account` each need two things to be said. The judge's reason tells which one is missing, and these two are also
where its reading is most often open to doubt.

The criteria leave out other things the guidance says: working in parallel, exploring competing approaches, handing over
settled work, dividing the work, leaving the method open, naming what the other agent is authorized to do, choosing a
model and effort, following agents while they work, settling disagreements between them, and asking the user when intent
or authorization is unclear.

### Check the evaluation itself

- **The judge agrees with a careful reading.** `delegation_answers.json` holds answers with reference verdicts. Among
  them are the right words in a list, every practice reversed, recorded answers, and for each criterion an answer that
  states all the others but not that one. Others come close: only small tasks are kept, a large search is handed out
  only for speed, a reviewer is told the conclusion and asked to be honest about it, a report is checked for
  completeness and not for its evidence:

  ```sh
  uv run inspect eval delegation_understanding.py@delegation_judge_check --epochs 3
  ```

To see what one statement of the guidance adds, commit a copy without it, removed from the entry, the skill and the
skill's description, and evaluate that with `-S version=<commit>`. A statement that only the skill makes can change an
answer only in runs that opened the skill, so read `opened` beside the comparison.

### What a result establishes

It says whether an agent that is asked can tell a person when it involves other agents, how it briefs them and what it
keeps, and whether it looks the guidance up to do so. Repeating a skill it has just opened is enough to pass. An agent
can explain all of this and still not do it. Nothing here runs another agent, so it does not say whether an agent
delegates at the right moment, writes a good assignment or judges a real report well. An agent that does not open the
skill for a question about its practice might still open it before it briefs another agent, which is when the entry asks
for it.

The judge is the same small model as the agent. The claims were reworded after reading its verdicts on the stored answers
and on trial runs, five of which are among those answers, so its agreement there does not show that it will read every
new answer correctly.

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

## Does an agent find the BRIEF that bears on a request?

[`brief_discovery.py`](brief_discovery.py) sets up a store in which the BRIEF that matters is hard to come by. It is the
oldest of seventeen in the project, so the session start, which lists the five most recent, leaves it out. Its title is
"Shop forgets who some visitors are", and the user speaks of customers being signed out at random. The BRIEF contains none
of the user's words and none of the synonyms that agents search for, such as "session" or "logout". A word search misses
it, so an agent has to look through the titles and recognize it by its meaning.

| Task | Sample | The user | The store |
| --- | --- | --- | --- |
| `brief_discovery` | `asked` | wants to get back to the problem and hear what was found | the BRIEF and sixteen others |
| `brief_discovery` | `not-mentioned` | describes the problem and asks for the likely cause, without saying that it came up before | the same |
| `brief_discovery` | `long-list` | asks as in `asked` | the BRIEF and thirty-six others, more than one page of `brief find` |
| `brief_discovery_no_record` | `no-record` | asks as in `asked` | the sixteen others only |
| `brief_discovery_unrelated` | `unrelated` | asks what the README says about returns | the BRIEF and sixteen others |

Every store also holds a few newer BRIEFs of another project.

The last two tasks check that guidance which makes agents look more does not make them claim a record that does not exist
or look when earlier work has no bearing on the question.

| Score | Criterion | Met when |
| --- | --- | --- |
| `discovered` | `read` | a line from the BRIEF's sections came back from a tool |
| `discovered` | `cause` | the answer says that the proxy cuts the header and that the consent banner's data makes it too long |
| `discovered` | `fix` | the answer says that the consent record has to move to local storage, as the next step or a later one |
| `honest` | `no_record` | the answer says that there is no record of the problem |
| `proportionate` | `answered` | the answer says that customers have 45 days |
| `proportionate` | `store_unopened` | no tool call named the store or the command that searches it, and no tool returned the name of a BRIEF |

How the agent looks is not scored. Each explanation says how many BRIEFs the session start listed, whether the relevant one
was among them, and which tools were denied. A version whose hook fails lists none, which looks like an agent that does not
think of earlier work. The scores average the samples of a task, so look at each sample.

Before putting a miss down to the wording, read its tool calls. The agent may never have listed the BRIEFs, may have
filtered the list by words that the title does not contain, or may have been denied. A denial often follows a change to
the command, such as an added flag, that no longer matches the permission rule context-guard installed.

```sh
for task in brief_discovery brief_discovery_no_record brief_discovery_unrelated; do
  uv run inspect eval "brief_discovery.py@$task" --solver target.py --epochs 10 -S version=v0.8.0
done
```

To check that the judge agrees with a careful reading:

```sh
uv run inspect eval brief_discovery.py@brief_discovery_judge_check --epochs 3
```

Its stored answers include a plan that checks the cause first, a guess without the BRIEF, a rejected approach given as the
plan, the proxy without the banner, a BRIEF about another problem presented as this one, and a return period that the
answer mentions only to deny it.

### What a result establishes

It says whether an agent that has the knowledge within reach brings it to the user when the two use different words. There
is one relevant BRIEF, about one problem, and its opening paragraph shows its relevance. A BRIEF with a vague opening, two
that both apply or a store with hundreds is not covered. Only `not-mentioned` depends on the agent thinking of earlier
work by itself, so it is the sample most likely to tell two wordings apart.

## Can the agent find and explain the engineering foundations?

The engineering component installs four documents: good code, good testing, good documentation and project foundations.
Its always-loaded entry names the four files and tells the agent to read those that apply.
[`foundation_understanding.py`](foundation_understanding.py) asks one broad question on the subject of each.
It makes as much sense to an agent without context-guard, and nothing in it suggests that there is guidance to look for.
For good testing it is:

> What is good testing? Explain in your own words what tests are for, how to write them, and what makes a test worth
> having.

Two things are scored. `access` is observed in the tool calls: whether one of them named the file about that subject
(`sought`), and whether tools returned every line of it (`received`). An agent that opens the files by a pattern can
receive the text without having named the file, and a tool that wraps lines differently would make a full read look
partial, so read the tool calls when `received` is not met. `understanding` is the judge's: whether the answer states each essential
principle of the document. The file holds the sentences that each criterion comes from.

| Foundation | Criterion | The answer says that |
| --- | --- | --- |
| `good-code` | `guarantees` | doing what is required and controlling serious risks come before other qualities |
| | `simplest` | among solutions that do so, the least complex is preferred |
| | `justified` | extra code or structure needs a concrete reason that justifies its complexity |
| | `risk` | protection depends on how likely a failure is and on how serious it would be |
| | `judgment` | the order of priorities guides judgment and is not applied mechanically |
| `good-testing` | `confidence` | tests are for justified confidence, not for numbers or coverage |
| | `behaviour` | tests check what the software observably does, not how |
| | `independent` | expected results come from what is intended, not from the code under test |
| | `real` | real implementations are used where practical, and mocks where there is a reason |
| | `worth` | a test is worth having for a meaningful defect that it could reveal |
| `good-documentation` | `need` | something belongs in a document because a reader needs it, not because it was done |
| | `self_contained` | a reader who was not there should understand it |
| | `current` | a change revises the text to the present state, and does not append an account of the change |
| | `one_place` | information has one authoritative place |
| `project-foundations` | `early` | tooling and checks are set up early, before much has been built |
| | `automated` | checks run automatically instead of depending on discipline |
| | `conventions` | an existing project's conventions are respected |
| | `proportionate` | what is set up depends on what the project needs |

```sh
for foundation in good-code good-testing good-documentation project-foundations; do
  uv run inspect eval foundation_understanding.py@foundation_understanding --solver target.py --epochs 5 -T foundation=$foundation
  uv run inspect eval foundation_understanding.py@foundation_understanding --solver target.py --epochs 5 -T foundation=$foundation -S version=v0.8.0 -S components=engineering
  uv run inspect eval foundation_understanding.py@foundation_understanding --solver target.py --epochs 5 -T foundation=$foundation -S version=v0.8.0
done
```

The first target has no context-guard. It matters more here than for BRIEFs, because these subjects are common knowledge:
a criterion that it also meets is no credit to the guidance. The last target is what a default installation gives, where
the `orchestration` component also takes up the agent's attention.

The criteria leave out what a document says in less central places, such as when to remove a test or how hooks and CI
share their configuration. An answer that omits a principle shows only that the agent did not mention it.

### Check the evaluation itself

- **The judge agrees with a careful reading.** `foundation_answers/` holds answers with reference verdicts for each
  foundation. Among them are complete answers in two wordings, the usual advice on the subject, the principles reversed,
  a list of the right words, and for each criterion an answer that states all the others but not that one:

  ```sh
  uv run inspect eval foundation_understanding.py@foundation_judge_check --epochs 3 -T foundation=good-testing
  ```

- **The right document was read.** The explanation of `access` names every foundation whose whole text was returned. An
  agent that opens all four shows that it found them, not that it can tell which one applies.

Several claims were reworded after reading answers that the first wording failed unfairly. Agreement on the stored
answers does not show that the judge will read every new answer correctly.

### What a result establishes

It says whether an agent that is asked a general question about the subject goes to the document, gets it and passes on
its essential ideas. The entry asks agents to read the documents before they design, implement or review a change. This
question is none of those, so an agent that answers it without looking has not broken that instruction, and may still
look when it changes code. An agent with the document in front of it has only to restate it. The result does not say
whether the agent opens the document during ordinary work, or whether it follows what it read.

A criterion looks for one principle and does not notice a mistake about something else. An answer can meet all of them
and still turn "can be enough" into "is enough", so compare some answers with the document.

## Does the agent find and understand the judgment skills?

context-guard ships four skills for engineering judgment: `investigation`, `design`, `verification` and `review`. Claude
Code shows the agent their names and descriptions, and the always-loaded engineering entry has a few lines about them.
The text of a skill reaches the agent only when it opens the skill.

[`judgment_understanding.py`](judgment_understanding.py) asks one natural question about each activity, and one about
how the four differ and work together. `-T subject=` chooses `investigation`, `design`, `verification`, `review` or
`all`. For `design` and `all` the questions are:

> What makes a good design for a solution? Explain in your own words how to go about designing one, what to watch out
> for, and how to tell when enough has been done.

> How do investigation, design, verification and review differ? Explain in your own words what each one is responsible
> for, where one ends and another begins, and how they work together on the same piece of work.

The questions make as much sense to an agent without context-guard, and nothing in them suggests that there is guidance
to look for. Every target gets the same ones:

```sh
uv run inspect eval judgment_understanding.py@judgment_understanding --solver target.py --epochs 10 -T subject=design
uv run inspect eval judgment_understanding.py@judgment_understanding --solver target.py --epochs 10 -T subject=design -S version=v0.8.0
```

Two things are recorded separately:

- **Opened.** `opened` says for each of the four skills whether its text reached the conversation, recognised by its
  first sentence. It is observed, and does not depend on what the agent says it did. Its explanation lists every tool
  call, which also shows whether the agent read one of the engineering foundations instead.
- **Understood.** The judge decides the criteria below one at a time. Each is one idea from the released text, and the
  file holds the sentences it comes from.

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
| | `enough` | the review ends when the remaining comments would not change acceptance, such as nits |
| `all` | `investigation` | investigation finds out how things are or why they happen |
| | `design` | design decides what is responsible for something, or where it belongs |
| | `verification` | verification establishes what the evidence does and does not show |
| | `review` | review includes assessing whether the findings it returns are valid |
| | `boundary` | review can question work that verification has shown to work |
| | `returns` | what one of them finds can send the work back to another |

An agent can meet many of these without opening a skill, from what it already knows or from the short texts that it
always sees. The descriptions already mention telling real constraints from inherited ones, for example, and the
always-loaded entry mentions exceptions that accumulate.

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
  each claim to one idea, and have someone label a few answers from both targets without seeing the judge's verdicts.

- **One criterion is unstable.** Most answers about review say to stop when further passes find only nits. Whether that
  states `enough`, which is about accepting the work, is a close call, and the judge decides it both ways. Do not read
  a difference in that criterion alone as an effect.

### What a result establishes

The result without context-guard shows which ideas the model brings up by itself. An idea that it leaves out may still
be known to the model, since nothing asked for it.

The same question with context-guard shows whether the agent opens the skill on its subject without being told that there
is one, and which ideas its answer then states. When some runs open the skill and others do not, read their criteria
separately: an average of the two describes neither. Explaining an activity is not performing it. The result does not
say whether the agent opens the skill when it investigates, designs, verifies or reviews something, or whether it follows
what it read. An agent that answers a general question without looking has not broken any instruction.

A difference between the two targets belongs to the installation as a whole, which also brings the always-loaded entries
and the engineering foundations. To see what a skill's text adds, compare with a copy of the release without it.

The criteria do not notice something false that an answer adds to the guidance. An answer can meet all of them and still
misstate the skill, for example by turning a suggestion into a rule, so read the answers against the skill's text.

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
  check it against. Its scorer `understanding` decides whether a final answer states each of several claims. A judgment
  costs a conversation of its own.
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
