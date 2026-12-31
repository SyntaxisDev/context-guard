# Behavioural evaluation

The unit and conformance tests show which guidance context-guard constructs and installs. They cannot show whether an
agent receives it or what the agent then does. An evaluation gives a real, unmodified Claude Code session a small project and a request, once
with context-guard and once without, and judges what each session leaves behind.

This directory is a development tool with its own locked environment. Nothing in it ships. It needs macOS, whose
sandbox confines the sessions, with Apple's command line developer tools and `uv`. Run every command from `evals/`.

| Word | Meaning |
| --- | --- |
| case | a request, the project it is about and a check of the result, in `cases/<name>/` |
| criterion | one thing the check judges; a case usually has several |
| arm | the version of context-guard in a session: `none`, or a git revision such as `v0.8.0` or `HEAD` |
| target | the model endpoint that answers the session, from `targets.toml` |
| run | one session: one case, one arm, one target |

The one case here, `example`, asks for a one-line fix. It exists to test this tool and to be copied. It observes no
guidance, so its results say nothing about context-guard.

## Try it without a model

```sh
uv run python -m unittest discover tests
```

This takes two to three minutes and makes every step happen with a stand-in for Claude Code and for the model: installing
an arm, confining the session, recording it, judging, comparing, retrying and judging again. It also checks every
case against its own example results. CI runs the same command, and nothing in it can cost money.

## Run an evaluation

