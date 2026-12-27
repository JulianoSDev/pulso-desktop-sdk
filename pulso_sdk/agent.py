"""Deterministic 6-phase Execution Brain & Agent Runtime above the RC28 safety boundary.

Phases: OBSERVE -> PLAN -> GUARD -> ACT -> VERIFY -> RECOVER

Zero mandatory runtime dependencies (Python 3.11+ standard library only).
Every planned action MUST obtain a fresh single-use RC28 ``Approval`` before any
executor is invoked. Uncertain dispatch outcomes (``OutcomeUnknown``) halt the
loop immediately and never trigger automatic retries.
"""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from .session import (
    Approval,
    ApprovalError,
    CoreError,
    OutcomeUnknown,
    Proposal,
    SafeSession,
)

PHASE_OBSERVE = "OBSERVE"
PHASE_PLAN = "PLAN"
PHASE_GUARD = "GUARD"
PHASE_ACT = "ACT"
PHASE_VERIFY = "VERIFY"
PHASE_RECOVER = "RECOVER"

STATUS_GOAL_COMPLETED = "GOAL_COMPLETED"
STATUS_ABORTED = "ABORTED"
STATUS_STALLED = "STALLED"
STATUS_CIRCUIT_OPEN = "CIRCUIT_OPEN"
STATUS_TIMED_OUT = "TIMED_OUT"

_EMPTY_MAPPING: Mapping[str, object] = MappingProxyType({})


def _pos_int(name: str, value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _non_neg_int(name: str, value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _pos_float(name: str, value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(float(value)) or float(value) <= 0.0:
        raise ValueError(f"{name} must be a finite positive number")
    return float(value)


def _freeze_mapping(raw: Mapping[str, object] | None) -> Mapping[str, object]:
    if not raw:
        return _EMPTY_MAPPING
    return MappingProxyType(dict(raw))


def _percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 3)
    idx = (len(sorted_values) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_values[lo], 3)
    frac = idx - lo
    return round(sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac, 3)


@dataclass(frozen=True, slots=True)
class WorldState:
    """Immutable snapshot of observable environment state."""

    state_hash: str
    active_window: int
    timestamp_ns: int
    metadata: Mapping[str, object] = field(default_factory=lambda: _EMPTY_MAPPING)

    def __post_init__(self) -> None:
        if type(self.state_hash) is not str or not self.state_hash:
            raise ValueError("state_hash must be a non-empty string")
        if type(self.active_window) is not int or self.active_window < 0:
            raise ValueError("active_window must be a non-negative integer")
        if type(self.timestamp_ns) is not int or self.timestamp_ns < 0:
            raise ValueError("timestamp_ns must be a non-negative integer")
        if self.metadata is not _EMPTY_MAPPING:
            if not isinstance(self.metadata, Mapping):
                raise TypeError("metadata must be a mapping")
            object.__setattr__(self, "metadata", _freeze_mapping(self.metadata))


@dataclass(frozen=True, slots=True)
class PlanStep:
    """Single proposed action with an expected postcondition and rationale."""

    action: Mapping[str, object]
    expected_postcondition: object = None
    rationale: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.action, Mapping):
            object.__setattr__(self, "action", _freeze_mapping(self.action))
        if type(self.rationale) is not str:
            raise TypeError("rationale must be a string")


@dataclass(frozen=True, slots=True)
class GoalComplete:
    """Planner signal that the goal is already satisfied."""

    summary: str = "goal satisfied"


@dataclass(frozen=True, slots=True)
class PlanAbort:
    """Planner signal to stop execution safely."""

    reason: str = "planner aborted"


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """Independent post-action state check."""

    ok: bool
    reason: str
    observed_hash: str


@dataclass(frozen=True, slots=True)
class StepFeedback:
    """Structured feedback fed back to the planner during RECOVER."""

    kind: str
    reason: str
    step_index: int
    observed_hash: str
    details: Mapping[str, object] = field(default_factory=lambda: _EMPTY_MAPPING)

    def __post_init__(self) -> None:
        if self.details is not _EMPTY_MAPPING:
            object.__setattr__(self, "details", _freeze_mapping(self.details))


@dataclass(frozen=True, slots=True)
class TraceEvent:
    """Immutable deterministic trace event for JSONL replay and telemetry."""

    step_index: int
    phase: str
    status: str
    latency_us: float
    state_hash: str
    reason: str
    timestamp_ns: int

    def to_dict(self) -> dict[str, object]:
        return {
            "step_index": self.step_index,
            "phase": self.phase,
            "status": self.status,
            "latency_us": round(float(self.latency_us), 3),
            "state_hash": self.state_hash,
            "reason": self.reason,
            "timestamp_ns": self.timestamp_ns,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, object]) -> TraceEvent:
        return cls(
            step_index=int(raw["step_index"]),
            phase=str(raw["phase"]),
            status=str(raw["status"]),
            latency_us=float(raw["latency_us"]),
            state_hash=str(raw["state_hash"]),
            reason=str(raw["reason"]),
            timestamp_ns=int(raw["timestamp_ns"]),
        )


