from __future__ import annotations

import unittest

from run_state import RunPhase, RunStateError, apply_transition, normalize_state


class RunStateTests(unittest.TestCase):
    def test_normalizes_legacy_state_in_memory(self) -> None:
        state = {
            "stages": {"strategist": {"status": "ok"}},
            "repair_round": True,
            "last_error": None,
            "requirement": "test",
        }

        self.assertIs(normalize_state(state), state)
        self.assertEqual(state, {
            "phase": "running",
            "stages": {"strategist": {"status": "ok"}},
            "repair_round": 0,
            "last_error": "",
            "requirement": "test",
        })

    def test_failed_run_can_only_restart_with_explicit_reset(self) -> None:
        state = {"phase": "failed", "last_error": "exit 1"}

        with self.assertRaises(RunStateError):
            apply_transition(state, RunPhase.PLANNED)
        self.assertEqual(state["phase"], "failed")

        self.assertIs(apply_transition(state, RunPhase.PLANNED, reset=True), RunPhase.PLANNED)
        self.assertEqual(state["phase"], "planned")
        self.assertEqual(state["last_error"], "exit 1")