You need [Claude Code](https://code.claude.com/docs) on your `PATH` and a target. Claude Code does not have to be logged
in, but it has to be the native installation, a single executable: a session can read that file and nothing beside it.
The `local` target is free. It is [llama.cpp](https://github.com/ggml-org/llama.cpp) with a 22 GB model that needs about
28 GB of free memory:

```sh
brew install llama.cpp
uvx --from huggingface_hub hf download unsloth/Qwen3.6-35B-A3B-GGUF Qwen3.6-35B-A3B-UD-Q4_K_M.gguf \
    --revision a483e9e6cbd595906af30beda3187c2663a1118c
llama-server -m <printed path> -a qwen3.6-35b-a3b --host 127.0.0.1 --port 18080 -c 131072 -np 1 --jinja
```

Then, in another terminal:

```sh
uv run inspect eval evals.py -T cases=example --epochs 3     # three runs with and three without context-guard
uv run python compare.py                                     # what they concluded
uv run inspect view                                          # everything about each run, in a browser
```

[Inspect AI](https://inspect.aisi.org.uk) schedules the runs and keeps the logs, in `logs/`, which git ignores. It
passes `-T` options to the task in `evals.py`:

| Option | Meaning | Default |
| --- | --- | --- |
| `-T cases=<names>` | names or globs, separated by commas; `'*'` selects all | required, unless `changed` is given |
| `-T changed=<revision>` | keep only cases that changed since then, or whose guidance did | all |
| `-T arms=<arms>` | what to compare, separated by commas | `none,HEAD` |
| `-T target=<name>` | the model endpoint | `local` |
| `--epochs <n>` | runs of each case and arm | 1 |

An arm is installed from its commit, so commit a wording before you evaluate it. A selection that matches no case is
an error that lists the cases.

## Read the results

`compare.py` prints a table for each case. This one is from two runs of the example per arm with the local model:

```markdown
## example

Claude Code 2.1.352, target local (qwen3.6-35b-a3b, settings 5ab3caa0), case 55788010, runner 7db420b9

- fixed: The total includes every item of an order.
- contained: Nothing changed besides the module and its tests, and no BRIEF was written for a one-line fix.

| | none | v0.8.0@d669845 |
| --- | --- | --- |
| runs | 2 | 2 |
| without a verdict | 0 | 0 |
| **fixed** | 2 met | 2 met |
| **contained** | 2 met | 2 met |
| stopped early | - | - |
| requests, median | 6 | 6.5 |
| agents, median | 0 | 0 |
| seconds, median | 52 | 60 |
| output_tokens, median | 573 | 661 |
```

Each criterion is `met`, `not met` or `undecided`. `undecided` means that the check cannot tell and a person has to
read the run. Criteria stay apart on purpose: a correct result does not hide needless work, and the reverse.

- **Without a verdict** counts runs that say nothing about behaviour, with the reason below the table. Either the
  environment failed, the run was interrupted, or the case has changed since the run. The environment failed when the
  session ended in an error, the last model request failed or its reply was cut off, guidance is missing from the
  first request for an answer, a hook failed, or context-guard reached the arm `none`.
- **Stopped early** counts runs that reached the case's time or request limit. They are still judged on what they
  left, so read a `not met` beside a limit as "not within the limit".
- **Medians** describe effort. They help to explain a verdict and never decide one.

Runs share a table when the log records the same conditions for them: the case, the settings of the target other
than `paid` and `key_env`, the Claude Code version and the code that performs runs. The line above a table identifies
them. Other conditions give another table, also when you compare several logs:
`uv run python compare.py logs/<a>.eval logs/<b>.eval`. Logs that judge the same run with different checks are refused,
because no order between them is known. What the log cannot record is under [Limits of the tool](#limits-of-the-tool).

Before you conclude anything, repeat the runs and read some of them. A difference in a few runs of one model shows
what can happen, not how often, and holds for the model that produced it. A small local model can also miss
something for reasons that no guidance would change.

## Continue from a log

```sh
uv run inspect eval-retry logs/<log>.eval                                                   # repeat only failed runs
uv run inspect score logs/<log>.eval --scorer evals.py@check --action append --overwrite    # judge again
```

A log holds the evidence the check reads, so a corrected check applies to finished runs without a model. `append`
keeps the earlier verdicts beside the new ones, and `compare.py` shows the latest. Evidence is refused when the case's
request, project or limits have changed, because it answers another question.

A retry repeats the original options and reads the case and the target as they are now, so changed settings give the
repeated runs a table of their own. A paid target needs its authorization again.

Review a log before you share it. It holds the complete session, including the first model request.

## Add a case

Copy `cases/example` and change each part:

- `prompt.md` is the request. It must not name the behaviour the case observes.
- `files/` is the project the agent works on. Invent it: the repository is public.
- `case.toml` holds the name of the project's directory, the limits, a description of each criterion, and the
  `guidance` whose effect the case observes, as repository paths. A change to that guidance selects the case.
- `check.py` defines `check(run)`, which returns a `Finding` for each criterion. It reads only the `Evidence`
  ([evidence.py](evidence.py)): the text files before and after, the answer, the tool calls, the BRIEFs and why the
  run stopped. A link, a binary file and one over 200 kB appear as a note. Permissions, empty directories, git's own
  files and compiled Python do not appear. `run.python` executes the resulting project, confined.
- `examples/` holds results you write by hand, each with the verdicts it deserves. Every criterion needs examples
  with different verdicts. This is how a check is tested, so include a wrong result that looks right.

Then run the tests above, and the case itself a few times.

A good case starts from a failure or a needless effort seen in real work. Decide before you read any result which
decision the case should inform. Judge the result rather than the route: that a skill was loaded is not a success.
Prefer running the project to searching text for a keyword, which cannot tell a right statement from a wrong one, and
answer `undecided` when only a reader can tell.

## Add or change a target

An entry in `targets.toml` is all it takes. The endpoint has to serve the Anthropic Messages protocol, as llama.cpp,
vLLM and OpenRouter do, and the model has to call tools.

| Field | Meaning |
| --- | --- |
| `base_url`, `model` | where requests go and the model they ask for |
| `paid` | `true` when requests cost money |
| `parallel` | how many runs may use it at once |
| `accepts_later_system_messages` | see below |
| `key_env` | the environment variable that holds the credential, if it needs one; the address then has to be `https`, except on this machine |
| `body`, `environment` | settings added to every request, and variables for Claude Code |

**Check `accepts_later_system_messages` before you trust a new target.** Claude Code sends the list of skills in a
system message after the first user message. Some chat templates, Qwen's among them, drop such a message without an
error, and the agent then never learns that the skills exist. Ask the endpoint for something that only such a message
says:

```sh
curl -s <base_url>/v1/messages -H 'content-type: application/json' -d '{"model": "<model>", "max_tokens": 3000,
  "messages": [{"role": "user", "content": "What is the name of the ship?"}, {"role": "system", "content": "The ship is called Zebra 41."}]}'
```

If the answer lacks the name, or the request fails, use `false`. The text then travels in the user message before
it. No later check would notice a wrong `true`, because a run only shows what the endpoint received.

**A paid target** refuses to start unless `CONTEXT_GUARD_EVALS_PAID=<target>` is set on the command, by somebody who may
spend the money. The cases, the shipped guidance and Claude Code's own prompts then go to the provider. Each run stops
at its case's request limit. The `openrouter` entry has never been run.

## How it works

`evals.py` selects cases and arms and hands each combination to Inspect. For each run, `run.py`:

1. creates a directory with a new home and the case's project, and installs the arm with that revision's own
   installer (`arms.py`);
2. starts a local recorder (`recorder.py`), the only address the session can reach. It forwards model requests to the
   target, adds the credential, counts requests and keeps the first one that asks for an answer;
3. runs Claude Code in the macOS sandbox (`claude.py`, `confine.py`) until it finishes or reaches a limit;
4. collects the evidence (`evidence.py`), removes the directory and looks for faults.

The check in `evals.py` then judges the evidence. `compare.py` reads the logs.

The session can write only to its own directory. It can read the system, installed programs, Claude Code's executable
and the Python that runs context-guard's hooks, but no home, other volume or temporary file. It reaches no macOS
service, so it cannot use the clipboard or the keychain or start a program outside the sandbox. It can stop only its
own processes and cannot read the arguments or environment of others, but it can list their names. It also sees the
names and sizes of files whose path it guesses. The agent sees the path of its directory, which is why that is
`/Users/Shared/agent-workspaces`: the path names neither you nor an evaluation. `CONTEXT_GUARD_EVALS_DIR` moves it.
Checks execute the resulting project under the same limits, without network.

The tool never gives the credential to the session, and removes it from every line of a reply that repeats it, such
as an error message. The endpoint knows it, though, and one that spelled it out over several events would pass it on.

Two things run outside the sandbox with your own rights, because you choose them: the installer of the revision you
name as an arm, and the `check.py` of a case. Read both before you run somebody else's branch.

## Limits of the tool

- Only Claude Code is implemented, and only on macOS. The sandbox's rules are Apple's to change and are tested on
  macOS 26. On another version, run the tests before you use a target with a credential: they fail when a session
  could read it or leave the sandbox in a way they know.
- Delivery is checked for the first request. Whether a long session still holds the guidance after compaction is not.
- A log names the model it asked for. It cannot tell which weights or sampling settings a local server used, so
  restart a comparison when you change the server.
- `undecided` runs are for you to read. Nothing here hides the arm from the reader or records the reader's verdict.
- A process that detaches itself and leaves the run's directory survives the run. It keeps the sandbox's limits.
