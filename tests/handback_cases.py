"""Prompts a host submits without a person: subagent reports and notifications."""

REPORTS = (
    "[Subagent hand-back] Completed investigation.",
    "<task-notification>Completed investigation.</task-notification>",
    '<agent-message from="investigator">\n[Subagent hand-back] Completed investigation.\n</agent-message>',
)
NOTIFICATIONS = (
    "Scheduled wake-up: check the deployment.",
    "Pull request #12 was updated: checks failed on the latest commit.",
)
