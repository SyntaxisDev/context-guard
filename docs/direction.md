# Product direction

This page states what context-guard is for, what it currently provides, and the principles
that guide its evolution. It separates implemented capabilities from intended direction.
Current behaviour is specified in [architecture.md](architecture.md), the runtime pages and
[distribution.md](distribution.md); contributor rules are in [AGENTS.md](../AGENTS.md) and the
engineering foundations in [content/engineering](../content/engineering/). This page does not
repeat them and is not a backlog.

## Purpose

context-guard helps agents deliver reliable value at the lowest justified total lifecycle
cost. That cost includes tokens and model choice, but also wall-clock time, human
supervision, coordination, retries, review, integration, maintenance, and the strategic
context an orchestrator spends on work it could have delegated. Context preservation is a
means to that end, not the goal.

Success is measured by reliable outcomes and sustained productivity, not by any single
proxy: fewer tokens, more delegation, more tests or more automation can each make the whole
worse. Choices weigh the whole system, including runtime friction: two runtimes with the same
declared capability can still differ in authorization prompts, wake-ups, result delivery and
recovery, and those differences change the effective cost.

The tool should help with ordinary engineering work, not only unusually long agent tasks.

## Capability layers

The layers below describe responsibilities, not a directory or package structure.

| Layer | Responsibility | Status |
| --- | --- | --- |
| Context infrastructure | Context warnings, BRIEFs, session context and recovery, delivery of subagent results and runtime adapters. | Implemented for the runtimes whose hooks can carry it, with gaps declared in the [feature registry](feature-registry.md); Grok Build gets BRIEFs through the skill only. |
| Orchestration | When to delegate, task shape and briefs, choice of model and effort, isolation, recovery, and the orchestrator's ownership of integration and the final result. | Implemented as the persistent entry and the `delegation` and `brief` skills, on top of each runtime's own agents. |
| Engineering foundations | Principles for code, testing and documentation; project foundations; a technical debt decision framework. | Partly implemented. The code, testing and documentation principles and the project foundations are authoritative in `content/engineering/`, read by contributor guidance, and installable on their own with `install --component engineering` on every runtime (plugin-only installs do not deliver them). The technical debt framework is intended. |
| Engineering capabilities | Reusable judgment and procedures for investigation, design, verification, review, architecture and documentation review, planning, implementation and integration, deferred work, and agent guidance review. | Partly implemented. The `investigation`, `design`, `verification` and `review` skills ship with the engineering component and are delivered by script installs on every runtime; plugin-only installs do not deliver them. The others are intended. The `delegation` skill covers how such work is handed to an agent. |

### Engineering foundations

The shipped foundations are established principles, not a new manifesto, and change only through
the review that applies to all shipped content. The priority order in
[good-code.md](../content/engineering/good-code.md) and its proportionality rules stay.
context-guard's contributor guidance reads these files directly and adds only project-specific
rules; it is not shipped to users.

