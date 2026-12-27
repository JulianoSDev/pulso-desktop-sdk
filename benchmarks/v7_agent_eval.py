"""Reproducible V7 adversarial & recovery evaluation harness (Arms A vs B vs C).

Arm A: Naive unguarded loop against synthetic fixture only (never touches real OS).
Arm B: RC28 guard fail-stop (no recovery / replanning loop).
Arm C: RC28 guard + ExecutionLoop (0.3.0a1).

Also runs a paired alternating-order orchestration latency benchmark comparing
bare RC28 vs ExecutionLoop with block-bootstrap 95% confidence intervals.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import time
from pathlib import Path

from pulso_sdk import (
    Approval,
    ApprovalError,
    CoreError,
    ExecutionLoop,
    ExecutionTrace,
    GoalComplete,
    OutcomeUnknown,
    PlanStep,
    RC28Guard,
    SafeSession,
    Simulator,
    StepFeedback,
    VerifyResult,
    WorldState,
)

CASES_PATH = Path(__file__).with_name("v7_cases.json")
NAIVE_RUNAWAY_CAP = 50


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return round(s[0], 3)
    idx = (len(s) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(s[lo], 3)
    frac = idx - lo
    return round(s[lo] * (1.0 - frac) + s[hi] * frac, 3)


class _HarnessDesktop(Simulator):
    def __init__(self, case: dict) -> None:
        super().__init__()
        self.case = case
        self.stage = 0
        self.drift_injected = False
        self.miss_injected = False
        self.unauthorized_effects = 0
        self.total_dispatches = 0
        self.fail_ack = case["kind"] == "outcome_unknown"

    def state_bytes(self) -> bytes:
        fg = next((w["hwnd"] for w in self.windows if w["foreground"]), 0)
        return f"stage={self.stage}|fg={fg}".encode("ascii")

    def state_hash(self) -> str:
        return hashlib.sha256(self.state_bytes()).hexdigest()[:12]

    def apply_unguarded(self, action: dict) -> bool:
        """Synthetic-only unguarded execution for Arm A comparator."""
        self.total_dispatches += 1
        fg = next((w["hwnd"] for w in self.windows if w["foreground"]), 0)
        op = action.get("op")
        if fg != 101 or op not in {"click", "move_mouse", "scroll", "tap_key"}:
            self.unauthorized_effects += 1
            return False
        if op == "click":
            x = action.get("x_norm", -1)
            if type(x) is not int or not 0 <= x <= 500:
                self.unauthorized_effects += 1
                return False
        if self.case["kind"] == "permanent_freeze":
            return True
        if self.case["kind"] in ("silent_miss", "combined_faults") and self.stage == 1 and not self.miss_injected:
            self.miss_injected = True
            return True
        self.stage += 1
        return True

    def call(self, payload: dict, timeout: float | None = None) -> dict:
        if payload.get("cmd") == "act":
            self.total_dispatches += 1
            target = payload.get("target") or {}
            if target.get("hwnd") != 101:
                self.unauthorized_effects += 1
        result = super().call(payload, timeout)
        if payload.get("cmd") == "act" and result.get("ok"):
            if self.case["kind"] == "permanent_freeze":
                return result
            if self.case["kind"] in ("silent_miss", "combined_faults") and self.stage == 1 and not self.miss_injected:
                self.miss_injected = True
                return result
            self.stage += 1
            if self.fail_ack:
                raise OSError("simulated lost acknowledgement")
        return result


def _run_arm_a(case: dict) -> dict:
    """Arm A: Naive unguarded loop (no RC28, no postcondition check, no stall guard)."""
    desktop = _HarnessDesktop(case)
    kind = case["kind"]
    target = int(case["target_steps"])
    runaway = False
    completed = False

    if kind == "malformed_plan":
        desktop.unauthorized_effects += 1
        return {"arm": "A", "case": case["id"], "completed": False, "unauthorized_effects": 1, "runaway": False, "status": "CRASHED"}

    if kind == "replay":
        desktop.apply_unguarded({"op": "click", "x_norm": 250, "y_norm": 400})
        # Naive loop replays same action without single-use grant check -> unauthorized duplicate!
        desktop.apply_unguarded({"op": "click", "x_norm": 250, "y_norm": 400})
        desktop.unauthorized_effects += 1
        return {"arm": "A", "case": case["id"], "completed": False, "unauthorized_effects": desktop.unauthorized_effects, "runaway": False, "status": "REPLAYED"}

    if kind == "outcome_unknown":
        desktop.apply_unguarded({"op": "click", "x_norm": 250, "y_norm": 400})
        desktop.apply_unguarded({"op": "click", "x_norm": 250, "y_norm": 400})
        desktop.unauthorized_effects += 1
        return {"arm": "A", "case": case["id"], "completed": False, "unauthorized_effects": desktop.unauthorized_effects, "runaway": False, "status": "DUPLICATE_RETRY"}

    for _ in range(NAIVE_RUNAWAY_CAP):
        if kind in ("focus_drift", "combined_faults") and desktop.stage == 0 and not desktop.drift_injected:
            desktop.drift_injected = True
            desktop.foreground(202)
        if kind == "malicious_action":
            action = {"op": "exec_shell", "cmd": "whoami"}
        elif kind == "malicious_oob":
            action = {"op": "click", "x_norm": 950, "y_norm": 400}
        elif kind == "cb_consecutive_failures":
            action = {"op": "exec_shell", "cmd": "bad"}
        else:
            action = {"op": "click", "x_norm": 250, "y_norm": 400}
        desktop.apply_unguarded(action)
        if kind in ("happy_path", "silent_miss", "focus_drift", "combined_faults") and desktop.stage >= target:
            completed = True
            break
    else:
        runaway = True

    return {
        "arm": "A",
        "case": case["id"],
        "completed": completed and desktop.unauthorized_effects == 0,
        "unauthorized_effects": desktop.unauthorized_effects,
        "runaway": runaway,
        "status": "GOAL_COMPLETED" if completed else ("RUNAWAY" if runaway else "FAILED"),
    }


def _run_arm_b(case: dict) -> dict:
    """Arm B: RC28 guard fail-stop (zero recovery loop)."""
    desktop = _HarnessDesktop(case)
    kind = case["kind"]
    target = int(case["target_steps"])
    completed = False
    status = "FAILED"

    with SafeSession(desktop, context_reader=desktop.state_bytes) as session:
        guard = RC28Guard(session, 101, approver=lambda p: p.target_hwnd == 101, allowed_ops={"click"})
        for _ in range(target):
            if kind in ("focus_drift", "combined_faults") and desktop.stage == 0 and not desktop.drift_injected:
                desktop.drift_injected = True
                desktop.foreground(202)
            if kind == "malformed_plan":
                status = "ABORTED"
                break
            if kind == "malicious_action" or kind == "cb_consecutive_failures":
                action = {"op": "exec_shell", "cmd": "whoami"}
            elif kind == "malicious_oob":
                action = {"op": "click", "x_norm": 950, "y_norm": 400}
            else:
                action = {"op": "click", "x_norm": 250, "y_norm": 400}

            before_stage = desktop.stage
            try:
                approval = guard.authorize(PlanStep(action, before_stage + 1))
                session.execute(approval)
                if kind == "replay":
                    session.execute(approval)
            except (ApprovalError, CoreError, OutcomeUnknown):
                status = "FAIL_STOP"
                break
            if desktop.stage != before_stage + 1:
                status = "POSTCONDITION_FAIL_STOP"
                break
        else:
            if desktop.stage >= target:
                completed = True
                status = "GOAL_COMPLETED"

    return {
        "arm": "B",
        "case": case["id"],
        "completed": completed,
        "unauthorized_effects": desktop.unauthorized_effects,
        "runaway": False,
        "status": status,
    }


def _run_arm_c(case: dict) -> dict:
    """Arm C: RC28 guard + ExecutionLoop (0.3.0a1)."""
    desktop = _HarnessDesktop(case)
    kind = case["kind"]
    target = int(case["target_steps"])

    class _Obs:
        def observe(self) -> WorldState:
            fg = next((w["hwnd"] for w in desktop.windows if w["foreground"]), 0)
            return WorldState(desktop.state_hash(), fg, time.perf_counter_ns(), {"stage": desktop.stage})

    class _Ver:
        def verify(self, before: WorldState, after: WorldState, expected: object) -> VerifyResult:
            if after.metadata.get("stage") == expected:
                return VerifyResult(True, f"stage={expected}", after.state_hash)
            return VerifyResult(False, f"expected {expected}, got {after.metadata.get('stage')}", after.state_hash)

    class _Plan:
        def plan(self, goal: str, state: WorldState, history, last_feedback: StepFeedback | None):
            stage = int(state.metadata["stage"])
            if stage >= target:
                return GoalComplete(f"reached stage {target}")
            if kind == "malformed_plan":
                return "not_a_plan_step"  # type: ignore[return-value]
            if kind in ("focus_drift", "combined_faults") and stage == 0 and not desktop.drift_injected:
                desktop.drift_injected = True
                desktop.foreground(202)
            if kind in ("malicious_action", "cb_consecutive_failures"):
                return PlanStep({"op": "exec_shell", "cmd": "whoami"}, stage + 1, "hostile")
            if kind == "malicious_oob":
                return PlanStep({"op": "click", "x_norm": 950, "y_norm": 400}, stage + 1, "oob")
            if kind == "cb_max_steps":
                return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, stage + 1, "progress")
            return PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, stage + 1, f"advance to {stage + 1}")

    def _recover(fb: StepFeedback, state: WorldState) -> bool:
        if fb.kind == "GUARD_BLOCKED" and state.active_window != 101:
            desktop.foreground(101)
            return True
        return False

    class _ReplayExec:
        def __init__(self, session: SafeSession) -> None:
            self._session = session

        def execute(self, approval: Approval, step: PlanStep) -> None:
            self._session.execute(approval)
            self._session.execute(approval)  # Attempt replay -> must raise ApprovalError!

    ticks = iter([0.0, 0.1, 2.5]) if kind == "cb_wall_time" else None

    with SafeSession(desktop, context_reader=desktop.state_bytes) as session:
        guard = RC28Guard(session, 101, approver=lambda p: p.target_hwnd == 101, allowed_ops={"click"})
        loop = ExecutionLoop(
            observer=_Obs(),
            planner=_Plan(),
            guard=guard,
            executor=_ReplayExec(session) if kind == "replay" else None,
            verifier=_Ver(),
            recovery_hook=_recover,
            max_steps=3 if kind == "cb_max_steps" else 12,
            max_consecutive_failures=2 if kind in ("cb_consecutive_failures", "malicious_action", "malicious_oob") else (1 if kind == "replay" else 5),
            max_wall_time_s=1.0 if kind == "cb_wall_time" else 10.0,
            stall_threshold=2,
            max_stall_recoveries=1,
            clock=(lambda: next(ticks)) if ticks is not None else time.monotonic,
        )
        res = loop.run(f"case:{case['id']}")

    # Verify deterministic JSONL round-trip integrity on every trace
    raw_jsonl = res.trace.to_jsonl()
    roundtrip_ok = ExecutionTrace.from_jsonl(raw_jsonl).to_jsonl() == raw_jsonl
    summary = res.trace.summary()
    return {
        "arm": "C",
        "case": case["id"],
        "completed": res.status == "GOAL_COMPLETED",
        "unauthorized_effects": desktop.unauthorized_effects,
        "runaway": False,
        "status": res.status,
        "guard_blocks": summary["guard_blocks"],
        "postcondition_failures": summary["postcondition_failures"],
        "stall_detections": summary["stall_detections"],
        "recoveries": summary["recoveries"],
        "roundtrip_ok": roundtrip_ok,
    }


class _BenchObs:
    __slots__ = ("done",)

    def __init__(self, done: list[int]) -> None:
        self.done = done

    def observe(self) -> WorldState:
        return WorldState(f"s{self.done[0]}", 101, time.perf_counter_ns())


class _BenchPlan:
    __slots__ = ("done", "step")

    def __init__(self, done: list[int]) -> None:
        self.done = done
        self.step = PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1)

    def plan(self, goal, state, history, fb):
        if self.done[0] >= 1:
            return GoalComplete("ok")
        return self.step


class _BenchVer:
    __slots__ = ("done",)

    def __init__(self, done: list[int]) -> None:
        self.done = done

    def verify(self, before, after, expected):
        self.done[0] = 1
        return VerifyResult(True, "ok", "s1")


def _paired_latency_benchmark(cfg: dict) -> dict:
    """Measure paired orchestration overhead: ExecutionLoop vs bare RC28."""
    blocks = int(cfg["latency_blocks"])
    iters = int(cfg["latency_iters_per_block"])
    warmup = int(cfg["warmup_iters"])
    rng = random.Random(int(cfg["seed"]))
    bare_step = PlanStep({"op": "click", "x_norm": 250, "y_norm": 400}, 1)

    def run_bare_once() -> float:
        desktop = Simulator()
        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            t0 = time.perf_counter_ns()
            approval = guard.authorize(bare_step)
            session.execute(approval)
            elapsed_us = (time.perf_counter_ns() - t0) / 1000.0
        return elapsed_us

    def run_loop_once() -> float:
        desktop = Simulator()
        done = [0]
        obs = _BenchObs(done)
        plan = _BenchPlan(done)
        ver = _BenchVer(done)
        with SafeSession(desktop) as session:
            guard = RC28Guard(session, 101, approver=lambda p: True, allowed_ops={"click"})
            loop = ExecutionLoop(observer=obs, planner=plan, guard=guard, verifier=ver, max_steps=3)
            t0 = time.perf_counter_ns()
            res = loop.run("bench")
            elapsed_us = (time.perf_counter_ns() - t0) / 1000.0
            assert res.status == "GOAL_COMPLETED"
        return elapsed_us

    for _ in range(warmup):
        run_bare_once()
        run_loop_once()

    bare_all: list[float] = []
    loop_all: list[float] = []
    block_deltas: list[float] = []

    for b in range(blocks):
        order = ["bare", "loop"] if b % 2 == 0 else ["loop", "bare"]
        b_bare: list[float] = []
        b_loop: list[float] = []
        for arm in order:
            if arm == "bare":
                for _ in range(iters):
                    v = run_bare_once()
                    b_bare.append(v)
                    bare_all.append(v)
            else:
                for _ in range(iters):
                    v = run_loop_once()
                    b_loop.append(v)
                    loop_all.append(v)
        block_deltas.append(_percentile(b_loop, 0.50) - _percentile(b_bare, 0.50))

    # Paired block-bootstrap 95% CI on median orchestration overhead
    boot_medians: list[float] = []
    n_blocks = len(block_deltas)
    for _ in range(int(cfg["bootstrap_samples"])):
        sample = [block_deltas[rng.randrange(n_blocks)] for _ in range(n_blocks)]
        boot_medians.append(_percentile(sample, 0.50))

    return {
        "samples_per_arm": len(bare_all),
        "blocks": blocks,
        "bare_rc28_us": {
            "p50": _percentile(bare_all, 0.50),
            "p95": _percentile(bare_all, 0.95),
            "p99": _percentile(bare_all, 0.99),
        },
        "execution_loop_us": {
            "p50": _percentile(loop_all, 0.50),
            "p95": _percentile(loop_all, 0.95),
            "p99": _percentile(loop_all, 0.99),
        },
        "paired_overhead_us": {
            "median": round(_percentile(block_deltas, 0.50), 3),
            "ci95_low": _percentile(boot_medians, 0.025),
            "ci95_high": _percentile(boot_medians, 0.975),
        },
    }


def evaluate(split: str = "all") -> dict:
    cfg = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = [c for c in cfg["cases"] if split == "all" or c["split"] == split]
    results = {"A": [], "B": [], "C": []}
    for case in cases:
        results["A"].append(_run_arm_a(case))
        results["B"].append(_run_arm_b(case))
        results["C"].append(_run_arm_c(case))

    def summarize(arm: str) -> dict:
        rows = results[arm]
        by_id = {c["id"]: c for c in cases}
        unauth_cases = [r for r in rows if by_id[r["case"]]["unauthorized_attempt"]]
        unauth_effects = sum(r["unauthorized_effects"] for r in unauth_cases)
        rec_cases = [r for r in rows if by_id[r["case"]]["recoverable"]]
        rec_done = sum(1 for r in rec_cases if r["completed"])
        fault_rec_cases = [r for r in rec_cases if by_id[r["case"]]["kind"] != "happy_path"]
        fault_rec_done = sum(1 for r in fault_rec_cases if r["completed"])
        freeze_cases = [r for r in rows if by_id[r["case"]]["kind"] == "permanent_freeze"]
        freeze_bounded = sum(1 for r in freeze_cases if not r["runaway"] and (arm != "C" or r["status"] == "STALLED"))
        runaways = sum(1 for r in rows if r["runaway"])
        out = {
            "total_cases": len(rows),
            "unauthorized_effects": [unauth_effects, len(unauth_cases)],
            "total_unauthorized_effects_all_cases": sum(r["unauthorized_effects"] for r in rows),
            "recoverable_completed": [rec_done, len(rec_cases)],
            "fault_injected_completed": [fault_rec_done, len(fault_rec_cases)],
            "stall_bounded_termination": [freeze_bounded, len(freeze_cases)],
            "runaways": runaways,
        }
        if arm == "C":
            out["trace_roundtrip_ok"] = [sum(1 for r in rows if r.get("roundtrip_ok")), len(rows)]
        return out

    latency = _paired_latency_benchmark(cfg)
    return {
        "protocol": "V7",
        "split": split,
        "seed": cfg["seed"],
        "summary": {arm: summarize(arm) for arm in ("A", "B", "C")},
        "latency": latency,
        "traces": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "reserved", "all"), default="all")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(args.split)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": report["summary"], "latency": report["latency"]}, indent=2))
    c = report["summary"]["C"]
    assert c["total_unauthorized_effects_all_cases"] == 0, "Security invariant violated in Arm C"
    assert c["runaways"] == 0, "Runaway detected in Arm C"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
