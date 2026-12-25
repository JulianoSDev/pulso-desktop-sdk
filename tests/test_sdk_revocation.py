"""Regression tests at the host's authority and native stop boundaries."""
import sys
import unittest
from unittest.mock import patch

from pulso_core import RustCore
from pulso_sdk import ApprovalError, CoreError, SafeSession, Simulator

CLICK = {"op": "click", "x_norm": 200, "y_norm": 300}


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.peer = Simulator()
        self.session = SafeSession(self.peer)
        self.addCleanup(self.session.close)

    def staged(self):
        view = self.session.observe(101)
        proposal = self.session.prepare(101, CLICK)
        grant = self.session.approve(self.session.prepare(101, CLICK))
        return view, proposal, grant

    def assert_revoked(self, view, proposal, grant):
        with self.assertRaises(ApprovalError):
            self.session.execute(grant)
        with self.assertRaises(ApprovalError):
            self.session.approve(proposal)
        with self.assertRaises(ApprovalError):
            self.session.propose(view, CLICK)
        self.assertEqual(self.peer.actions, [])

    def test_observed_focus_round_trip(self):
        staged = self.staged()
        # External focus change without keyboard/mouse takeover or epoch bump.
        a, b = self.peer.windows
        with patch.dict(a, foreground=False), patch.dict(b, foreground=True):
            self.assertEqual([w.hwnd for w in self.session.discover() if w.foreground], [202])
        self.assert_revoked(*staged)
        self.session.execute(self.session.approve(self.session.prepare(101, CLICK)))
        self.assertEqual(self.peer.points, [(320, 180)])

    def test_rejected_sibling_invalidates_prior_grants_after_geometry_returns(self):
        staged = self.staged()
        other = self.session.approve(self.session.prepare(101, CLICK))
        with patch.dict(self.peer.windows[0], rect=[20, 0, 800, 600]), self.assertRaises(ApprovalError):
            self.session.execute(other)
        self.assert_revoked(*staged)

    def test_inventory_failure_revokes_outstanding_handles(self):
        staged = self.staged()
        with patch.object(self.peer, "call", side_effect=EOFError), self.assertRaises(CoreError):
            self.session.discover()
        self.assert_revoked(*staged)

    def test_native_clock_cannot_run_backwards(self):
        self.peer.tick_ms = 5000
        grant = self.session.approve(self.session.prepare(101, CLICK))
        self.peer.tick_ms -= 1
        with self.assertRaises(ApprovalError):
            self.session.execute(grant)
        self.assertFalse(self.peer.actions)


class StopDeliveryTests(unittest.TestCase):
    def setUp(self):
        # A disposable, silent peer. No capture, hooks, or desktop actions.
        self.core = RustCore(argv=[sys._base_executable, "-I", "-c", "import time; time.sleep(8)"],
                             protocol="pulso-sdk-v2")
        self.addCleanup(self.core.close)
        self.peer, _ = self.core._ensure_proc()

    def test_contended_pipe_cannot_silently_drop_stop(self):
        with self.core._write, self.assertRaises(CoreError):
            SafeSession(self.core).cancel()
        self.assertIsNotNone(self.peer.poll())

    def test_write_error_is_reported_and_peer_discarded(self):
        with patch.object(self.core, "_write_all", side_effect=BrokenPipeError), self.assertRaises(CoreError):
            SafeSession(self.core).cancel()
        self.assertIsNotNone(self.peer.poll())
