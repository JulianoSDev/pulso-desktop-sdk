import json
from unittest import TestCase

from pulso_sdk import ApprovalError, ProposalBroker, SafeSession, Simulator
from pulso_sdk.computer_use import ComputerTurn

CLICK = {"type": "click", "x": 400, "y": 240, "button": "left"}


def item(**updates):
    call = {"type": "computer_call", "id": "item", "call_id": "turn",
            "status": "completed", "pending_safety_checks": [], "actions": [CLICK]}
    return json.dumps({**call, **updates}).encode()


class ComputerTests(TestCase):
    def setUp(self):
        self.sim = Simulator()
        self.session = SafeSession(self.sim)
        self.addCleanup(self.session.close)
        self.broker = ProposalBroker(self.session, self.session.discover()[0], allowed={"click", "tap_key"})

    def turn(self):
        return ComputerTurn(self.broker, frame_size=(1600, 600))

    def test_late_reply_and_replay(self):
        old, current = self.turn(), self.turn()
        with self.assertRaises(ApprovalError):
            old.stage(item())
        self.assertEqual(current.stage(item()), {"status": "pending", "point": (400, 240)})
        self.assertFalse(self.sim.actions)
        self.broker.decide(self.broker.pending, approved=True)
        with self.assertRaises(ApprovalError):
            current.stage(item())
        self.assertEqual(self.sim.points, [(400, 240)])

    def test_disallowed_lost_precision_and_ambiguous_items(self):
        with self.assertRaises(ApprovalError):
            ComputerTurn(self.broker, frame_size=(800, 600))
        rejected = [b"x" * 65537, b"\xff", item().replace(b'"x":', b'"x": 400, "x":'),
                    item(action=CLICK), item(actions=[]), item(status="incomplete"),
                    item(pending_safety_checks=[{"id": "requires-review"}]),
                    item(actions=[CLICK, CLICK]), item(actions=[{"type": "type", "text": "x"}]),
                    item(actions=[{"type": "keypress", "keys": ["ctrl", "a"]}]),
                    item(actions=[{"type": "keypress", "keys": ["ENTER"]}]),
                    item(actions=[{"type": "move", "x": 400, "y": 240}])]
        for change in ({"x": True}, {"x": 400.0}, {"x": 1}, {"x": 1599}, {"y": 600},
                       {"button": "right"}, {"keys": ["shift"]}, {"approved": True}):
            rejected.append(item(actions=[{**CLICK, **change}]))
        for data in rejected:
            with self.subTest(data=data[:120]):
                turn = self.turn()
                with self.assertRaises(ApprovalError):
                    turn.stage(data)
                with self.assertRaises(ApprovalError):
                    turn.stage(item())
                self.assertIsNone(self.broker.pending)
                self.assertFalse(self.sim.actions)

    def test_exact_negative_desktop_and_single_key(self):
        self.sim.desktop[0] = -800
        self.sim.windows[0]["rect"][0] = -800
        broker = ProposalBroker(self.session, self.session.discover()[0], allowed={"move_mouse"})
        turn = ComputerTurn(broker, frame_size=(1600, 600))
        turn.stage(item(actions=[{"type": "move", "x": 400, "y": 240}]))
        self.assertEqual(broker.pending.point, (-400, 240))
        broker.decide(broker.pending, approved=False)
        self.sim.desktop[0] = self.sim.windows[0]["rect"][0] = 0
        self.turn().stage(item(actions=[{"type": "keypress", "keys": ["TAB"]}]))
        self.broker.decide(self.broker.pending, approved=True)
        self.assertEqual([a["key"] for a in self.sim.actions], ["tab"])
