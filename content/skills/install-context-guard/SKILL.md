---
name: install-context-guard
description: Install, update, check or uninstall context-guard for Grok Build, Codex, Genie, Claude Code, Copilot CLI or OpenCode.
---

# Install context-guard

Context-guard is installed from a checkout of its repository with one command line
interface. Requires Python 3.14+ (resolved through `uv` when available).

```sh
python3 <repo>/cli.py install   --runtime <runtime> [--home <dir>] [--component orchestration|engineering] [--dry-run]
python3 <repo>/cli.py uninstall --runtime <runtime> [--home <dir>] [--dry-run]
python3 <repo>/cli.py doctor    --runtime <runtime> [--home <dir>]
python3 <repo>/cli.py status    --runtime <runtime> [--home <dir>]
```

1. Pick the runtime from the request: `grok`, `codex`, `genie`, `claude`, `copilot`, `opencode`, or
   `all` only when asked. This session runs in {{runtime_name}}.
2. Preview with `install --dry-run` and show the summary: files to write, keep or
   remove, and conflicts.
3. Apply within the user's authorized scope. Conflicting or locally edited
   generated files are reported and kept; resolve them with the user.
4. Run `doctor` and report its result: installed files compared with freshly
   rendered ones, and the pinned interpreter.
5. Tell the user what remains: restart or start a new session, and, when the install
   registered hooks, review the new or changed ones through the runtime's own hook review.
   Never write or bypass runtime hook trust.

Components: `orchestration` (instruction entry, skills and, except on Grok Build, hooks) and `engineering` (engineering
foundations and the `investigation`, `design`, `verification` and `review` skills; no hooks or session state);
both by default. Install or remove either alone with `--component`.

The installer copies one kit to `~/.context-guard/kit/` with its own virtual
environment, and writes only kit-owned entries into the runtime home: hook
registrations where the runtime has them, skills, and each component's instruction entry, tracked in
`~/.context-guard/installation.json`; an install made by a version without that file must first
be uninstalled with that version. User instruction files and unrelated hooks and settings are preserved.
User configuration lives in `~/.context-guard/config.json` (optional
`runtimes.<runtime>` section); BRIEFs stay in `{{brief_dir}}`.

Use `--home <temporary dir>` for checks; never test against a live home. `--home` does not override
`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GENIE_HOME`, `COPILOT_HOME`, `GROK_HOME`, `OPENCODE_CONFIG_DIR` or `XDG_CONFIG_HOME`:
unset them for the check, or it changes the live profile they name.
