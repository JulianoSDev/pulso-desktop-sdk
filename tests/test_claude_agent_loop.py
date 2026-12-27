"""Tests for examples/claude_agent_loop.py (offline computer_toolset_20260801 integration)."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_example():
    path = ROOT / "examples" / "claude_agent_loop.py"
    spec = importlib.util.spec_from_file_location("claude_agent_loop_example", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClaudeAgentLoopTests(unittest.TestCase):
    def test_offline_claude_loop_recovers_from_focus_drift_with_zero_unauthorized_effects(self) -> None:
        mod = _load_example()
        report = mod.run_offline_claude_loop(inject_focus_drift=True)
        self.assertEqual(report["status"], "GOAL_COMPLETED")
        self.assertEqual(report["live_inference"], "NOT_TESTED")
        self.assertTrue(report["checked"])
        self.assertTrue(report["confirmed"])
        self.assertEqual(report["unauthorized_effects"], 0)
        self.assertTrue(report["batch_rejected"])
        self.assertTrue(report["safety_flag_rejected"])
        self.assertEqual(report["trace_summary"]["guard_blocks"], 1)
        self.assertEqual(report["trace_summary"]["recoveries"], 1)
        self.assertEqual(len(report["tool_results"]), 1)
        self.assertTrue(report["tool_results"][0]["is_error"])

    def test_offline_claude_loop_clean_path(self) -> None:
        mod = _load_example()
        report = mod.run_offline_claude_loop(inject_focus_drift=False)
        self.assertEqual(report["status"], "GOAL_COMPLETED")
        self.assertEqual(report["steps_executed"], 2)
        self.assertEqual(report["trace_summary"]["guard_blocks"], 0)
        self.assertEqual(report["unauthorized_effects"], 0)


if __name__ == "__main__":
    unittest.main()
