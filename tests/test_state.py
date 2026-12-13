from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from run_state import InvalidRunPhaseError

import nxs
from checkpoints import CheckpointError, RunPhase, RunStateFileError, derive_phase, transition_state


class StateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_legacy(self, stages: dict) -> dict:
        (self.run / "state.json").write_text(
            json.dumps({"requirement": "legacy", "stages": stages}), encoding="utf-8")
        return nxs.load_state(self.run)

    def test_legacy_empty_migrates_to_planned(self) -> None:
        state = self._write_legacy({})
        self.assertEqual(state["phase"], RunPhase.PLANNED.value)
        self.assertEqual(state["repair_round"], 0)
        self.assertEqual(state["last_error"], "")
        self.assertEqual(state["requirement"], "legacy")

    def test_legacy_stage_status_derives_phase(self) -> None:
        cases = [
            ({"strategist": {"status": "ok"}}, RunPhase.RUNNING),
            ({"worker": {"status": "blocked"}}, RunPhase.FAILED),
            ({"worker": {"status": "aborted"}}, RunPhase.ABORTED),
            ({"strategist": {"status": "skipped"},
              "commander": {"status": "ok"}, "worker": {"status": "ok"}},
             RunPhase.SUCCEEDED),
        ]
        for stages, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self._write_legacy(stages)["phase"], expected.value)

    def test_corrupt_state_is_rejected_without_changing_file(self) -> None:
        state_file = self.run / "state.json"
        cases = (
            b"not JSON",
            b"\xff",
            b"null",
            b"[]",
            b'{"phase":"invented"}',
            b'{"phase":"planned","phase":"failed"}',
            b'{"stages":null}',
            b'{"stages":{"worker":7}}',
            b'{"stages":{"worker":{"status":[]}}}',
            b'{"checkpoint":{"manifest":55}}',
            b'{"checkpoint":{"observed":{"kind":"files"}}}',
            b'{"requirement":{}}',
            b'{"repair_round":false}',
            b'{"repair_round":-1}',
            b'{"result_status":[]}',
            b'{"total_seconds":NaN}',
            b'{"total_seconds":1e999}',
            b'{"attribution_windows":[{"files":[{}]}]}',
        )
        for payload in cases:
            with self.subTest(payload=payload):
                state_file.write_bytes(payload)
                with self.assertRaises(RunStateFileError):
                    nxs.load_state(self.run)
                self.assertEqual(state_file.read_bytes(), payload)

    def test_compact_state_preserves_schema_and_legacy_readability(self) -> None:
        state = {
            "requirement": "保留中文、空格  和\n换行",
            "phase": "running",
            "repair_round": 1,
            "last_error": "",
            "stages": {"worker": {"status": "running", "elapsed": 1.5}},
            "extra": {"flag": True, "items": [None, 1, "a, b: c"]},
        }
        path = self.run / "state.json"
        pretty = (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        path.write_bytes(pretty)
        self.assertEqual(nxs.load_state(self.run), state)

        nxs.save_state(self.run, state)
        compact = path.read_bytes()
        self.assertEqual(compact.count(b"\n"), 1)
        self.assertTrue(compact.endswith(b"\n"))
        self.assertIn("保留中文".encode("utf-8"), compact)
        self.assertLess(len(compact), len(pretty))
        self.assertEqual(json.loads(compact), json.loads(pretty))
        self.assertEqual(nxs.load_state(self.run), state)

    def test_state_size_limit_applies_to_reads_and_atomic_writes(self) -> None:
        state_file = self.run / "state.json"
        nxs.save_state(self.run, {"requirement": "original"})
        original = state_file.read_bytes()

        with patch("checkpoints.MAX_RUN_STATE_BYTES", 256):
            with self.assertRaises(RunStateFileError):
                nxs.save_state(self.run, {"requirement": "x" * 256})
            self.assertEqual(state_file.read_bytes(), original)

            state_file.write_bytes(b" " * 257)
            with self.assertRaisesRegex(RunStateFileError, "256"):
                nxs.load_state(self.run)

    def test_failed_state_write_preserves_existing_snapshot(self) -> None:
        state_file = self.run / "state.json"
        nxs.save_state(self.run, {"requirement": "original"})
        original = state_file.read_bytes()

        with patch("checkpoints.atomic_write_bytes", side_effect=PermissionError("read-only")):
            with self.assertRaises(RunStateFileError) as failure:
                nxs.save_state(self.run, {"requirement": "replacement"})

        self.assertIsInstance(failure.exception.__cause__, PermissionError)
        self.assertEqual(state_file.read_bytes(), original)

    def test_explicit_load_requires_existing_regular_file(self) -> None:
        with self.assertRaises(RunStateFileError):
            nxs.load_state(self.run, required=True)
        (self.run / "state.json").mkdir()
        with self.assertRaises(RunStateFileError):
            nxs.load_state(self.run)

    def test_unknown_target_is_typed_and_does_not_mutate_or_write(self) -> None:
        state = {"stages": {"strategist": {"status": "ok"}}}
        unchanged = {"stages": {"strategist": {"status": "ok"}}}
        writer = Mock()

        with self.assertRaises(CheckpointError) as failure:
            transition_state(self.run, state, "unknown", write_state=writer)

        self.assertIsInstance(failure.exception.__cause__, InvalidRunPhaseError)
        self.assertEqual(state, unchanged)
        writer.assert_not_called()

    def test_derive_phase_ignores_malformed_stage_values(self) -> None:
        self.assertEqual(derive_phase({"worker": "broken"}), RunPhase.PLANNED)
        self.assertEqual(derive_phase(None), RunPhase.PLANNED)

    def test_legal_transitions_persist_atomically(self) -> None:
        state = nxs.load_state(self.run)
        transition_state(self.run, state, RunPhase.RUNNING)
        transition_state(self.run, state, RunPhase.ACCEPTANCE)
        transition_state(self.run, state, RunPhase.REPAIR, "exit 1")
        transition_state(self.run, state, RunPhase.RUNNING)
        transition_state(self.run, state, RunPhase.ACCEPTANCE)
        transition_state(self.run, state, RunPhase.SUCCEEDED)
        saved = json.loads((self.run / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["phase"], "succeeded")
        self.assertEqual(saved["last_error"], "exit 1")
        self.assertEqual(list(self.run.glob("*.tmp")), [])

    def test_illegal_transition_leaves_file_unchanged(self) -> None:
        state = nxs.load_state(self.run)
        transition_state(self.run, state, RunPhase.RUNNING)
        transition_state(self.run, state, RunPhase.SUCCEEDED)
        before = (self.run / "state.json").read_bytes()
        with self.assertRaises(CheckpointError):
            transition_state(self.run, state, RunPhase.RUNNING)
        self.assertEqual((self.run / "state.json").read_bytes(), before)

    def test_transition_passes_normalized_state_to_injected_writer(self) -> None:
        state = {"stages": {"strategist": {"status": "ok"}}}
        writer = Mock()

        result = transition_state(self.run, state, "acceptance", write_state=writer)

        self.assertIs(result, RunPhase.ACCEPTANCE)
        writer.assert_called_once_with(self.run / "state.json", state)
        self.assertEqual(state, {
            "stages": {"strategist": {"status": "ok"}},
            "phase": "acceptance",
            "repair_round": 0,
            "last_error": "",
        })
        self.assertFalse((self.run / "state.json").exists())

    def test_transition_does_not_call_writer_for_illegal_phase(self) -> None:
        writer = Mock()

        with self.assertRaises(CheckpointError):
            transition_state(self.run, {"phase": "failed"}, "running", write_state=writer)

        writer.assert_not_called()

    def test_explicit_restart_can_reset_terminal_phase(self) -> None:
        state = nxs.load_state(self.run)
        transition_state(self.run, state, RunPhase.RUNNING)
        transition_state(self.run, state, RunPhase.FAILED)
        transition_state(self.run, state, RunPhase.PLANNED, reset=True)
        self.assertEqual(nxs.load_state(self.run)["phase"], "planned")

    def test_repair_count_survives_save_and_reload(self) -> None:
        state = nxs.load_state(self.run)
        state["repair_round"] = 2
        state["last_error"] = "acceptance exit 2"
        nxs.save_state(self.run, state)
        loaded = nxs.load_state(self.run)
        self.assertEqual(loaded["repair_round"], 2)
        self.assertEqual(loaded["last_error"], "acceptance exit 2")

    def test_invalid_added_fields_are_normalized(self) -> None:
        state = nxs.load_state(self.run)
        state.update({"phase": "unknown", "repair_round": -4, "last_error": None})
        nxs.save_state(self.run, state)
        loaded = nxs.load_state(self.run)
        self.assertEqual(loaded["phase"], "planned")
        self.assertEqual(loaded["repair_round"], 0)
        self.assertEqual(loaded["last_error"], "")

    def test_malformed_stages_container_is_reset(self) -> None:
        state = nxs.load_state(self.run)
        state["stages"] = "broken"
        nxs.save_state(self.run, state)
        self.assertEqual(nxs.load_state(self.run)["stages"], {})


if __name__ == "__main__":
    unittest.main()