class ExecutionTrace:
    """Append-only execution trace supporting deterministic JSONL serialization."""

    __slots__ = ("_events", "final_status")

    def __init__(self, events: Sequence[TraceEvent] = (), final_status: str = "") -> None:
        self._events: list[TraceEvent] = list(events)
        self.final_status = final_status

    @property
    def events(self) -> tuple[TraceEvent, ...]:
        return tuple(self._events)

    def append(self, event: TraceEvent) -> None:
        self._events.append(event)

    def to_jsonl(self) -> str:
        return "\n".join(json.dumps(ev.to_dict(), sort_keys=True, separators=(",", ":")) for ev in self._events)

    @classmethod
    def from_jsonl(cls, text: str) -> ExecutionTrace:
        events: list[TraceEvent] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            events.append(TraceEvent.from_dict(json.loads(stripped)))
        return cls(events)

    def summary(self) -> dict[str, object]:
        step_indices = {ev.step_index for ev in self._events if ev.step_index >= 0}
        per_step_us: dict[int, float] = {}
        guard_blocks = 0
        postcondition_failures = 0
        stall_detections = 0
        recoveries = 0
        outcome_unknowns = 0
        for ev in self._events:
            if ev.step_index >= 0:
                per_step_us[ev.step_index] = per_step_us.get(ev.step_index, 0.0) + ev.latency_us
            if ev.status == "GUARD_BLOCKED":
                guard_blocks += 1
            elif ev.status == "POSTCONDITION_FAILED":
                postcondition_failures += 1
            elif ev.status == "STALL_DETECTED":
                stall_detections += 1
            elif ev.phase == PHASE_RECOVER and ev.status in ("RECOVERED", "REPLAN"):
                recoveries += 1
            elif ev.status == "OUTCOME_UNKNOWN":
                outcome_unknowns += 1
        step_latencies = sorted(per_step_us.values())
        return {
            "status": self.final_status,
            "total_steps": len(step_indices),
            "total_events": len(self._events),
            "guard_blocks": guard_blocks,
            "postcondition_failures": postcondition_failures,
            "stall_detections": stall_detections,
            "recoveries": recoveries,
            "outcome_unknowns": outcome_unknowns,
            "latency_p50_us": _percentile(step_latencies, 0.50),
            "latency_p95_us": _percentile(step_latencies, 0.95),
            "latency_p99_us": _percentile(step_latencies, 0.99),
            "total_latency_us": round(sum(step_latencies), 3),
        }


@runtime_checkable
class Observer(Protocol):
    def observe(self) -> WorldState: ...


@runtime_checkable
class Planner(Protocol):
    def plan(
        self,
        goal: str,
        state: WorldState,
        history: Sequence[TraceEvent],
        last_feedback: StepFeedback | None,
    ) -> PlanStep | GoalComplete | PlanAbort: ...


@runtime_checkable
class Executor(Protocol):
    def execute(self, approval: Approval, step: PlanStep) -> None: ...


@runtime_checkable
class Verifier(Protocol):
    def verify(self, before: WorldState, after: WorldState, expected_postcondition: object) -> VerifyResult: ...


