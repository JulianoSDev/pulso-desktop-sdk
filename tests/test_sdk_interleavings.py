"""Deterministic barriers around cancellation, readback and recovery."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from pulso_sdk import ApprovalError, CoreError, OutcomeUnknown, SafeSession, Simulator


class Interleavings(TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.session = SafeSession(self.sim)
        self.addCleanup(self.session.close)

    def grant(self):
        return self.session.approve(self.session.prepare(101, {"op": "tap_key", "key": "tab"}))

    def dispatch(self):
        self.session.execute(self.grant())

    def test_no_new_authority_until_last_stop_returns(self):
        entered, resume = Event(), Event()
        stop = self.sim.cancel

        def delayed():
            entered.set()
            if not resume.wait(5):
                raise TimeoutError
            stop()

        original = self.grant()
        with ThreadPoolExecutor(1) as pool:
            with patch.object(self.sim, "cancel", delayed):
                future = pool.submit(self.session.cancel)
                self.assertTrue(entered.wait(5))
            try:
                self.session.cancel()  # A later request completes before the first.
                with self.assertRaises(ApprovalError):
                    self.session.execute(original)
                with self.assertRaises(ApprovalError):
                    self.dispatch()
            finally:
                resume.set()
                future.result(timeout=5)
        self.assertEqual(self.sim.actions, [])
        self.dispatch()
        self.assertEqual(self.sim.points, [None])

    def test_failed_stop_requires_new_session_even_after_second_stop(self):
        with patch.object(self.sim, "cancel", side_effect=BrokenPipeError), self.assertRaises(CoreError):
            self.session.cancel()
        self.session.cancel()
        with self.assertRaises(ApprovalError):
            self.dispatch()
        self.assertEqual(self.sim.actions, [])
        self.session.close()
        peer = Simulator()
        with SafeSession(peer) as replacement:
            replacement.execute(replacement.approve(replacement.prepare(101, {"op": "tap_key", "key": "tab"})))
        self.assertEqual(peer.points, [None])

    def test_cancel_before_effect_and_after_effect(self):
        for after_effect in (False, True):
            with self.subTest(after_effect=after_effect):
                self.check_interruption(after_effect)

    def check_interruption(self, after_effect):
        entered, resume = Event(), Event()
        call = self.sim.call
        original, sibling = self.grant(), self.grant()
        count = len(self.sim.points)

        def paused(payload, timeout=None):
            if payload["cmd"] != "act":
                return call(payload, timeout)
            if after_effect:
                result = call(payload, timeout)
            entered.set()
            if not resume.wait(5):
                raise TimeoutError
            return result if after_effect else call(payload, timeout)

        with patch.object(self.sim, "call", paused), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.session.execute, original)
            try:
                self.assertTrue(entered.wait(5))
                self.session.cancel()
            finally:
                resume.set()
            with self.assertRaises(OutcomeUnknown):
                future.result(timeout=5)
        for old in (original, sibling):
            with self.assertRaises(ApprovalError):
                self.session.execute(old)
        self.assertEqual(len(self.sim.actions), count + int(after_effect))
        self.dispatch()
        self.assertEqual(self.sim.points, [None] * (count + int(after_effect) + 1))
