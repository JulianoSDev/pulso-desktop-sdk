"""Tests for ExecutionLoop, RC28Guard, ExecutionTrace, stall/circuit breakers, and agent-demo."""
from __future__ import annotations

import hashlib
import subprocess
import sys
import time
import unittest
from pathlib import Path

from pulso_sdk import (
    Approval,
    ExecutionLoop,
    ExecutionTrace,
    GoalComplete,
    PlanStep,
    RC28Guard,
    SafeSession,
    Simulator,
    StepFeedback,
    TraceEvent,
    VerifyResult,
    WorldState,
)


class _StatefulDesktop(Simulator):
    def __init__(self) -> None:
        super().__init__()
        self.counter = 0
        self.ignore_clicks = False
        self.fail_ack_after_effect = False

    def read_context(self) -> bytes:
        fg = next((w["hwnd"] for w in self.windows if w["foreground"]), 0)
        return f"counter={self.counter}|fg={fg}".encode("ascii")

    def state_hash(self) -> str:
        return hashlib.sha256(self.read_context()).hexdigest()[:12]

    def call(self, payload: dict, timeout: float | None = None) -> dict:
        result = super().call(payload, timeout)
        if payload.get("cmd") == "act" and result.get("ok"):
            if not self.ignore_clicks:
                self.counter += 1
            if self.fail_ack_after_effect:
                raise OSError("simulated lost acknowledgement after effect")
        return result


class _DesktopObserver:
    def __init__(self, desktop: _StatefulDesktop) -> None:
        self._desktop = desktop

    def observe(self) -> WorldState:
        fg = next((w["hwnd"] for w in self._desktop.windows if w["foreground"]), 0)
        return WorldState(
            state_hash=self._desktop.state_hash(),
            active_window=fg,
            timestamp_ns=time.perf_counter_ns(),
            metadata={"counter": self._desktop.counter},
        )


class _CounterVerifier:
    def verify(self, before: WorldState, after: WorldState, expected_postcondition: object) -> VerifyResult:
        if expected_postcondition is None:
            return VerifyResult(True, "no postcondition required", after.state_hash)
        if after.metadata.get("counter") == expected_postcondition:
            return VerifyResult(True, f"counter={expected_postcondition}", after.state_hash)
        return VerifyResult(
            False,
            f"expected counter={expected_postcondition}, observed {after.metadata.get('counter')}",
            after.state_hash,
        )


