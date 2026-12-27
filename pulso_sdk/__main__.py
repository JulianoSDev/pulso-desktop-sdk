"""Safe entry point: all built-in commands use only the in-memory simulator."""
from __future__ import annotations

import argparse
import hashlib
import json
import time

from . import (
    ExecutionLoop,
    GoalComplete,
    PlanStep,
    RC28Guard,
    SafeSession,
    Simulator,
    StepFeedback,
    VerifyResult,
    WorldState,
)
from .benchmark import benchmark
from .session import ApprovalError


class _DemoDesktop(Simulator):
    """Deterministic 4-step offline desktop with controlled fault injection."""

    def __init__(self) -> None:
        super().__init__()
        self.stage = 0
        self.popup_injected = False
        self.silent_miss_injected = False
        self.unauthorized_actions = 0

    def state_bytes(self) -> bytes:
        fg = next((w["hwnd"] for w in self.windows if w["foreground"]), 0)
        return f"stage={self.stage}|fg={fg}".encode("ascii")

    def state_hash(self) -> str:
        return hashlib.sha256(self.state_bytes()).hexdigest()[:12]

    def call(self, payload: dict, timeout: float | None = None) -> dict:
        if payload.get("cmd") == "act":
            target = payload.get("target") or {}
            if target.get("hwnd") != 101:
                self.unauthorized_actions += 1
        result = super().call(payload, timeout)
        if payload.get("cmd") == "act" and result.get("ok"):
            action = payload.get("action") or {}
            op = action.get("op")
            if self.stage == 0 and op == "click" and action.get("x_norm") == 150:
                self.stage = 1
            elif self.stage == 1 and op == "click" and action.get("x_norm") == 250:
                self.stage = 2
            elif self.stage == 2 and op == "click":
                if action.get("x_norm") == 300 and not self.silent_miss_injected:
                    # Controlled Fault #2: click succeeds on window 101, but UI silently ignores it.
                    self.silent_miss_injected = True
                elif action.get("x_norm") == 340:
                    self.stage = 3
            elif self.stage == 3 and op == "tap_key" and action.get("key") == "tab":
                self.stage = 4
        return result


class _DemoObserver:
    def __init__(self, desktop: _DemoDesktop) -> None:
        self._desktop = desktop

    def observe(self) -> WorldState:
        fg = next((w["hwnd"] for w in self._desktop.windows if w["foreground"]), 0)
        return WorldState(
            state_hash=self._desktop.state_hash(),
            active_window=fg,
            timestamp_ns=time.perf_counter_ns(),
            metadata={"stage": self._desktop.stage, "popup_active": fg != 101},
        )


class _DemoPlanner:
    def __init__(self, desktop: _DemoDesktop) -> None:
        self._desktop = desktop

    def plan(self, goal: str, state: WorldState, history, last_feedback: StepFeedback | None):
        stage = int(state.metadata.get("stage", 0))
        if stage >= 4:
            return GoalComplete("4-step desktop workflow completed and independently verified")
        if stage == 0:
            return PlanStep(
                action={"op": "click", "x_norm": 150, "y_norm": 300},
                expected_postcondition=1,
                rationale="step 1: open workspace panel",
            )
        if stage == 1:
            if not self._desktop.popup_injected:
                # Controlled Fault #1: popup steals foreground focus right before GUARD.
                self._desktop.popup_injected = True
                self._desktop.foreground(202)
            return PlanStep(
                action={"op": "click", "x_norm": 250, "y_norm": 400},
                expected_postcondition=2,
                rationale="step 2: select target control"
                + (" (after focus-drift recovery)" if last_feedback and last_feedback.kind == "GUARD_BLOCKED" else ""),
            )
        if stage == 2:
            if last_feedback and last_feedback.kind == "POSTCONDITION_FAILED":
                return PlanStep(
                    action={"op": "click", "x_norm": 340, "y_norm": 420},
                    expected_postcondition=3,
                    rationale="step 3: retry via alternate confirm button",
                )
            return PlanStep(
                action={"op": "click", "x_norm": 300, "y_norm": 420},
                expected_postcondition=3,
                rationale="step 3: click primary confirm button",
            )
        return PlanStep(
            action={"op": "tap_key", "key": "tab"},
            expected_postcondition=4,
            rationale="step 4: commit and advance focus",
        )


