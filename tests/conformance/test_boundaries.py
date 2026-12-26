"""Shared boundaries contracts, composed only by the scenario suite."""


class BoundaryContracts:
    """Runtime-neutral boundaries assertions using the isolated scenario driver."""

    def test_boundary_malformed(self) -> None:
        outcome = self.driver.malformed()
        self.assertFalse(outcome.blocked)
        self.assertFalse(outcome.text)

    def test_boundary_missing_telemetry(self) -> None:
        outcome = self.driver.fire("prompt")
        self.assertFalse(outcome.blocked)
        self.assertFalse(outcome.text)

    def test_boundary_corrupt_telemetry(self) -> None:
        self.driver.corrupt_telemetry()
        outcome = self.driver.fire("prompt")
        self.assertFalse(outcome.blocked)
        self.assertFalse(outcome.text)

    def test_boundary_exception(self) -> None:
        self.assertTrue(self.driver.exception_passes())

    def test_boundary_deadline(self) -> None:
        self.assertTrue(self.driver.deadline_passes())

    def test_event_prompt(self) -> None:
        self.driver.tokens(1_000)
        self.driver.fire("prompt")
        event = next(event for event in self.driver.events() if event["event"] == "prompt")
        self.assertEqual(event["runtime"], self.adapter.name)
        self.assertEqual(event["session"], "conformance-session")
        self.assertEqual(event["tokens"], 1_000)

    def test_event_spawn(self) -> None:
        native = self.driver.payload("spawn", agent="reviewer")
        request = native.get("tool_input", native.get("toolArgs"))
        self.driver.fire("spawn", agent="reviewer")
        event = next(event for event in self.driver.events() if event["event"] == "subagent_spawn")
        self.assertEqual(event["runtime"], self.adapter.name)
        self.assertEqual(event["session"], "conformance-session")
        stated = {"agent": "reviewer"}
        if request.get("model"):
            stated["model"] = request["model"]
        self.assertEqual(event["detail"], stated)
