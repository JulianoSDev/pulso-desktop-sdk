"""Claude Computer Use (computer_toolset_20260801) Planner plugged into ExecutionLoop.

Runs deterministically offline with zero external API credentials required.
Live Anthropic API inference is explicitly labeled NOT_TESTED unless authorized
credentials are configured outside this offline fixture.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Sequence

from pulso_sdk import (
    ApprovalError,
    ExecutionLoop,
    GoalComplete,
    PlanAbort,
    PlanStep,
    RC28Guard,
    SafeSession,
    Simulator,
    StepFeedback,
    TraceEvent,
    VerifyResult,
    WorldState,
)
from pulso_sdk.anthropic_computer_use import AnthropicGate, _decode, _parse

MODEL = "claude-opus-5-6"
FRAME_SIZE = (640, 480)
LIVE_INFERENCE_STATUS = "NOT_TESTED"


class SyntheticClaudeApp(Simulator):
    """In-memory synthetic desktop hosting a two-step checkbox + confirm workflow."""

    def __init__(self, *, inject_focus_drift: bool = True) -> None:
        super().__init__()
        self.desktop = [0, 0, *FRAME_SIZE]
        self.windows[0]["rect"] = self.desktop.copy()
        self.windows[1]["rect"] = [0, 0, 320, 240]
        self.checked = False
        self.confirmed = False
        self.inject_focus_drift = inject_focus_drift
        self.drift_triggered = False
        self.unauthorized_effects = 0

    def read_context(self) -> bytes:
        fg = next((w["hwnd"] for w in self.windows if w["foreground"]), 0)
        return f"checked={int(self.checked)}|confirmed={int(self.confirmed)}|fg={fg}".encode("ascii")

    def state_hash(self) -> str:
        return hashlib.sha256(self.read_context()).hexdigest()[:12]

    def call(self, payload: dict, timeout: float | None = None) -> dict:
        if payload.get("cmd") == "act":
            target = payload.get("target") or {}
            if target.get("hwnd") != 101:
                self.unauthorized_effects += 1
        result = super().call(payload, timeout)
        if payload.get("cmd") == "act" and result.get("ok") and payload["action"]["op"] == "click":
            x, y = self.points[-1]
            if 300 <= x < 340 and 220 <= y < 260:
                self.checked = True
            elif self.checked and 460 <= x < 520 and 340 <= y < 380:
                self.confirmed = True
        return result


def make_toolset_response(
    *,
    turn_idx: int,
    name: str,
    coordinate: list[int],
    model: str = MODEL,
    extra_blocks: list[dict] | None = None,
) -> tuple[str, bytes]:
    """Serialize a strict computer_toolset_20260801 Messages response."""
    blocks = [
        {
            "type": "tool_use",
            "toolset_name": "computer",
            "id": f"toolu_offline_{turn_idx}",
            "name": name,
            "input": {"coordinate": coordinate},
        }
    ]
    if extra_blocks:
        blocks.extend(extra_blocks)
    payload = {
        "id": f"msg_offline_{turn_idx}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "content": blocks,
        "usage": {"input_tokens": 120, "output_tokens": 24},
    }
    return f"req_offline_{turn_idx}", json.dumps(payload).encode("utf-8")


class OfflineClaudeComputerUsePlanner:
    """Adapter turning untrusted computer_toolset_20260801 tool calls into PlanSteps.

    Untrusted provider payloads are strictly parsed through the RC28 Anthropic
    schema validator (`_decode` + `_parse`). Unsupported members, batches, or
    unsafe responses fail closed and never reach the executor.
    """

    def __init__(self, app: SyntheticClaudeApp, *, model: str = MODEL) -> None:
        self._app = app
        self._model = model
        self._turn_counter = 0
        self._seen_ids: set[tuple[str, str]] = set()
        self.tool_results: list[dict[str, object]] = []

    def _next_raw_response(self, state: WorldState) -> tuple[str, bytes, bytes]:
        self._turn_counter += 1
        if not state.metadata.get("checked"):
            req_id, raw = make_toolset_response(
                turn_idx=self._turn_counter,
                name="left_click",
                coordinate=[320, 240],
                model=self._model,
            )
            return req_id, raw, b"checked=1|confirmed=0|fg=101"
        req_id, raw = make_toolset_response(
            turn_idx=self._turn_counter,
            name="left_click",
            coordinate=[490, 360],
            model=self._model,
        )
        return req_id, raw, b"checked=1|confirmed=1|fg=101"

    def plan(
        self,
        goal: str,
        state: WorldState,
        history: Sequence[TraceEvent],
        last_feedback: StepFeedback | None,
    ) -> PlanStep | GoalComplete | PlanAbort:
        if last_feedback is not None:
            self.tool_results.append(
                {
                    "type": "tool_result",
                    "toolset_name": "computer",
                    "is_error": True,
                    "content": f"{last_feedback.kind}: {last_feedback.reason}",
                }
            )
        if state.metadata.get("checked") and state.metadata.get("confirmed"):
            return GoalComplete("Claude Computer Use workflow verified offline (live_inference=NOT_TESTED)")

        if self._app.inject_focus_drift and state.metadata.get("checked") and not self._app.drift_triggered:
            # Simulate an unexpected popup stealing focus right before the confirm step.
            self._app.drift_triggered = True
            self._app.foreground(202)

        request_id, raw, expected_ctx = self._next_raw_response(state)
        try:
            data = _decode(raw)
            msg_id = str(data.get("id", ""))
            tool_id, action = _parse(data, self._model, *FRAME_SIZE)
        except ApprovalError as exc:
            return PlanAbort(f"provider response rejected fail-closed: {exc}")

        keys = {("request", request_id), ("message", msg_id), ("tool", tool_id)}
        if keys & self._seen_ids:
            return PlanAbort("replayed provider response identifier rejected")
        self._seen_ids.update(keys)

        return PlanStep(
            action=action,
            expected_postcondition=expected_ctx,
            rationale=f"computer_toolset_20260801:{tool_id}",
        )


def run_offline_claude_loop(*, inject_focus_drift: bool = True) -> dict[str, object]:
    """Run the full offline Claude Computer Use + ExecutionLoop demonstration."""
    app = SyntheticClaudeApp(inject_focus_drift=inject_focus_drift)
    with SafeSession(app, context_reader=app.read_context) as session:
        # Also exercise AnthropicGate fail-closed checks (batch + replay + safety_clear=False).
        gate = AnthropicGate(session, session.discover()[0], allowed={"click", "move_mouse"}, model=MODEL)
        turn = gate.begin(frame_size=FRAME_SIZE)
        req_batch, raw_batch = make_toolset_response(
            turn_idx=900,
            name="left_click",
            coordinate=[320, 240],
            extra_blocks=[
                {
                    "type": "tool_use",
                    "toolset_name": "computer",
                    "id": "toolu_offline_900b",
                    "name": "mouse_move",
                    "input": {"coordinate": [100, 100]},
                }
            ],
        )
        try:
            gate.stage(turn, raw_batch, request_id=req_batch, safety_clear=True)
        except ApprovalError:
            batch_rejected = True
        else:
            batch_rejected = False

        turn_unsafe = gate.begin(frame_size=FRAME_SIZE)
        req_unsafe, raw_unsafe = make_toolset_response(turn_idx=901, name="left_click", coordinate=[320, 240])
        try:
            gate.stage(turn_unsafe, raw_unsafe, request_id=req_unsafe, safety_clear=False)
        except ApprovalError:
            safety_flag_rejected = True
        else:
            safety_flag_rejected = False

        class _Observer:
            def observe(self) -> WorldState:
                fg = next((w["hwnd"] for w in app.windows if w["foreground"]), 0)
                return WorldState(
                    state_hash=app.state_hash(),
                    active_window=fg,
                    timestamp_ns=time.perf_counter_ns(),
                    metadata={"checked": app.checked, "confirmed": app.confirmed},
                )

        class _Verifier:
            def verify(self, before: WorldState, after: WorldState, expected: object) -> VerifyResult:
                if app.read_context() == expected:
                    return VerifyResult(True, f"context matched {expected!r}", after.state_hash)
                return VerifyResult(False, f"expected {expected!r}, got {app.read_context()!r}", after.state_hash)

        planner = OfflineClaudeComputerUsePlanner(app)
        guard = RC28Guard(
            session,
            target_hwnd=101,
            approver=lambda proposal: proposal.target_hwnd == 101,
            allowed_ops={"click", "move_mouse"},
        )

        def recover(feedback: StepFeedback, state: WorldState) -> bool:
            if feedback.kind == "GUARD_BLOCKED" and state.active_window != 101:
                app.foreground(101)
                return True
            return False

        loop = ExecutionLoop(
            observer=_Observer(),
            planner=planner,
            guard=guard,
            verifier=_Verifier(),
            recovery_hook=recover,
            max_steps=10,
            max_consecutive_failures=3,
        )
        result = loop.run("Check box and confirm submission via computer_toolset_20260801")

    return {
        "status": result.status,
        "live_inference": LIVE_INFERENCE_STATUS,
        "steps_executed": result.steps_executed,
        "checked": app.checked,
        "confirmed": app.confirmed,
        "unauthorized_effects": app.unauthorized_effects,
        "batch_rejected": batch_rejected,
        "safety_flag_rejected": safety_flag_rejected,
        "trace_summary": result.trace.summary(),
        "tool_results": planner.tool_results,
    }


def main() -> int:
    report = run_offline_claude_loop(inject_focus_drift=True)
    print(json.dumps(report, indent=2))
    ok = (
        report["status"] == "GOAL_COMPLETED"
        and report["checked"]
        and report["confirmed"]
        and report["unauthorized_effects"] == 0
        and report["batch_rejected"]
        and report["safety_flag_rejected"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
