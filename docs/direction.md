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
| Context infrastructure | Context warnings and the pre-compaction block, handoffs, session context and recovery, subagent tracking and result delivery, runtime adapters and the optional runner. | Implemented for all five runtimes, with gaps declared in the [feature registry](feature-registry.md). |
| Orchestration | Delegation policy, roles with capabilities and model tiers, briefs, isolation, recovery, and the orchestrator's ownership of integration and the final result. | Implemented as the shipped policy, roles and the `delegation` and `handoff` skills. |
| Engineering foundations | Principles for code, testing and documentation; project foundations; a technical debt decision framework. | Partly implemented. The code, testing and documentation principles and the project foundations are authoritative in `content/engineering/` and read by contributor guidance; packages include them, but no installation delivers them to users yet. The technical debt framework is intended. |
| Engineering capabilities | Reusable procedures for investigation, testing review, architecture and documentation review, planning, implementation, review and integration, deferred work, and agent guidance review. | Intended. The `delegation` skill's modes and the shipped roles cover how such work is dispatched; no standalone engineering procedure ships. |

### Engineering foundations

The shipped foundations are established principles, not a new manifesto, and change only through
the review that applies to all shipped content. The priority order in
[good-code.md](../content/engineering/good-code.md) and its proportionality rules stay.
context-guard's contributor guidance reads these files directly and adds only project-specific
rules; it is not shipped to users.

The intended technical debt framework weighs consequences (impact, recurring interest,
propagation, exposure, repair and opportunity cost) rather than numerical scores, and makes
deferral a recorded decision with a reconsideration trigger. Debt does not automatically expand
a task's scope, and a convention that spreads debt is corrected at its source. context-guard has
no deferred-work register yet; handoffs serve as the interim record. `AGENTS.md` and the
architecture documents are not backlogs.

### Engineering capabilities

Capabilities are responsibilities, not one skill each and not mandatory stages for every
task. They use the existing skill format: triggers and hard rules first, loaded on demand
rather than growing the always-loaded policy, and within the 8,000-byte shipped skill limit
that the render tests enforce. Investigation and testing review procedures come first; the
others follow observed need. Behavioural
evaluation and resource accounting wait for a concrete question and a measurement method
that can answer it.

## Independent and modular adoption

The intent is that users can adopt the context infrastructure alone, the complete stack, or
individual principles, skills and references. Portable content should stay useful without
hooks wherever its responsibilities allow.

Today, infrastructure and orchestration ship together for each runtime. Modularity is partial:
configuration toggles such as `handoff_list`, `handoff_access` and the runner, and Codex and
Genie plugins that work without their optional role agents and handoff access. Content packs, per-pack policy composition and
pack selection are not implemented. They are built when real shipped content and adoption needs
justify them, not to realize the layer table. Every pack combination multiplies the
five-runtime verification matrix, so packs must earn that cost.

Runtime-specific mechanisms stay in adapters, and shared meaning stays in `content/` and `core/`
([runtime parity](../AGENTS.md#runtime-parity)). Personal and organizational instructions and
authorization boundaries belong to the user. context-guard grants no authority.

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
- Guidance covers everything agents decide from: policy, skills, roles, hooks, project guides and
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
  handoffs and user edits. A single version source with a versioning policy, consistent package
  metadata, build identity (commit and clean or dirty state) in every package and kit install,
  release automation (release intent in Conventional Commits pull request titles, Release Please
  release pull requests, checked publication of clean, reproducible builds) and update notices for the script-installed
  kit exist ([distribution.md](distribution.md#releases),
  [architecture.md](architecture.md#install-engine)), and a generator that turns the release assets
  into one combined marketplace tree for a `marketplace` branch. No release has been published; that
  branch is not yet published automatically; release signing and attestation are not implemented; and native
  update discovery and documented plugin update and recovery paths for every runtime do not exist
  yet. They are the next prerequisite before shipping new engineering content.

## Strategic priorities

Intended direction in priority order; none of it is implemented, and it is not a schedule or
implementation plan:

1. Release identity and the update lifecycle for all five runtimes.
2. Engineering foundations shipped from established principles, with the technical debt reference
   and an owner for deferred work.
3. Investigation and testing review capabilities, validated on real work; further capabilities,
   including agent guidance review, as evidence warrants.
4. Modular distribution, as content and adoption needs become concrete.
5. Behavioural evaluation and resource accounting, when a concrete question justifies the cost.
