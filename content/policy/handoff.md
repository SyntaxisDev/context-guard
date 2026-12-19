Handoffs live in `{{handoff_dir}}`. Keep an existing saved path. A missing hook path is provisional: on first save choose a context-derived 3–6-word lowercase hyphenated slug (at most 40 characters), preserving directory and exact identity suffix. Never copy/truncate the opening prompt; use `task` if unclear. Without a hook path use this directory, a semantic slug and a collision-resistant suffix. Put source runtime and chat ID inside, not in the filename. Set `Status: done` when finished.

Routine task handoff saves have standing user authorization. Save them without requesting permission again; reapproval is a regression. Test-home isolation is separate. Respect enforced filesystem approval decisions.

If the file-writing tool is rejected for `{{handoff_dir}}` but the sandboxed shell can write there, save with a plain shell command inside the sandbox (no escalated permissions) before asking for approval.

When a required handoff read or write is blocked by a filesystem permission gate, request access to `{{handoff_dir}}` through the runtime's native approval flow, then retry after approval. This filesystem approval is separate from conversational confirmation of the task. Never silently skip a required handoff or claim an unsuccessful save succeeded. If access is denied or no approval flow is available, report the blocked operation and leave the handoff pending; do not bypass the gate or delete unsaved runner reports.

On continuation check `{{handoff_dir}}/pending/` for this workspace's runner reports, even without a handoff. Merge request, result, verified completion and remaining work into the matching handoff; create one if needed. Process success alone does not prove completion. Save first; delete only consumed reports. If saving fails, delete nothing.