The intended technical debt framework weighs consequences (impact, recurring interest,
propagation, exposure, repair and opportunity cost) rather than numerical scores, and makes
deferral a recorded decision with a reconsideration trigger. Debt does not automatically expand
a task's scope, and a convention that spreads debt is corrected at its source. GitHub issues are
context-guard's deferred-work register and GitHub milestones track active
[milestones](#milestones). BRIEFs carry the continuity of work across sessions, and `AGENTS.md` and the
architecture documents are not backlogs.

### Engineering capabilities

Capabilities are responsibilities, not one skill each and not mandatory stages for every task, and
they work without delegation or specialized agent identities. They use the existing skill
format, loaded on demand rather than growing the persistent guidance, and stay within the
8,000-byte shipped skill limit that the render tests enforce.

A skill has no required section order. Its description says when to use it, and instructions with serious
consequences, such as limits on authority or on shared and live systems, are stated plainly at the decision
they govern, so that a reader cannot miss them.

Implemented: `investigation`, `design`, `verification` and `review`, installed by the engineering
component in each runtime's native skills directory, with a short activation section in the
engineering instruction entry. Intended, following observed need: architecture and documentation
review, planning, implementation and integration, deferred work and agent guidance review.

What is established is availability and native discovery of the four skills. Their effect on
agent behaviour is unproven. Behavioural evaluation is a later [milestone](#milestones),
[#61](https://github.com/SyntaxisDev/context-guard/issues/61); resource accounting waits for a
concrete question and a measurement method that can answer it.

## Independent and modular adoption

Accepted direction: one source repository delivers engineering, orchestration and continuity
capabilities that users adopt independently or together. Engineering principles and reusable
knowledge have one authoritative source in `content/`, and context-guard's own contributor
guidance consumes it. Portable content stays useful without hooks or delegation
wherever its responsibilities allow.

Today, infrastructure and orchestration ship together for each runtime. Modularity is partial:
configuration toggles such as `brief_list` and `brief_access`, and Codex and
Genie plugins that work without their optional instruction entry and BRIEF access. Content packs, per-pack policy composition and
pack selection are not implemented. Their boundaries follow capabilities that actually ship, not
the layer table, and every pack combination multiplies the five-runtime verification matrix, so
packs must earn that cost.

Runtime-specific mechanisms stay in adapters, and shared meaning stays in `content/` and `core/`
([runtime parity](../AGENTS.md#runtime-parity)). Personal and organizational instructions,
policies and standing authorizations belong to the user. context-guard grants no authority.

## Static guidance and dynamic runtime

Accepted direction, implemented for the engineering foundations and skills and for the persistent
orchestration and continuity entry:

- Static engineering and orchestration guidance reaches agents through each runtime's native
  instruction mechanism: an owned drop-in file where the runtime supports one, otherwise a small,
  reversible integration with a user-owned instruction file. The native entry stays concise and
  refers to managed resources installed under `~/.context-guard`, which the agent reads when the
  guidance applies, rather than inlining all of them.
- Skills are discovered and invoked natively.
- Hooks deliver dynamic information and lifecycle events: context warnings,
  BRIEF lists and pointers, update notices, and delivery of subagent results.
- Installation preserves user-owned files, valuable user state and security boundaries, and
  remains reversible.

Today, script installs on every runtime deliver the orchestration entry and the engineering foundations
as native instructions, and the four engineering skills in the native skills directory; hooks inject no
static guidance on any path. Plugins cannot ship instruction files, so they offer once, with the user's
consent, a command that installs the entry
([Persistent guidance](architecture.md#persistent-guidance)). Claude CoWork reads no user rules, so it gets
skills and hooks only.

Native delivery, model retrieval of a referenced file and behavioural application are separate
guarantees. Isolated verification against a mock model endpoint observed static instructions
delivered to the primary agent and re-injected after automatic compaction on Codex, Genie and
Copilot CLI, and found that none of the three expands absolute `@` imports, which Claude Code
documents. An explicit instruction
to read a referenced file works on every runtime but depends on the model following it. Delivery
to subagents differs by runtime and agent type. That verification tooling is not part of this
repository.

## Evidence-driven evolution of guidance

Guidance improves through a feedback loop: guidance, execution, observed outcomes and operator
corrections, assessment, a change at the right layer, verification.

- A repeated correction may indicate a missing principle, weak procedural guidance, a stale
  convention, a module that never loaded, unreliable model compliance, or a rule that needs
  deterministic enforcement instead of prose. Find the cause and change its owner rather than
  appending another paragraph to an always-loaded file.
- Guidance has a context cost and accumulates debt. Remove duplicate, contradictory, stale or
  overly specific text.
- Distinguish universal principles, project conventions, temporary exceptions and one-off
  preferences. Agents never expand their own authority, weaken security boundaries or promote a
  task-specific request to global policy. Guidance changes go through the normal review and
  authorization model.
- Guidance covers everything agents decide from: policy, skills, hooks, project guides and
  tooling. The intended agent guidance review capability starts as a bounded review mode, not
  self-modification.
- Structural tests, representative measurements, native delivery and model compliance are
  different kinds of evidence. A passing replay does not show that a model received or followed
  the text. Claims say which kind of evidence supports them.

## Incremental development, distribution and acceptance

Work is done when it delivers operational value. A repository change, a packaged artifact, an
active installation and guidance that agents actually load in a fresh session are distinct
states; validate at the boundary that owns each guarantee.

- Publish independently useful increments rather than waiting for the full direction; a cohesive
  change can be developed together and still published as independently reviewable parts.
- Releases need a version that changes whenever shipped content changes, traceability to a clean
  revision, and a supported update path for each runtime, preferring runtime-native mechanisms
  over a custom updater. Updates happen only with the user's consent and preserve settings,
  BRIEFs and user edits. Releases are published from `main` through Release Please and an
  attested release workflow, and the `marketplace` branch is generated from the release assets
  ([distribution.md](distribution.md#releases)). Script installs whose source is a GitHub checkout
  check for and apply published releases with the kit's `update` command
  ([distribution.md](distribution.md#updating-script-installs-from-a-published-release)). Plugins
  use their host's marketplace update first, then the runtime-specific steps on the runtime pages,
  such as a restart or a hook review
  ([distribution.md](distribution.md#marketplace-branch)).
- A release delivers something users can install and use. Shipped content that no installation
  delivers yet waits for the increment that does.

## Milestones

Product outcomes, in intended order except that behavioural evaluation (8) comes before runtime
modernization (7), so that its evidence can inform it. They are not pull request boundaries or a schedule;
active milestones and their work are tracked as GitHub milestones and issues.

1. **Authoritative engineering foundations.** The engineering principles and project foundations
   live in `content/`, and context-guard's contributor guidance reads them directly.
2. **Independently adoptable engineering foundations.** Users install them through managed
   native integration, without hooks or delegation. Delivered for script installs on every runtime;
   what is verified for each runtime is on its page.
3. **Engineering capabilities.** Judgment skills derived from established engineering practice
   and observed engineering outcomes. Delivered for script installs on every runtime: `investigation`,
   `design`, `verification` and `review`, installed with the engineering component. Their effect
   on agent behaviour is unproven; evaluation is deferred ([Engineering
   capabilities](#engineering-capabilities)).
4. **Static orchestration guidance.** Delivered: persistent orchestration and continuity guidance is one
   native instruction entry on every runtime, installed by script installs and, with consent, by a plugin
   helper; procedure lives in the `delegation` and `brief` skills, and hooks keep only dynamic
   information and lifecycle events. Whether it changes agent behaviour is unproven; evaluation is
   deferred ([Engineering capabilities](#engineering-capabilities)).
5. **Task-driven orchestration.** Delivered: delegation is driven by the task rather than fixed agent
   identities. context-guard ships no agents, model tiers or execution settings; the `delegation` skill guides
   the use of each runtime's own agents, models and effort levels. Whether it improves outcomes is
   unproven; evaluation is deferred ([Engineering capabilities](#engineering-capabilities)).
6. **Continuity and lifecycle.** BRIEFs, resuming work (including native transcript exports as a
   source), advisory context management and the lifecycle of operational data, with technical debt and
   deferred-work management and agent guidance review. BRIEFs are delivered, and the `brief` skill also asks the
   agent to bring a person up to speed when they invoke it; whether agents do so is unproven until milestone 8.
   Technical debt management comes next, then agent guidance review.
7. **Runtime modernization and operational acceptance.** Each adapter uses current native interfaces,
   justifies its complexity, reaches the best practical parity and is accepted in real use, with
   capabilities the runtime fulfils natively distinguished from missing functionality.
8. **Behavioural evaluation.** Evidence on whether the shipped guidance improves agent behaviour, and a
   regression capability that stays maintainable as models change.
   ([#61](https://github.com/SyntaxisDev/context-guard/issues/61)).
9. **Product review and v1 readiness.** A final independent product review, simplification and
   readiness for v1.

Resource accounting waits for a concrete question that justifies its cost.
