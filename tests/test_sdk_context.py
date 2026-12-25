"""Application-level observations beyond the desktop's window metadata."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from pulso_sdk import ApprovalError, CoreError, OutcomeUnknown, SafeSession, Simulator

CLICK = {"op": "click", "x_norm": 250, "y_norm": 400}


class ContextTests(TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.value = b"document-A:0"
        self.sdk = SafeSession(self.sim, context_reader=lambda: self.value)
        self.addCleanup(self.sdk.close)

    def grant(self):
        return self.sdk.approve(self.sdk.prepare(101, CLICK))

    def test_reject_changed_document_same_window(self):
        grant = self.grant()
        self.value = b"document-B:0"
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertEqual(self.sim.actions, [])

    def test_read_fault_or_observed_change_then_restore_breaks_continuity(self):
        for value in (b"other", b"", None, b"x" * 4097, bytearray(b"mutable")):
            grant = self.grant()
            self.value = value
            if value == b"other":
                self.sdk.discover()
            else:
                with self.assertRaises(CoreError):
                    self.sdk.discover()
            self.value = b"document-A:0"
            with self.assertRaises(ApprovalError):
                self.sdk.execute(grant)
        self.assertEqual(self.sim.actions, [])

    def test_missing_transition_rejected_and_unchanged_readback_unknown(self):
        for bad in (b"document-A:0", True, b"", b"x" * 4097):
            grant = self.grant()
            with self.assertRaises(ApprovalError):
                self.sdk.execute(grant, expected_context=bad)
            with self.assertRaises(ApprovalError):
                self.sdk.execute(grant)
        grant = self.grant()
        with self.assertRaises(OutcomeUnknown):
            self.sdk.execute(grant, expected_context=b"document-A:1")
        with self.assertRaises(ApprovalError):
            self.sdk.execute(grant)
        self.assertEqual(len(self.sim.actions), 1)

    def test_cancel_during_readback_is_unknown(self):
        grant = self.grant()
        start, resume = Event(), Event()

        def read():
            if not self.sim.actions:
                return self.value
            start.set()
            if not resume.wait(5):
                raise TimeoutError
            return b"changed"

        with patch.object(self.sdk, "_context_reader", read), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.sdk.execute, grant, expected_context=b"changed")
            try:
                self.assertTrue(start.wait(5))
                self.sdk.cancel()
            finally:
                resume.set()
            with self.assertRaises(OutcomeUnknown):
                future.result(timeout=5)
        self.assertEqual(len(self.sim.actions), 1)
