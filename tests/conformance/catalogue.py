"""Constituent scenario inventory for every shared capability and guarantee."""

from core.features import Feature, Guarantee

SCENARIOS: dict[Feature | Guarantee, tuple[str, ...]] = {
    Feature.PERSISTENT_GUIDANCE: ("guidance_installed",),
    Feature.SESSION_CONTEXT: (
        "session_project_briefs",
        "session_without_briefs",
        "session_resume",
        "guidance_not_repeated",
    ),
    Feature.PROMPT_WARNING: (
        "prompt_warning_once",
        "prompt_warning_below_threshold",
        "prompt_warning_tier_escalation",
        "prompt_warning_never_blocks",
    ),
    Feature.TOOL_WARNING: ("tool_warning_never_blocks", "tool_warning_once", "tool_warning_skips_subagents"),
    Feature.COMPACTION_RECOVERY: (
        "compaction_rearms",
        "compaction_pointers",
        "compaction_without_used_briefs",
    ),
    Feature.BACKGROUND_RESULT_WAKE: ("background_wake",),
    Feature.BRIEF_ACCESS: ("brief_access",),
    Guarantee.HOOK_BOUNDARY: (
        "boundary_malformed",
        "boundary_missing_telemetry",
        "boundary_corrupt_telemetry",
        "boundary_deadline",
        "boundary_exception",
    ),
    Guarantee.INSTALL_PRESERVATION: ("install_uninstall_preservation", "install_dry_run"),
    Guarantee.DOCTOR: ("doctor_health_and_drift",),
    Guarantee.SKILLS: ("skills_installed",),
    Guarantee.EVENT_LOGGING: (
        "event_prompt",
        "event_spawn",
        "event_brief_written",
        "event_brief_written_by_shell",
        "event_brief_read",
        "event_outside_store",
    ),
    Guarantee.ENGINEERING: ("engineering_installed", "engineering_independent"),
}

DRIVER_METHODS = (
    "fire",
    "decode",
    "response_problems",
    "payload",
    "tokens",
    "events",
    "brief",
    "registered_commands",
    "install",
    "uninstall",
    "doctor",
    "dry_run",
    "installed_skills",
    "instruction_references",
    "access_config",
    "access_grants",
    "configure_access",
    "persistent_guidance",
    "malformed",
    "corrupt_telemetry",
    "deadline_passes",
    "exception_passes",
    "seed_user_files",
    "introduce_drift",
    "wake",
)
