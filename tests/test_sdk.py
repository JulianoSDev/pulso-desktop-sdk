"""Cross-platform SDK trust-boundary regression tests; no real desktop input."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from pulso_core import RustCore
from pulso_sdk import (
    Action,
    ApprovalError,
    CoreError,
    OutcomeUnknown,
    SafeSession,
    Simulator,
)
from pulso_sdk.benchmark import benchmark

CLICK = {"op": "click", "x_norm": 250, "y_norm": 400}


class SDKPolicyTests(unittest.TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.now = [0.0]
        self.sdk = SafeSession(self.sim, ttl_s=5, clock=lambda: self.now[0])
        self.addCleanup(self.sdk.close)

    def grant(self):
        return self.sdk.approve(self.sdk.prepare(101, CLICK))

    def test_no_mutation_without_approval(self):
        self.sdk.prepare(101, CLICK)
        self.assertEqual(self.sim.actions, [])
        self.assertEqual(len(self.sdk.discover()), 2)

    def test_approved_exactly_once(self):
        grant = self.grant()
        self.sdk.execute(grant)
        self.assertEqual(
            self.sim.actions,
            [
                {
                    "cmd": "click",
                    "window": 101,
                    "window_pid": 11,
                    "epoch": 1,
                    "budget_ms": 1500,
                    "x_norm": 250,
                    "y_norm": 400,
                }
            ],
        )
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertEqual(len(self.sim.actions), 1)

    def test_changed_proposal_rejected(self):
        p = self.sdk.prepare(101, CLICK)
        changed = replace(p, action=Action.parse({"op": "tap_key", "key": "tab"}))
        with self.assertRaises(ApprovalError):
            self.sdk.approve(changed)
        with self.assertRaises(ApprovalError):
            self.sdk.approve(p)
        self.assertFalse(self.sim.actions)

    def test_approval_cannot_transfer_between_sessions(self):
        grant = self.grant()
        with SafeSession(Simulator()) as other, self.assertRaises(ApprovalError):
            other.execute(grant)

    def test_wrong_foreground(self):
        with self.assertRaises(ApprovalError):
            self.sdk.prepare(202, CLICK)
        grant = self.grant()
        self.sim.foreground(202)
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertFalse(self.sim.actions)

    def test_pid_reuse_geometry_and_epoch_fail_closed(self):
        for field, value in (("pid", 99), ("rect", [1, 0, 800, 600]), ("exe", "changed.exe")):
            with self.subTest(field=field):
                grant = self.grant()
                original = self.sim.windows[0][field]
                self.sim.windows[0][field] = value
                with self.assertRaises(ApprovalError):
                    self.sdk.execute(grant)
                self.sim.windows[0][field] = original
        grant = self.grant()
        self.sim.takeover()
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertFalse(self.sim.actions)

    def test_rect_format_is_xy_width_height(self):
        self.sim.foreground(202)
        grant = self.sdk.approve(self.sdk.prepare(202, {**CLICK, "x_norm": 750}))
        self.sdk.execute(grant)
        self.assertEqual(self.sim.actions[0]["window"], 202)

    def test_expiration_and_cancellation(self):
        grant = self.grant()
        self.now[0] += 5
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        grant = self.grant()
        self.sdk.cancel()
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertFalse(self.sim.actions)

    def test_bounded_pending_approvals(self):
        for _ in range(16):
            self.sdk.prepare(101, CLICK)
        with self.assertRaises(ApprovalError):
            self.sdk.prepare(101, CLICK)
        self.now[0] += 5
        self.sdk.prepare(101, CLICK)

    def test_closed_operation_and_fields(self):
        for raw in (
            {"op": "type", "text": "synthetic"},
            {"op": "shell"},
            {**CLICK, "window": 202},
            {**CLICK, "x_norm": True},
            {**CLICK, "y_norm": float("nan")},
            {**CLICK, "x_norm": -1},
            {"op": "tap_key", "key": "alt+f4"},
            {"op": "scroll", "x_norm": 500, "y_norm": 500, "delta": 1000},
        ):
            with self.subTest(op=raw.get("op")), self.assertRaises(ApprovalError):
                self.sdk.prepare(101, raw)
        self.assertFalse(self.sim.actions)

    def test_malformed_core_read_fails_closed(self):
        with patch.object(self.sim, "call", return_value={"ok": 1, "epoch": 1, "windows": []}), self.assertRaises(CoreError):
            self.sdk.prepare(101, CLICK)
        self.assertFalse(self.sim.actions)

    def test_existing_core_without_pid_cannot_use_sdk(self):
        self.sim.windows[0].pop("pid")
        with self.assertRaises(CoreError):
            self.sdk.prepare(101, CLICK)

    def test_native_failure_is_not_retried(self):
        grant = self.grant()
        original = self.sim.call
        calls = []

        def uncertain(payload, timeout=None):
            if payload["cmd"] == "act":
                calls.append(payload)
                raise TimeoutError("synthetic transport interruption")
            return original(payload, timeout)

        with patch.object(self.sim, "call", side_effect=uncertain):
            with self.assertRaises(OutcomeUnknown):
                self.sdk.execute(grant)
            with self.assertRaises(ApprovalError):
                self.sdk.execute(grant)
        self.assertEqual(len(calls), 1)

    def test_native_rejection_marks_outcome_uncertain(self):
        grant = self.grant()
        original = self.sim.call

        def rejected(payload, timeout=None):
            if payload["cmd"] == "act":
                return {"ok": False, "epoch": 1, "error": "cancelled"}
            return original(payload, timeout)

        with patch.object(self.sim, "call", side_effect=rejected), self.assertRaises(OutcomeUnknown):
            self.sdk.execute(grant)

    def test_raw_transport_outbound_bound_before_spawn(self):
        with RustCore(argv=["never-run"]) as core, patch.object(core, "_ensure_proc") as spawn:
            with self.assertRaises(ValueError):
                core.call({"cmd": "type", "text": "x" * (1024 * 1024)})
            spawn.assert_not_called()

    def test_benchmark_correctness(self):
        result = benchmark(10)
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["passed"], result["trials"])
        self.assertEqual(result["trials"], 90)
        self.assertEqual(sum(row["simulated_dispatches"] for row in result["scenarios"]), 20)