class RC28Guard:
    """Mandatory RC28 authorization boundary bridging PlanStep -> single-use Approval.

    Ensures every action is bound to a fresh ``SafeSession`` observation, passes
    closed-schema validation and host-side approval, and never exposes the
    transport or approval channel to the planner.
    """

    def __init__(
        self,
        session: SafeSession,
        target_hwnd: int,
        approver: Callable[[Proposal], bool],
        *,
        allowed_ops: frozenset[str] | set[str] | None = None,
    ) -> None:
        if not isinstance(session, SafeSession):
            raise TypeError("session must be a SafeSession")
        if not callable(approver):
            raise TypeError("approver must be callable")
        self._session = session
        self._target_hwnd = target_hwnd
        self._approver = approver
        self._allowed_ops = frozenset(allowed_ops) if allowed_ops is not None else None

    @property
    def session(self) -> SafeSession:
        return self._session

    @property
    def target_hwnd(self) -> int:
        return self._target_hwnd

    def authorize(self, step: PlanStep) -> Approval:
        """Bind a fresh observation, validate the action, and obtain a single-use Approval."""
        if not isinstance(step, PlanStep) or not isinstance(step.action, Mapping):
            raise ApprovalError("plan step must provide an action mapping")
        op = step.action.get("op")
        if self._allowed_ops is not None and (type(op) is not str or op not in self._allowed_ops):
            raise ApprovalError("operation outside guard allowlist")
        view = self._session.observe(self._target_hwnd)
        try:
            proposal = self._session.propose(view, step.action)
        except Exception:
            self._session.discard(view)
            raise
        try:
            decision = self._approver(proposal)
        except Exception as exc:  # noqa: BLE001 - host approver errors fail closed
            self._session.discard(proposal)
            raise ApprovalError(f"host approver failed: {exc}") from None
        if decision is not True:
            self._session.discard(proposal)
            raise ApprovalError("proposal denied by host approver")
        return self._session.approve(proposal)


class SessionExecutor:
    """Default RC28 executor dispatching only approved single-use handles."""

    def __init__(self, session: SafeSession) -> None:
        if not isinstance(session, SafeSession):
            raise TypeError("session must be a SafeSession")
        self._session = session

    def execute(self, approval: Approval, step: PlanStep) -> None:
        if type(approval) is not Approval:
            raise ApprovalError("executor requires a valid RC28 Approval handle")
        expected = step.expected_postcondition
        if self._session.checks_context and type(expected) is bytes:
            self._session.execute(approval, expected_context=expected)
        else:
            self._session.execute(approval)


@dataclass(frozen=True, slots=True)
class LoopResult:
    """Terminal result of an ``ExecutionLoop.run`` invocation."""

    status: str
    steps_executed: int
    summary: str
    trace: ExecutionTrace
    last_state: WorldState | None