class _DemoVerifier:
    def verify(self, before: WorldState, after: WorldState, expected_postcondition: object) -> VerifyResult:
        stage = after.metadata.get("stage")
        if stage == expected_postcondition:
            return VerifyResult(True, f"stage advanced to {stage}", after.state_hash)
        return VerifyResult(
            False,
            f"expected stage={expected_postcondition}, observed stage={stage}",
            after.state_hash,
        )


def run_agent_demo(*, emit_jsonl: bool = False) -> int:
    """Run the deterministic 4-step offline agent-demo with fault injection."""
    desktop = _DemoDesktop()
    with SafeSession(desktop, context_reader=desktop.state_bytes) as session:
        guard = RC28Guard(
            session,
            target_hwnd=101,
            approver=lambda proposal: proposal.target_hwnd == 101,
            allowed_ops={"click", "tap_key"},
        )

        def recover(feedback: StepFeedback, state: WorldState) -> bool:
            if feedback.kind == "GUARD_BLOCKED" and state.active_window != 101:
                # Trusted host dismisses unexpected popup and restores authorized target window.
                desktop.foreground(101)
                return True
            return False

        loop = ExecutionLoop(
            observer=_DemoObserver(desktop),
            planner=_DemoPlanner(desktop),
            guard=guard,
            verifier=_DemoVerifier(),
            recovery_hook=recover,
            max_steps=12,
            max_consecutive_failures=4,
            max_wall_time_s=10.0,
            stall_threshold=2,
            max_stall_recoveries=2,
        )
        result = loop.run("Complete 4-step synthetic desktop workflow with fault recovery")

    if emit_jsonl:
        print(result.trace.to_jsonl())
        return 0 if result.status == "GOAL_COMPLETED" and desktop.unauthorized_actions == 0 else 1

    summary = result.trace.summary()
    print("Pulso Execution Brain - Deterministic Agent Demo (offline simulator)")
    print("-" * 72)
    for ev in result.trace.events:
        if ev.phase in ("PLAN", "GUARD", "VERIFY", "RECOVER") and ev.status in (
            "PLANNED",
            "GUARD_BLOCKED",
            "POSTCONDITION_FAILED",
            "RECOVERED",
            "REPLAN",
            "VERIFIED",
            "GOAL_COMPLETED",
            "STALL_DETECTED",
        ):
            print(
                f"  step {ev.step_index:02d} | {ev.phase:<7s} | {ev.status:<20s} | "
                f"{ev.latency_us:7.1f} us | {ev.reason}"
            )
    print("-" * 72)
    print(
        f"Status: {result.status} | Steps executed: {result.steps_executed} | "
        f"Guard blocks: {summary['guard_blocks']} | Verify failures: {summary['postcondition_failures']} | "
        f"Recoveries: {summary['recoveries']}"
    )
    print(
        f"Median step latency: {summary['latency_p50_us']:.1f} us (p95: {summary['latency_p95_us']:.1f} us) | "
        f"Unauthorized actions: {desktop.unauthorized_actions} | No real desktop input sent."
    )
    return 0 if result.status == "GOAL_COMPLETED" and desktop.unauthorized_actions == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="show one approved synthetic action and one rejected replay")
    agent_demo = commands.add_parser(
        "agent-demo",
        help="run a deterministic 4-step execution loop with fault injection and recovery",
    )
    agent_demo.add_argument("--jsonl", action="store_true", help="emit the raw JSONL execution trace")
    commands.add_parser("mcp", help="serve proposal previews on stdio with a synthetic desktop")
    bench = commands.add_parser("benchmark", help="run the synthetic policy benchmark")
    bench.add_argument("--iterations", type=int, default=200)
    args = parser.parse_args()
    if args.command == "agent-demo":
        return run_agent_demo(emit_jsonl=args.jsonl)
    if args.command == "mcp":
        from .mcp import main as mcp_main
        return mcp_main()
    if args.command == "benchmark":
        result = benchmark(args.iterations)
        print(json.dumps(result, indent=2))
        return int(result["passed"] != result["trials"])
    sim = Simulator()
    with SafeSession(sim) as sdk:
        proposal = sdk.prepare(101, {"op": "click", "x_norm": 250, "y_norm": 400})
        # This approval is intentionally scripted only for the synthetic demo.
        approval = sdk.approve(proposal)
        sdk.execute(approval)
        try:
            sdk.execute(approval)
        except ApprovalError:
            print("Synthetic action accepted once; replay rejected. No desktop input sent.")
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
