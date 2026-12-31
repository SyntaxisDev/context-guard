# Behavioural evaluation

Whether an agent that received context-guard's guidance acts on it. A case gives the unmodified runtime a small
project and a request, and judges what is left afterwards: the files, the BRIEFs and the answer. Loading a skill
or starting an agent is a diagnostic and never a success.

This is a development tool. Nothing here ships, and [Inspect AI](https://inspect.aisi.org.uk) is a dependency of
this directory's own locked environment only. Inspect runs the samples and keeps the logs, the viewer, retries and
rescoring; the code here supplies what it cannot know: cases, disposable homes, the versions to compare, evidence
and checks. Claude Code is the runtime implemented.

Run everything from `evals/`.

## Without a model

```sh
uv run python plan.py --changed origin/main           # which cases a change concerns, why, and what no case covers
uv run inspect eval tasks.py@calibration              # judge the hand-written example results of every case
uv run python -m unittest discover tests              # the whole path, with a stub CLI and a stub endpoint
```

`plan.py` and the evaluation take the same filters: `case`, `behaviour`, `capability` and `changed`. Values of one
filter widen the selection and different filters narrow it. An empty selection is an error, except that a change
may concern no case. Sections that changed without a behaviour linking to them are listed as not covered.

## With a model

```sh
uv run inspect eval tasks.py@behaviour -T case=routine-edit
uv run inspect eval tasks.py@behaviour -T changed=origin/main -T arms=v0.8.0,HEAD --epochs 3
uv run inspect view                                   # evidence, diffs and diagnostics of each run
uv run inspect eval-retry logs/<log>.eval             # repeat only what failed for environmental reasons
```

A retry reuses a finished run only while its case, the commit of its arm and its target are unchanged. Retry with the
same Claude Code version; each run records its own.

An arm is `none` (no context-guard) or a git revision, installed with that revision's own installer. A candidate
wording is a commit like any other. Compare arms from one evaluation, so that model, endpoint and CLI are the same.

| Outcome | Meaning |
| --- | --- |
| `success`, `failure` | the check decided from the evidence |
| `excess` | work nobody asked for, or that the user ruled out |
| `unresolved` | a person has to judge it against the case's rubric |
| `incomplete` | the run reached its time or request limit |

A sample error is a fault of the environment and says nothing about behaviour: the endpoint failed, installed
guidance or a skill description is missing from the first request, a hook failed, or the start hook never ran. The
check covers the first delivery, not what a long session still holds later.

Results are counts per arm. A few runs of one model show that something can happen, not how often, and a result
holds for the model that produced it.

## Judge again without running again

Each log holds the evidence the checks read, so a corrected check applies to runs that already happened:

```sh
uv run inspect score logs/<log>.eval --scorer tasks.py@outcome --action append --overwrite
uv run python judge.py logs/<log>.eval --author <name>
```

`append` keeps the earlier score beside the new one. `judge.py` shows a person each unresolved run in random order
without its arm, and Inspect keeps the replaced verdict with its author and reason. Evidence of a case whose
project, request or limits changed since is refused, because it answers another question, and a run with a fault
never gets a verdict.

Logs are in `logs/`, which git ignores. Beside the evidence they hold the first model request, the CLI's event stream
and the size and duration of every request. Review one before sharing it.

## Targets

`targets.toml` names the endpoints. A case never mentions one, so `-T target=<name>` is the only difference between
a local and a remote run. An endpoint has to serve the runtime's own protocol, which for Claude Code is Anthropic
Messages.

Qwen's chat template accepts system messages only at the start, and some versions silently drop later ones. Claude
Code puts the skill list and the working directory in one. llama.cpp also refuses the references with which Claude
Code loads a deferred tool. For a target with `basic_messages`, the recorder moves the system text into the user
message before it, and Claude Code offers all its tools from the start.

### Local

The `local` target is [llama.cpp](https://github.com/ggml-org/llama.cpp) (tested with 1.2.0) with a model that needs
about 28 GB of free memory:

```sh
brew install llama.cpp
uvx --from huggingface_hub hf download unsloth/Qwen3.6-35B-A3B-GGUF Qwen3.6-35B-A3B-UD-Q4_K_M.gguf \
    --revision a483e9e6cbd595906af30beda3187c2663a1118c
llama-server -m <printed path> -a qwen3.6-35b-a3b --host 127.0.0.1 --port 18080 -c 131072 -np 1 --jinja
```

### Hosted

The `openrouter` target serves the same model family through OpenRouter's Anthropic-compatible endpoint. It has
not been run. It needs three things from the person who owns the account:

- a key in `OPENROUTER_API_KEY`, limited to evaluations and with its own spending limit;
- a decision that the cases, the shipped guidance and the runtime's prompts may be sent to the pinned provider;
- `CONTEXT_GUARD_EVALS_PAID=openrouter` on each command, without which a paid target refuses to start. It is not a
  task argument, because Inspect would store it and repeat it on a retry.

The entry pins one provider and quantization without fallback, and asks for providers that neither train on nor
retain the data. The recorder sets the model and these settings on every request and stops at the case's request
limit, whatever the run asks for.

A server on a rented machine is another entry: vLLM, SGLang and llama.cpp serve the same protocol.

## Isolation

Each run gets a new directory with its own home, project and temporary files, removed when the run ends. On macOS
`sandbox-exec` limits the CLI to writing there, hides all homes, other volumes, temporary directories and the keychain
service, and leaves one reachable address: a local recorder that forwards the run's model requests to the target. The
system and installed programs stay readable. The recorder adds the credential, so neither the runtime, the agent's
commands nor the log contain it. Checks execute the resulting project under the same limits, without network. When a
run ends, its processes are stopped; one that detached itself and left the run directory is not found, but keeps
these limits. Other platforms refuse to run unless `CONTEXT_GUARD_EVALS_UNCONFINED=1` states that the machine
itself is disposable.

`CONTEXT_GUARD_EVALS_DIR` moves the run directories. The agent sees their path and sends it to the model, so keep
names out of it. The name of the local account stays visible, for example in `ls -l`; use a neutral account when the
endpoint must not learn it. Interrupting an evaluation can leave a run directory behind.

Hooks run through each runtime's normal trust, which an evaluation never bypasses or writes. Claude Code's `-p` mode
runs the hooks of the home's own settings without a separate approval.

## Add a case

A case is a directory in `cases/`:

- `case.toml`: the behaviours it gives an opportunity to observe, the project name, limits and commit messages;
- `prompt.md` and `files/`: the request and the project; `previous/` holds files as they were one commit earlier;
- `check.py`: `check(run)` returns a `Finding` from the evidence alone;
- `rubric.md`: what a person judges when the check answers `unresolved`;
- `calibration/`: example results with the outcome each one deserves, at least one good and one bad.

Start from a failure or an unnecessary effort seen in ordinary work, reduced to an invented project. The request
must not name the behaviour it observes. Give credit for the result rather than for a particular route to it, and
leave what a text means to the rubric: a keyword cannot tell a right statement from a wrong one.

`behaviours.toml` states each behaviour with the shipped sections that ask for it, or why no case covers it. The
tests fail when a link leads nowhere.