class ExecutionBrainTests(unittest.TestCase):
    def test_world_state_is_immutable(self) -> None:
        meta = {"k": "v"}
        ws = WorldState("abc123", 101, 1000, meta)
        meta["k"] = "mutated"
        self.assertEqual(ws.metadata["k"], "v")
        with self.assertRaises(TypeError):
            ws.metadata["x"] = 1  # type: ignore[index]

    def test_happy_path_multi_step_completion(self) -> None:
        desktop = _StatefulDesktop()

        class _Planner:
            def plan(self, goal, state, history, last_feedback):
                c = int(state.metadata["counter"])
                if c >= 2:
                    return GoalComplete("reached counter=2")
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, c + 1, f"step {c + 1}")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_Planner(),
                guard=guard,
                verifier=_CounterVerifier(),
            )
            res = loop.run("increment twice")

        self.assertEqual(res.status, "GOAL_COMPLETED")
        self.assertEqual(res.steps_executed, 2)
        self.assertEqual(desktop.counter, 2)
        self.assertEqual(len(desktop.actions), 2)
        summary = res.trace.summary()
        self.assertEqual(summary["guard_blocks"], 0)
        self.assertEqual(summary["postcondition_failures"], 0)

    def test_focus_drift_blocked_by_rc28_and_recovered(self) -> None:
        desktop = _StatefulDesktop()
        drifted = {"done": False}

        class _Planner:
            def plan(self, goal, state, history, last_feedback):
                c = int(state.metadata["counter"])
                if c >= 1:
                    return GoalComplete("done after recovery")
                if not drifted["done"]:
                    drifted["done"] = True
                    desktop.foreground(202)
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1, "click target")

        def recover(fb: StepFeedback, state: WorldState) -> bool:
            if fb.kind == "GUARD_BLOCKED":
                desktop.foreground(101)
                return True
            return False

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_Planner(),
                guard=guard,
                verifier=_CounterVerifier(),
                recovery_hook=recover,
            )
            res = loop.run("recover from focus drift")

        self.assertEqual(res.status, "GOAL_COMPLETED")
        self.assertEqual(res.steps_executed, 1)
        self.assertEqual(desktop.counter, 1)
        self.assertEqual(res.trace.summary()["guard_blocks"], 1)
        self.assertEqual(res.trace.summary()["recoveries"], 1)
        self.assertTrue(all(a["window"] == 101 for a in desktop.actions))

    def test_postcondition_failure_triggers_replanning_and_recovery(self) -> None:
        desktop = _StatefulDesktop()
        desktop.ignore_clicks = True

        class _Planner:
            def plan(self, goal, state, history, last_feedback):
                if int(state.metadata["counter"]) >= 1:
                    return GoalComplete("verified after replan")
                if last_feedback and last_feedback.kind == "POSTCONDITION_FAILED":
                    desktop.ignore_clicks = False
                    return PlanStep({"op": "click", "x_norm": 260, "y_norm": 400}, 1, "replan click")
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1, "initial click")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_Planner(),
                guard=guard,
                verifier=_CounterVerifier(),
            )
            res = loop.run("recover from silent UI miss")

        self.assertEqual(res.status, "GOAL_COMPLETED")
        self.assertEqual(res.steps_executed, 2)
        self.assertEqual(res.trace.summary()["postcondition_failures"], 1)
        self.assertEqual(res.trace.summary()["recoveries"], 1)

    def test_permanent_ui_freeze_triggers_stall_and_terminates(self) -> None:
        desktop = _StatefulDesktop()
        desktop.ignore_clicks = True
        feedbacks: list[str] = []

        class _StubbornPlanner:
            def plan(self, goal, state, history, last_feedback):
                if last_feedback:
                    feedbacks.append(last_feedback.kind)
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1, "repeat click")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_StubbornPlanner(),
                guard=guard,
                verifier=_CounterVerifier(),
                max_steps=20,
                max_consecutive_failures=20,
                stall_threshold=2,
                max_stall_recoveries=1,
            )
            res = loop.run("click frozen UI")

        self.assertEqual(res.status, "STALLED")
        self.assertIn("STALL_DETECTED", feedbacks)
        self.assertGreaterEqual(res.trace.summary()["stall_detections"], 2)

    def test_outcome_unknown_halts_immediately_without_auto_retry(self) -> None:
        desktop = _StatefulDesktop()
        desktop.fail_ack_after_effect = True

        class _Planner:
            def plan(self, goal, state, history, last_feedback):
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1, "risky click")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_Planner(),
                guard=guard,
                verifier=_CounterVerifier(),
                max_steps=10,
            )
            res = loop.run("must not auto-retry uncertain effect")

        self.assertEqual(res.status, "ABORTED")
        self.assertEqual(res.steps_executed, 0)
        self.assertEqual(desktop.counter, 1)  # Effect happened once, never replayed!
        self.assertEqual(len(desktop.actions), 1)
        self.assertEqual(res.trace.summary()["outcome_unknowns"], 1)

    def test_malformed_planner_output_and_illegal_action_fail_closed(self) -> None:
        desktop = _StatefulDesktop()

        class _BadReturnPlanner:
            def plan(self, goal, state, history, last_feedback):
                return {"op": "shell", "cmd": "rm -rf /"}  # type: ignore[return-value]

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_BadReturnPlanner(),
                guard=guard,
                verifier=_CounterVerifier(),
            )
            res = loop.run("reject malformed return")

        self.assertEqual(res.status, "ABORTED")
        self.assertEqual(len(desktop.actions), 0)

        class _IllegalActionPlanner:
            def plan(self, goal, state, history, last_feedback):
                return PlanStep({"op": "exec_shell", "cmd": "whoami"}, None, "hostile")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_IllegalActionPlanner(),
                guard=guard,
                verifier=_CounterVerifier(),
                max_consecutive_failures=2,
            )
            res2 = loop.run("reject illegal action")

        self.assertEqual(res2.status, "CIRCUIT_OPEN")
        self.assertEqual(len(desktop.actions), 0)
        self.assertEqual(res2.trace.summary()["guard_blocks"], 2)

    def test_guard_cannot_be_bypassed_by_non_guard_object(self) -> None:
        desktop = _StatefulDesktop()
        with self.assertRaises(TypeError):
            ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=lambda *a: GoalComplete("nope"),  # type: ignore[arg-type]
                guard=object(),  # type: ignore[arg-type]
                verifier=_CounterVerifier(),
            )

    def test_circuit_breakers_max_steps_and_wall_time(self) -> None:
        desktop = _StatefulDesktop()

        class _EndlessPlanner:
            def plan(self, goal, state, history, last_feedback):
                c = int(state.metadata["counter"])
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, c + 1, "keep clicking")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_EndlessPlanner(),
                guard=guard,
                verifier=_CounterVerifier(),
                max_steps=3,
            )
            res_steps = loop.run("step limit")
        self.assertEqual(res_steps.status, "CIRCUIT_OPEN")
        self.assertEqual(res_steps.steps_executed, 3)

        # Deterministic fake clock tripping max_wall_time_s
        desktop2 = _StatefulDesktop()
        ticks = iter([0.0, 0.1, 2.5])
        with SafeSession(desktop2) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop_t = ExecutionLoop(
                observer=_DesktopObserver(desktop2),
                planner=_EndlessPlanner(),
                guard=guard,
                verifier=_CounterVerifier(),
                max_steps=10,
                max_wall_time_s=1.0,
                clock=lambda: next(ticks),
            )
            res_time = loop_t.run("wall time limit")
        self.assertEqual(res_time.status, "TIMED_OUT")
        self.assertEqual(res_time.steps_executed, 1)

    def test_trace_jsonl_roundtrip(self) -> None:
        ev1 = TraceEvent(0, "OBSERVE", "OK", 12.345, "abc", "window=101", 100)
        ev2 = TraceEvent(0, "GUARD", "GUARD_BLOCKED", 45.6, "abc", "focus changed", 200)
        trace = ExecutionTrace([ev1, ev2], final_status="ABORTED")
        raw = trace.to_jsonl()
        restored = ExecutionTrace.from_jsonl(raw)
        self.assertEqual(restored.events, (ev1, ev2))
        self.assertEqual(restored.to_jsonl(), raw)

    def test_replay_rejected_when_executor_reuses_approval(self) -> None:
        desktop = _StatefulDesktop()
        saved: list[Approval] = []

        class _ReplayExecutor:
            def __init__(self, session: SafeSession) -> None:
                self._session = session

            def execute(self, approval: Approval, step: PlanStep) -> None:
                saved.append(approval)
                self._session.execute(approval)
                # Attempt illegal replay of the same approval handle:
                self._session.execute(approval)

        class _OncePlanner:
            def plan(self, goal, state, history, last_feedback):
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1, "once")

        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(
                observer=_DesktopObserver(desktop),
                planner=_OncePlanner(),
                guard=guard,
                executor=_ReplayExecutor(session),
                verifier=_CounterVerifier(),
                max_consecutive_failures=1,
            )
            res = loop.run("block replay")

        self.assertEqual(res.status, "CIRCUIT_OPEN")
        self.assertEqual(len(desktop.actions), 1)
        self.assertEqual(res.trace.summary()["guard_blocks"], 1)

    def test_cli_agent_demo_and_jsonl_flag(self) -> None:
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-m", "pulso_sdk", "agent-demo"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        self.assertIn("GUARD_BLOCKED", proc.stdout)
        self.assertIn("POSTCONDITION_FAILED", proc.stdout)
        self.assertIn("GOAL_COMPLETED", proc.stdout)
        self.assertIn("Unauthorized actions: 0", proc.stdout)

        proc_json = subprocess.run(
            [sys.executable, "-m", "pulso_sdk", "agent-demo", "--jsonl"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        restored = ExecutionTrace.from_jsonl(proc_json.stdout)
        self.assertGreater(len(restored.events), 10)
        phases = {ev.phase for ev in restored.events}
        self.assertEqual(phases, {"OBSERVE", "PLAN", "GUARD", "ACT", "VERIFY", "RECOVER"})


if __name__ == "__main__":
    unittest.main()