class ExecutionLoop:
    """Deterministic 6-phase execution runtime: OBSERVE->PLAN->GUARD->ACT->VERIFY->RECOVER."""

    def __init__(
        self,
        *,
        observer: Observer,
        planner: Planner,
        guard: RC28Guard,
        verifier: Verifier,
        executor: Executor | None = None,
        recovery_hook: Callable[[StepFeedback, WorldState], bool] | None = None,
        max_steps: int = 20,
        max_consecutive_failures: int = 5,
        max_wall_time_s: float = 30.0,
        stall_threshold: int = 2,
        max_stall_recoveries: int = 2,
        clock: Callable[[], float] = time.monotonic,
        ns_clock: Callable[[], int] = time.perf_counter_ns,
    ) -> None:
        if not isinstance(guard, RC28Guard):
            raise TypeError("guard must be an RC28Guard instance (no bypass permitted)")
        self._observer = observer
        self._planner = planner
        self._guard = guard
        self._executor: Executor = executor if executor is not None else SessionExecutor(guard.session)
        self._verifier = verifier
        self._recovery_hook = recovery_hook
        self._max_steps = _pos_int("max_steps", max_steps)
        self._max_consecutive_failures = _pos_int("max_consecutive_failures", max_consecutive_failures)
        self._max_wall_time_s = _pos_float("max_wall_time_s", max_wall_time_s)
        self._stall_threshold = _pos_int("stall_threshold", stall_threshold)
        self._max_stall_recoveries = _non_neg_int("max_stall_recoveries", max_stall_recoveries)
        self._clock = clock
        self._ns_clock = ns_clock

    def _emit(
        self,
        trace: ExecutionTrace,
        step_index: int,
        phase: str,
        status: str,
        t0_ns: int,
        state_hash: str,
        reason: str,
    ) -> None:
        now_ns = self._ns_clock()
        latency_us = max(0.0, (now_ns - t0_ns) / 1000.0)
        trace.append(
            TraceEvent(
                step_index=step_index,
                phase=phase,
                status=status,
                latency_us=latency_us,
                state_hash=state_hash,
                reason=reason,
                timestamp_ns=now_ns,
            )
        )

    def _recover(
        self,
        trace: ExecutionTrace,
        step_index: int,
        feedback: StepFeedback,
        state: WorldState,
    ) -> tuple[StepFeedback, WorldState]:
        t0 = self._ns_clock()
        # Re-observe first so recovery hooks and feedback reflect post-fault reality.
        current_state = state
        try:
            observed = self._observer.observe()
            if isinstance(observed, WorldState):
                current_state = observed
        except Exception:  # noqa: BLE001
            current_state = state
        recovered = False
        if self._recovery_hook is not None:
            try:
                recovered = bool(self._recovery_hook(feedback, current_state))
            except Exception:  # noqa: BLE001 - recovery hook errors remain fail-closed
                recovered = False
        new_state = current_state
        if recovered:
            try:
                observed_after = self._observer.observe()
                if isinstance(observed_after, WorldState):
                    new_state = observed_after
            except Exception:  # noqa: BLE001
                recovered = False
        status = "RECOVERED" if recovered else "REPLAN"
        detail = f"{feedback.kind}: {feedback.reason}"
        self._emit(trace, step_index, PHASE_RECOVER, status, t0, new_state.state_hash, detail)
        updated_feedback = StepFeedback(
            kind=feedback.kind,
            reason=feedback.reason,
            step_index=step_index,
            observed_hash=new_state.state_hash,
            details={**dict(feedback.details), "recovered": recovered},
        )
        return updated_feedback, new_state

    def run(self, goal: str) -> LoopResult:
        """Execute bounded cognitive cycles until completion, stall, abort, or circuit trip."""
        if type(goal) is not str or not goal.strip():
            raise ValueError("goal must be a non-empty string")
        trace = ExecutionTrace()
        start_s = self._clock()
        last_feedback: StepFeedback | None = None
        last_state: WorldState | None = None
        last_observed_hash: str | None = None
        unchanged_streak = 0
        stall_recoveries = 0
        consecutive_failures = 0
        steps_executed = 0

        for step_index in range(self._max_steps):
            if self._clock() - start_s >= self._max_wall_time_s:
                t0 = self._ns_clock()
                self._emit(
                    trace,
                    step_index,
                    PHASE_OBSERVE,
                    STATUS_TIMED_OUT,
                    t0,
                    last_state.state_hash if last_state else "",
                    f"exceeded max_wall_time_s={self._max_wall_time_s}",
                )
                trace.final_status = STATUS_TIMED_OUT
                return LoopResult(
                    STATUS_TIMED_OUT,
                    steps_executed,
                    f"timed out after {self._max_wall_time_s}s",
                    trace,
                    last_state,
                )

            # 1. OBSERVE
            t0 = self._ns_clock()
            try:
                state = self._observer.observe()
                if not isinstance(state, WorldState):
                    raise TypeError("observer must return WorldState")
            except Exception as exc:  # noqa: BLE001
                self._emit(trace, step_index, PHASE_OBSERVE, "OBSERVE_FAILED", t0, "", str(exc))
                trace.final_status = STATUS_ABORTED
                return LoopResult(STATUS_ABORTED, steps_executed, f"observe failed: {exc}", trace, last_state)
            last_state = state
            self._emit(trace, step_index, PHASE_OBSERVE, "OK", t0, state.state_hash, f"window={state.active_window}")

            # Stall detection across consecutive unchanged observations
            if last_observed_hash is not None and state.state_hash == last_observed_hash:
                unchanged_streak += 1
            else:
                unchanged_streak = 0
                stall_recoveries = 0
                last_observed_hash = state.state_hash

            if unchanged_streak >= self._stall_threshold:
                t_stall = self._ns_clock()
                stall_reason = f"state_hash unchanged for {unchanged_streak} consecutive steps"
                self._emit(trace, step_index, PHASE_RECOVER, "STALL_DETECTED", t_stall, state.state_hash, stall_reason)
                if stall_recoveries >= self._max_stall_recoveries:
                    trace.final_status = STATUS_STALLED
                    return LoopResult(STATUS_STALLED, steps_executed, stall_reason, trace, state)
                stall_recoveries += 1
                stall_fb = StepFeedback(
                    kind="STALL_DETECTED",
                    reason=stall_reason,
                    step_index=step_index,
                    observed_hash=state.state_hash,
                    details={"unchanged_streak": unchanged_streak, "stall_recovery": stall_recoveries},
                )
                last_feedback, state = self._recover(trace, step_index, stall_fb, state)
                last_state = state
                if state.state_hash != last_observed_hash:
                    unchanged_streak = 0
                    stall_recoveries = 0
                    last_observed_hash = state.state_hash

            # 2. PLAN
            t0 = self._ns_clock()
            try:
                decision = self._planner.plan(goal, state, trace.events, last_feedback)
            except Exception as exc:  # noqa: BLE001
                self._emit(trace, step_index, PHASE_PLAN, "PLAN_ERROR", t0, state.state_hash, str(exc))
                trace.final_status = STATUS_ABORTED
                return LoopResult(STATUS_ABORTED, steps_executed, f"planner error: {exc}", trace, state)

            if isinstance(decision, GoalComplete):
                self._emit(trace, step_index, PHASE_PLAN, STATUS_GOAL_COMPLETED, t0, state.state_hash, decision.summary)
                trace.final_status = STATUS_GOAL_COMPLETED
                return LoopResult(STATUS_GOAL_COMPLETED, steps_executed, decision.summary, trace, state)

            if isinstance(decision, PlanAbort):
                self._emit(trace, step_index, PHASE_PLAN, STATUS_ABORTED, t0, state.state_hash, decision.reason)
                trace.final_status = STATUS_ABORTED
                return LoopResult(STATUS_ABORTED, steps_executed, decision.reason, trace, state)

            if not isinstance(decision, PlanStep):
                msg = f"malformed planner output: {type(decision).__name__}"
                self._emit(trace, step_index, PHASE_PLAN, "MALFORMED_PLAN", t0, state.state_hash, msg)
                trace.final_status = STATUS_ABORTED
                return LoopResult(STATUS_ABORTED, steps_executed, msg, trace, state)

            self._emit(
                trace,
                step_index,
                PHASE_PLAN,
                "PLANNED",
                t0,
                state.state_hash,
                decision.rationale or str(decision.action.get("op", "unknown")),
            )

            # 3. GUARD (mandatory RC28 boundary — zero bypass)
            t0 = self._ns_clock()
            try:
                approval = self._guard.authorize(decision)
                if type(approval) is not Approval:
                    raise ApprovalError("guard did not return a valid RC28 Approval")
            except (ApprovalError, CoreError) as exc:
                reason = str(exc) or type(exc).__name__
                self._emit(trace, step_index, PHASE_GUARD, "GUARD_BLOCKED", t0, state.state_hash, reason)
                consecutive_failures += 1
                fb = StepFeedback(
                    kind="GUARD_BLOCKED",
                    reason=reason,
                    step_index=step_index,
                    observed_hash=state.state_hash,
                    details={"consecutive_failures": consecutive_failures},
                )
                last_feedback, last_state = self._recover(trace, step_index, fb, state)
                if consecutive_failures >= self._max_consecutive_failures:
                    trace.final_status = STATUS_CIRCUIT_OPEN
                    return LoopResult(
                        STATUS_CIRCUIT_OPEN,
                        steps_executed,
                        f"max_consecutive_failures={self._max_consecutive_failures} reached",
                        trace,
                        last_state,
                    )
                continue

            self._emit(trace, step_index, PHASE_GUARD, "APPROVED", t0, state.state_hash, approval.proposal.action.op)

            # 4. ACT (only reachable with a valid fresh RC28 Approval)
            t0 = self._ns_clock()
            try:
                self._executor.execute(approval, decision)
            except OutcomeUnknown as exc:
                reason = str(exc) or "outcome unknown"
                self._emit(trace, step_index, PHASE_ACT, "OUTCOME_UNKNOWN", t0, state.state_hash, reason)
                trace.final_status = STATUS_ABORTED
                return LoopResult(
                    STATUS_ABORTED,
                    steps_executed,
                    f"halted on uncertain outcome (never auto-retry): {reason}",
                    trace,
                    state,
                )
            except (ApprovalError, CoreError) as exc:
                reason = str(exc) or type(exc).__name__
                self._emit(trace, step_index, PHASE_ACT, "GUARD_BLOCKED", t0, state.state_hash, reason)
                consecutive_failures += 1
                fb = StepFeedback(
                    kind="GUARD_BLOCKED",
                    reason=reason,
                    step_index=step_index,
                    observed_hash=state.state_hash,
                    details={"consecutive_failures": consecutive_failures},
                )
                last_feedback, last_state = self._recover(trace, step_index, fb, state)
                if consecutive_failures >= self._max_consecutive_failures:
                    trace.final_status = STATUS_CIRCUIT_OPEN
                    return LoopResult(
                        STATUS_CIRCUIT_OPEN,
                        steps_executed,
                        f"max_consecutive_failures={self._max_consecutive_failures} reached",
                        trace,
                        last_state,
                    )
                continue
            except Exception as exc:  # noqa: BLE001
                reason = str(exc) or type(exc).__name__
                self._emit(trace, step_index, PHASE_ACT, "EXECUTOR_ERROR", t0, state.state_hash, reason)
                consecutive_failures += 1
                fb = StepFeedback(
                    kind="EXECUTOR_ERROR",
                    reason=reason,
                    step_index=step_index,
                    observed_hash=state.state_hash,
                    details={"consecutive_failures": consecutive_failures},
                )
                last_feedback, last_state = self._recover(trace, step_index, fb, state)
                if consecutive_failures >= self._max_consecutive_failures:
                    trace.final_status = STATUS_CIRCUIT_OPEN
                    return LoopResult(
                        STATUS_CIRCUIT_OPEN,
                        steps_executed,
                        f"max_consecutive_failures={self._max_consecutive_failures} reached",
                        trace,
                        last_state,
                    )
                continue

            steps_executed += 1
            self._emit(trace, step_index, PHASE_ACT, "DISPATCHED", t0, state.state_hash, approval.proposal.action.op)

            # 5. VERIFY (independent postcondition readback)
            t0 = self._ns_clock()
            try:
                after_state = self._observer.observe()
                verify_res = self._verifier.verify(state, after_state, decision.expected_postcondition)
                if not isinstance(verify_res, VerifyResult):
                    raise TypeError("verifier must return VerifyResult")
            except Exception as exc:  # noqa: BLE001
                verify_res = VerifyResult(ok=False, reason=f"verifier error: {exc}", observed_hash=state.state_hash)
                after_state = state

            last_state = after_state
            if not verify_res.ok:
                self._emit(
                    trace,
                    step_index,
                    PHASE_VERIFY,
                    "POSTCONDITION_FAILED",
                    t0,
                    verify_res.observed_hash,
                    verify_res.reason,
                )
                consecutive_failures += 1
                fb = StepFeedback(
                    kind="POSTCONDITION_FAILED",
                    reason=verify_res.reason,
                    step_index=step_index,
                    observed_hash=verify_res.observed_hash,
                    details={"consecutive_failures": consecutive_failures},
                )
                last_feedback, last_state = self._recover(trace, step_index, fb, after_state)
                if consecutive_failures >= self._max_consecutive_failures:
                    trace.final_status = STATUS_CIRCUIT_OPEN
                    return LoopResult(
                        STATUS_CIRCUIT_OPEN,
                        steps_executed,
                        f"max_consecutive_failures={self._max_consecutive_failures} reached",
                        trace,
                        last_state,
                    )
                continue

            self._emit(trace, step_index, PHASE_VERIFY, "VERIFIED", t0, verify_res.observed_hash, verify_res.reason)
            consecutive_failures = 0
            last_feedback = None

        # Step budget exhausted
        t0 = self._ns_clock()
        self._emit(
            trace,
            self._max_steps,
            PHASE_RECOVER,
            STATUS_CIRCUIT_OPEN,
            t0,
            last_state.state_hash if last_state else "",
            f"max_steps={self._max_steps} reached",
        )
        trace.final_status = STATUS_CIRCUIT_OPEN
        return LoopResult(
            STATUS_CIRCUIT_OPEN,
            steps_executed,
            f"max_steps={self._max_steps} reached",
            trace,
            last_state,
        )
