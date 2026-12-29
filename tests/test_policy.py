"""Policy contracts: dynamic tiers, once-per-tier, leaf mode and BRIEFs in session context."""

import functools
import json
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

from core import briefs, compose, config, deadline, events, hook, policy, state as state_mod
from core.observation import Decision, Observation, ToolUse

KIT = Path(__file__).resolve().parent.parent


class PolicyFixture(unittest.TestCase):
    """Default configuration under a temporary home, one session's state and a fixed clock."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.config = config.load_config(config.sources_for("test", self.home, None), {})
        self.store = config.brief_dir(self.config, self.home)
        self.state = {}
        self.now = 1_000_000.0

    def ctx(self) -> policy.Context:
        return policy.Context(self.config, self.store, self.home, self.now)

    def observe(
        self,
        event: str,
        tokens: int | None = None,
        window: int | None = None,
        prompt: str | None = None,
        **fields: object,
    ) -> Observation:
        return Observation(
            "test",
            "session-1",
            event,
            tokens=tokens,
            window=window,
            prompt=prompt,
            **fields,
        )

    def prompt(self, text: str, tokens: int | None, window: int | None = None, **fields: object) -> Decision:
        return policy.decide(
            self.observe("prompt", tokens, window, text, **fields),
            self.state,
            self.ctx(),
        )

    def names(self, decision: Decision) -> list[str]:
        return [entry["event"] for entry in decision.events]


class ThresholdTests(PolicyFixture):
    """Tier thresholds scale with the window below the configured caps."""

    def test_tiers_follow_window_fraction_below_caps(self) -> None:
        self.assertEqual(
            policy.thresholds(self.config, 200_000),
            policy.Thresholds(110_000, 150_000),
        )
        self.assertEqual(
            policy.thresholds(self.config, 1_000_000),
            policy.Thresholds(150_000, 200_000),
        )

    def test_caps_apply_when_window_is_unknown(self) -> None:
        self.assertEqual(
            policy.thresholds(self.config, None),
            policy.Thresholds(150_000, 200_000),
        )
        self.assertEqual(self.prompt("a", 149_999).kind, "pass")
        self.assertEqual(self.prompt("b", 150_000).kind, "note")


class TierTests(PolicyFixture):
    """Main-session tiers fire once in order, never stop a prompt and rearm."""

    def test_each_tier_fires_once_in_order(self) -> None:
        kinds = [
            (self.prompt(f"p{tokens}", tokens, 200_000).kind, self.state.get("tier"))
            for tokens in (
                100_000,
                120_000,
                130_000,
                160_000,
                170_000,
                190_000,
                195_000,
            )
        ]
        self.assertEqual(
            kinds,
            [
                ("pass", None),
                ("note", "note"),
                ("pass", "note"),
                ("note", "firm"),
                ("pass", "firm"),
                ("pass", "firm"),
                ("pass", "firm"),
            ],
        )

    def test_jumping_past_tiers_fires_only_the_highest(self) -> None:
        decision = self.prompt("big", 300_000)
        self.assertEqual((decision.kind, decision.tier), ("note", "firm"))
        self.assertEqual(self.prompt("next", 310_000).kind, "pass")

    def test_a_tier_fired_by_a_tool_call_is_not_repeated_on_the_next_prompt(self) -> None:
        decision = policy.decide(self.observe("tool", 300_000), self.state, self.ctx())
        self.assertEqual((decision.kind, decision.tier), ("note", "firm"))
        self.assertEqual(self.prompt("next", 300_000).kind, "pass")

    def test_a_stored_tier_this_version_does_not_have_counts_as_none_fired(self) -> None:
        for event in ("prompt", "tool"):
            with self.subTest(event=event):
                self.state = {"tier": "block"}
                obs = self.observe(event, 300_000, prompt="next" if event == "prompt" else None)
                decision = policy.decide(obs, self.state, self.ctx())
                self.assertEqual((decision.kind, decision.tier), ("note", "firm"))
                self.assertEqual(policy.decide(obs, self.state, self.ctx()).kind, "pass")

    def test_compaction_resets_fired_tiers(self) -> None:
        self.prompt("a", 160_000)
        self.assertEqual(self.prompt("b", 165_000).kind, "pass")
        self.assertEqual(self.prompt("c", 155_000, compacted=True).kind, "note")

    def test_tiers_rearm_when_context_drops_below_the_first_tier(self) -> None:
        self.assertEqual(self.prompt("a", 160_000, 200_000).tier, "firm")
        self.assertEqual(self.prompt("b", 100_000, 200_000).kind, "pass")
        self.assertNotIn("tier", self.state)
        self.assertEqual(self.prompt("c", 120_000, 200_000).tier, "note")
        self.assertEqual(self.prompt("d", None, 200_000).kind, "pass")
        self.assertEqual(self.state["tier"], "note")

    def test_zero_tokens_are_unknown_and_do_not_rearm(self) -> None:
        self.assertEqual(self.prompt("a", 160_000, 200_000).tier, "firm")
        self.assertEqual(self.prompt("b", 0, 200_000).kind, "pass")
        self.assertEqual(self.state["tier"], "firm")
        self.assertEqual(self.prompt("c", 160_000, 200_000).kind, "pass")

    def test_bookkeeping_prompts_never_warn(self) -> None:
        self.assertEqual(self.prompt("[context-guard] agent finished", 300_000), Decision("pass"))

    def test_each_tier_has_its_agreed_text(self) -> None:
        self.assertEqual(
            self.prompt("a", 160_000).message,
            "Your context has grown significantly. When appropriate, update the BRIEF and inform the user about the "
            "potential cost of continuing with a large context. Proceed as you were.",
        )
        self.assertEqual(
            self.prompt("b", 300_000).message,
            "Your context is approaching compaction. When appropriate, update the BRIEF and inform the user about the "
            "potential loss of detail. Proceed as you were.",
        )


class LeafTests(PolicyFixture):
    """Subagents get no listing and no tier notes on any event."""

    def test_subagents_get_no_listing_or_tier_notes(self) -> None:
        briefs.create(self.store, "Task", ())
        session = self.observe("session", is_subagent=True, cwd=str(self.home))
        self.assertEqual(policy.decide(session, self.state, self.ctx()).kind, "pass")
        self.assertEqual(self.prompt("go", 300_000, is_subagent=True).kind, "pass")
        observed = self.observe("tool", 300_000, is_subagent=True)
        self.assertEqual(policy.decide(observed, self.state, self.ctx()).kind, "pass")


class SessionContextTests(PolicyFixture):
    """A start lists saved BRIEFs; a compaction names only the ones the session was using."""

    def setUp(self) -> None:
        super().setUp()
        self.project = self.home / "project"
        (self.project / ".git").mkdir(parents=True)

    def context(self, event: str) -> str:
        obs = self.observe(event, cwd=str(self.project))
        decision = policy.decide(obs, self.state, self.ctx())
        return policy.composed(obs, decision, 9000, policy.NO_CONTRIBUTION)[0].message

    def use(self, action: str, path: Path) -> list[str]:
        obs = self.observe("tool", 1000, tool=ToolUse("Edit", action, str(path)))
        return self.names(policy.decide(obs, self.state, self.ctx()))

    def test_a_start_lists_briefs_and_can_be_turned_off(self) -> None:
        self.assertEqual(self.context("session"), "")
        briefs.create(self.store, "Fix the login", (self.project,))
        self.assertIn("Fix the login", self.context("session"))
        self.config["brief_list"]["enabled"] = False
        self.assertEqual(self.context("session"), "")

    def test_a_compaction_never_lists_briefs_the_session_did_not_use(self) -> None:
        briefs.create(self.store, "Someone else's work", (self.project,))
        self.assertEqual(self.context("compact"), "")

    def test_a_compaction_names_the_current_paths_of_the_last_briefs_used(self) -> None:
        names = ("First", "Second", "Third")
        first, second, third = (briefs.create(self.store, name, (self.project,)) for name in names)
        self.assertEqual(self.use("write", first), ["brief_written"])
        self.assertEqual(self.use("write", second), ["brief_written"])
        self.assertEqual(self.use("read", third), ["brief_read"])
        moved = briefs.move(self.store, second.name, ())
        self.config["brief_list"]["enabled"] = False
        text = self.context("compact")
        self.assertIn(str(moved), text)
        self.assertIn(str(third), text)
        self.assertNotIn(first.name, text)
        self.assertNotIn(str(second), text)

    def test_a_brief_both_written_and_read_is_named_once_and_a_removed_one_never(self) -> None:
        path = briefs.create(self.store, "Only one", (self.project,))
        self.use("write", path)
        self.use("read", path)
        self.assertEqual(self.context("compact").count(path.name), 1)
        path.unlink()
        self.assertEqual(self.context("compact"), "")

    def test_a_brief_used_through_a_link_is_named_after_a_compaction(self) -> None:
        path, link = briefs.create(self.store, "Linked", (self.project,)), self.project / "alias.md"
        link.symlink_to(path)
        self.assertEqual(self.use("read", link), ["brief_read"])
        self.assertIn(str(path), self.context("compact"))

    def test_only_filenames_are_remembered(self) -> None:
        path = briefs.create(self.store, "Private title", (self.project,))
        self.use("write", path)
        self.assertEqual(state_mod.validated(self.state), {"brief_written": path.name})

    def test_paths_expand_against_the_explicit_home(self) -> None:
        self.assertEqual(self.use("write", Path("~/.context-guard/briefs/general/brief-1.md")), ["brief_written"])
        self.assertEqual(self.use("write", self.home / "notes.md"), [])


class EventTests(PolicyFixture):
    """Logged events, persisted state and deadline-aware evaluation."""

    def test_spawn_and_reads_are_logged_with_schema(self) -> None:
        requested = {"agent": "worker", "model": "m", "effort": "low"}
        spawn = ToolUse("Task", "spawn", detail=requested)
        decision = policy.decide(self.observe("tool", 1000, 200_000, tool=spawn), self.state, self.ctx())
        [entry] = decision.events
        self.assertEqual(
            set(entry),
            {"ts", "runtime", "session", "event", "tokens", "window", "detail"},
        )
        self.assertEqual(entry["detail"], requested)
        unstated = ToolUse("Task", "spawn", detail={"agent": "worker", "model": None})
        [entry] = policy.decide(self.observe("tool", 1000, tool=unstated), self.state, self.ctx()).events
        self.assertEqual(entry["detail"], {"agent": "worker"})
        outside = ToolUse("Read", "read", str(self.home / "notes.md"))
        self.assertEqual(
            policy.decide(self.observe("tool", 1000, tool=outside), self.state, self.ctx()).events,
            [],
        )

    def test_evaluate_persists_state_and_appends_events(self) -> None:
        obs = self.observe("prompt", 270_000, prompt="ship")
        self.assertEqual(policy.evaluate(obs, self.config, self.home)[0].kind, "note")
        self.assertEqual(policy.evaluate(obs, self.config, self.home)[0].kind, "pass")
        log = config.state_dir(self.config, self.home, "test") / events.EVENTS_FILE
        self.assertEqual(
            [entry["event"] for entry in events.read(log)],
            ["prompt", "note", "prompt"],
        )

    def test_saved_decision_is_delivered_even_if_the_deadline_passes_afterwards(self) -> None:
        obs = self.observe("prompt", 270_000, prompt="ship")
        log = config.state_dir(self.config, self.home, "test") / events.EVENTS_FILE

        def work() -> Decision:
            decision, _ = policy.evaluate(obs, self.config, self.home)
            time.sleep(1.2)
            return decision

        self.assertEqual(deadline.run_within(work, "fallback", seconds=1).kind, "note")
        self.assertEqual([entry["event"] for entry in events.read(log)], ["prompt", "note"])

    def test_state_is_not_saved_when_too_little_time_is_left_to_respond(self) -> None:
        obs = self.observe("prompt", 270_000, prompt="ship")
        directory = config.state_dir(self.config, self.home, "test")
        result = deadline.run_within(
            lambda: policy.evaluate(obs, self.config, self.home),
            "fallback",
            seconds=deadline.COMMIT_RESERVE_SECONDS / 2,
        )
        self.assertEqual(result, "fallback")
        self.assertEqual(list(directory.glob("*.json")), [])
        self.assertEqual(policy.evaluate(obs, self.config, self.home)[0].kind, "note")

    def contribution(self, calls: list[str], state: dict) -> policy.Contribution:
        state.setdefault("adapter", {})["recorded"] = True

        def settle(selected: frozenset[str]) -> None:
            saved = list(config.state_dir(self.config, self.home, "test").glob("*.json"))
            calls.append(f"settle:{sorted(selected)}:saved={bool(saved)}")

        items = (compose.Item(compose.NOTICE, "fits", "a"), compose.Item(compose.NOTICE, "x" * 5000, "b"))
        return policy.Contribution(items=items, settle=settle)

    def test_contributed_state_is_saved_and_only_emitted_keys_settle_after_the_save(self) -> None:
        calls: list[str] = []
        obs = self.observe("tool", 1000)
        delivery = policy.Delivery(lambda decision: {"text": decision.message}, lambda response: bool(response["text"]))
        decision, response = policy.evaluate(
            obs,
            self.config,
            self.home,
            delivery=delivery,
            contribute=lambda _obs, state: self.contribution(calls, state),
        )
        self.assertEqual((decision.kind, response), ("note", {"text": "fits"}))
        self.assertEqual(calls, ["settle:['a']:saved=True"])
        [path] = config.state_dir(self.config, self.home, "test").glob("*.json")
        self.assertEqual(json.loads(path.read_text())["adapter"], {"recorded": True})

    def test_an_undelivered_response_settles_nothing(self) -> None:
        calls: list[str] = []
        policy.evaluate(
            self.observe("tool", 1000),
            self.config,
            self.home,
            delivery=policy.Delivery(lambda _decision: {}, lambda _response: False),
            contribute=lambda _obs, state: self.contribution(calls, state),
        )
        self.assertEqual(calls, [])

    def test_failed_or_expired_responses_save_and_settle_nothing(self) -> None:
        obs = self.observe("tool", 1000)
        directory = config.state_dir(self.config, self.home, "test")

        def failing(_decision: Decision) -> dict:
            msg = "construction failed"
            raise ValueError(msg)

        for name, respond, seconds, result in (
            ("respond error", failing, None, {}),
            ("deadline", lambda _decision: {"x": 1}, 0.01, "fallback"),
        ):
            with self.subTest(name):
                calls: list[str] = []

                def run(respond: Callable = respond, calls: list[str] = calls) -> object:
                    return policy.evaluate(
                        obs,
                        self.config,
                        self.home,
                        delivery=policy.Delivery(respond, lambda _response: True),
                        contribute=lambda _obs, state: self.contribution(calls, state),
                    )

                limit = {} if seconds is None else {"seconds": seconds}
                guarded = functools.partial(hook.guarded, KIT, run, {}, {})
                self.assertEqual(deadline.run_within(guarded, "fallback", **limit), result)
                self.assertEqual(calls, [])
                self.assertEqual(list(directory.glob("*.json")), [])

    def test_mandatory_overflow_emits_everything_mandatory_selects_nothing_and_is_logged(self) -> None:
        calls: list[str] = []
        obs = self.observe("session", cwd=str(self.home))
        delivery = policy.Delivery(lambda decision: {"text": decision.message}, lambda _response: True)
        text = "P" * (self.config["context_budget"]["session_bytes"] + 1)
        mandatory = policy.Contribution(mandatory=(text,))
        decision, _ = policy.evaluate(
            obs,
            self.config,
            self.home,
            delivery=delivery,
            contribute=lambda _obs, state: policy.joined(mandatory, self.contribution(calls, state)),
        )
        self.assertEqual(decision.message, text)
        self.assertEqual(calls, ["settle:[]:saved=True"])
        log = config.state_dir(self.config, self.home, "test") / events.EVENTS_FILE
        [overflow] = [entry for entry in events.read(log) if entry["event"] == "context_overflow"]
        self.assertEqual(overflow["detail"]["capacity"], self.config["context_budget"]["session_bytes"])
        self.assertEqual(overflow["detail"]["omitted"], 2)

    def test_invalid_observations_raise_explicitly(self) -> None:
        for fields in (
            {"event": "unknown"},
            {"tokens": -1},
            {"window": "200k"},
            {"session_id": ""},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                Observation(
                    **{
                        "runtime": "test",
                        "session_id": "s",
                        "event": "prompt",
                        **fields,
                    }
                )


if __name__ == "__main__":
    unittest.main()
