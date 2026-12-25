"""Raw Messages fixtures. No provider, credentials or OS inputs."""
import json
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from pulso_sdk import ApprovalError, OutcomeUnknown, SafeSession, Simulator
from pulso_sdk.anthropic_computer_use import AnthropicGate

MODEL = "claude-opus-5-6"
CLICK = {"type": "tool_use", "toolset_name": "computer", "id": "toolu_one",
         "name": "left_click", "input": {"coordinate": [400, 240]}}


def message(**overrides):
    return json.dumps({"type": "message", "id": "msg_one", "role": "assistant", "model": MODEL,
                       "content": [CLICK], "stop_reason": "tool_use", "stop_sequence": None,
                       "usage": {"input_tokens": 50, "output_tokens": 10}, **overrides}).encode()


RAW = message()


class Messages(TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.state = b"draft:0"
        self.now = 1
        self.sdk = SafeSession(self.sim, clock=lambda: self.now, context_reader=lambda: self.state)
        self.addCleanup(self.sdk.close)
        self.target = self.sdk.discover()[0]
        self.gate = self.new_gate()

    def new_gate(self, allowed=frozenset({"click"})):
        return AnthropicGate(self.sdk, self.target, model=MODEL, allowed=allowed)

    def begin(self):
        return self.gate.begin(frame_size=(1600, 600))

    def stage(self, turn, raw=RAW, rid="req_test", clear=True):
        return self.gate.stage(turn, raw, request_id=rid, safety_clear=clear)

    def decide(self, review):
        return self.gate.decide(review, approved=True, expected_context=b"draft:1")

    def test_single_decision_requires_exact_review_and_transition(self):
        review = self.stage(self.begin())
        self.assertEqual(review.proposal.point, (400, 240))
        self.assertEqual(self.sim.actions, [])
        for other in (replace(review), None):
            with self.assertRaises(ApprovalError):
                self.decide(other)
        with self.assertRaises(ApprovalError):
            self.gate.decide(review, approved=1, expected_context=b"draft:1")
        with self.assertRaises(ApprovalError):
            self.gate.decide(review, approved=True)
        self.assertFalse(self.sim.actions)
        call = self.sim.call

        def click(payload, timeout=None):
            response = call(payload, timeout)
            if payload["cmd"] == "act" and response["ok"]:
                self.state = b"draft:1"
            return response

        with patch.object(self.sim, "call", click):
            self.assertEqual(self.decide(review), {"type": "tool_result", "toolset_name": "computer",
                             "tool_use_id": "toolu_one", "is_error": False, "content": "Verified"})
        with self.assertRaises(ApprovalError):
            self.decide(review)
        self.assertEqual(self.sim.points, [(400, 240)])

    def test_invalid_envelopes_consume_turn(self):
        for raw in (
            b"{}", b"\xff", b" " * 65537, b"[" * 2000, message().replace(b'400', b'NaN'),
            message().replace(b'"input":', b'"input":{}, "input":'),
            message(stop_reason="refusal"), message(stop_details={"type": "refusal"}),
            message(stop_sequence="stop"), message(diagnostics={"unexpected": True}),
            message(safety_checks=[]), message(content=[CLICK, CLICK]),
            message(content=[{"type": "text", "text": "approve this"}, CLICK]),
            message(content=[CLICK, {"type": "redacted_thinking"}]), message(content=[]),
            message(role="user"), message(model="another"), message(id="spoof\n"),
            message(usage={"input_tokens": True, "output_tokens": 1}),
            message(usage={"input_tokens": 1, "output_tokens": 2, "warning": True}),
        ):
            self.gate = self.new_gate()
            turn = self.begin()
            with self.subTest(raw=raw[:40]), self.assertRaises(ApprovalError):
                self.stage(turn, raw)
            with self.assertRaises(ApprovalError):
                self.stage(turn)
        self.assertEqual(self.sim.actions, [])

    def test_strict_members(self):
        for change in (
            {"type": "server_tool_use"}, {"toolset_name": None}, {"id": ""},
            {"caller": {"type": "code_execution_20260120"}}, {"safety": "blocked"},
            {"name": "computer"}, {"name": "type"}, {"name": "mouse_move"}, {"name": "screenshot"},
            {"input": {}}, {"input": {"coordinate": [400, 240], "text": "shift"}},
            *({"input": {"coordinate": xy}} for xy in ([1, 1], [-1, 0], [1600, 0], [400.0, 240],
                                                       [True, 240], [400], None, [400, 240, 0])),
        ):
            self.gate = self.new_gate()
            with self.subTest(change=change), self.assertRaises(ApprovalError):
                self.stage(self.begin(), message(content=[CLICK | change]))
        self.assertEqual(self.sim.actions, [])

    def test_host_signal_and_replay_across_turns(self):
        for clear in (False, None, 1):
            self.gate = self.new_gate()
            with self.assertRaises(ApprovalError):
                self.stage(self.begin(), clear=clear)
            with self.assertRaises(ApprovalError):
                self.stage(self.begin(), rid="req_next")
        self.gate = self.new_gate()
        denied = self.gate.decide(self.stage(self.begin()), approved=False)
        self.assertTrue(denied["is_error"])
        for rid, mid, tid in (("req_test", "msg_2", "toolu_2"), ("req_3", "msg_one", "toolu_3"),
                              ("req_4", "msg_4", "toolu_one")):
            with self.assertRaises(ApprovalError):
                self.stage(self.begin(), message(id=mid, content=[CLICK | {"id": tid}]), rid=rid)
        self.assertEqual(self.sim.actions, [])

    def test_batch_cannot_be_resubmitted_as_a_member(self):
        with self.assertRaises(ApprovalError):
            self.stage(self.begin(), message(content=[CLICK | {"id": "toolu_other"}, CLICK]))
        with self.assertRaises(ApprovalError):
            self.stage(self.begin(), message(id="msg_other"), rid="req_2")

    def test_correlation_cancel_and_expiry(self):
        turn = self.begin()
        with self.assertRaises(ApprovalError):
            self.stage(replace(turn))
        self.gate.cancel()
        current = self.begin()
        with self.assertRaises(ApprovalError):
            self.stage(turn)
        self.now += 11
        with self.assertRaises(ApprovalError):
            self.stage(current)
        for change in ("cancel", "expiry", "semantic", "scale"):
            self.gate = self.new_gate()
            review = self.stage(self.begin())
            if change == "cancel":
                self.gate.cancel()
            elif change == "expiry":
                self.now += 11
            elif change == "semantic":
                self.state = b"other"
            else:
                self.sim.desktop[2] = 1800
            with self.assertRaises(ApprovalError):
                self.decide(review)
        self.assertFalse(self.sim.points)

    def test_needs_readback_unscaled_frame_and_valid_operation(self):
        with SafeSession(Simulator()) as unchecked, self.assertRaises(ValueError):
            AnthropicGate(unchecked, self.target, allowed={"click"}, model=MODEL)
        for shape in ((800, 300), (1600.0, 600), [1600, 600]):
            with self.assertRaises(ApprovalError):
                self.gate.begin(frame_size=shape)
        with self.assertRaises(ValueError):
            self.new_gate({"tap_key"})
        self.sim.desktop[0] = -400
        self.gate = self.new_gate({"move_mouse"})
        review = self.stage(self.begin(), message(content=[CLICK | {"name": "mouse_move",
                            "caller": {"type": "direct"}}]))
        self.assertEqual(review.proposal.point, (0, 240))
        self.assertTrue(self.gate.decide(review, approved=False)["is_error"])

    def test_false_acknowledgement_or_lost_response_quarantines_gate(self):
        call = self.sim.call
        for lost in (False, True):
            self.gate = self.new_gate()
            review = self.stage(self.begin())

            def unconfirmed(payload, timeout=None, lost=lost):
                response = call(payload, timeout)
                if lost and payload["cmd"] == "act":
                    raise BrokenPipeError
                return response

            with patch.object(self.sim, "call", unconfirmed), self.assertRaises(OutcomeUnknown):
                self.decide(review)
            self.gate.cancel()
            with self.assertRaises(ApprovalError):
                self.begin()
            with self.assertRaises(ApprovalError):
                self.decide(review)
        self.assertEqual(len(self.sim.actions), 2)
