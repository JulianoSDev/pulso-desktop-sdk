"""Official MCP v2 client and server with an offscreen Qt test target only."""
import asyncio
import json
import sys

from mcp import Client
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QPushButton

from pulso_sdk import ApprovalError, ProposalBroker, SafeSession, Simulator
from pulso_sdk.mcp import create_server


class ButtonFixture(Simulator):
    """Use the simulator's target checks, then drive our checkable test button."""

    def __init__(self):
        super().__init__()
        if QApplication.platformName() != "offscreen":
            raise RuntimeError("requires the offscreen plugin")
        self.desktop = [0, 0, 200, 100]
        self.windows = [dict(self.windows[0], rect=self.desktop.copy())]
        self.button = QPushButton("Test only")
        self.button.setCheckable(True)
        self.button.resize(200, 100)
        self.button.show()
        QApplication.processEvents()
        self.clicks = QSignalSpy(self.button.clicked)

    def call(self, payload, timeout=None):
        if payload.get("cmd") == "act" and payload["action"]["op"] != "click":
            raise ValueError("click fixture only")
        result = super().call(payload, timeout)
        if payload.get("cmd") == "act" and result["ok"]:
            # The host decides on the GUI thread. Never use global pointer input.
            QTest.mouseClick(self.button, Qt.MouseButton.LeftButton, pos=QPoint(*result["point"]))
        return result

    def readback(self):
        return self.button.isChecked(), self.clicks.count()

    def witness(self):
        return json.dumps([self.button.text(), *self.readback()]).encode()

    def close(self):
        self.button.close()
        super().close()


async def exercise():
    sim = ButtonFixture()
    with SafeSession(sim, ttl_s=30, context_reader=sim.witness) as session:
        host = ProposalBroker(session, session.discover()[0], allowed={"click"})
        async with Client(create_server(host), read_timeout_seconds=5) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools.tools} == {"pulso_observe", "pulso_propose"}
            assert (await client.call_tool("pulso_approve", {})).is_error
            print("MCP", client.protocol_version, "two tools, Qt offscreen")

            async def stage():
                observed = await client.call_tool("pulso_observe", {})
                geometry = json.loads(observed.content[0].text)
                assert set(geometry) == {"view", "desktop", "rect", "allowed"}
                args = {"view": geometry["view"], "action": {"op": "click", "x_norm": 500, "y_norm": 500}}
                assert (await client.call_tool("pulso_propose", dict(args, approved=True))).is_error
                result = await client.call_tool("pulso_propose", args)
                assert json.loads(result.content[0].text) == {"status": "pending", "point": [100, 50]}
                assert (await client.call_tool("pulso_propose", args)).is_error
                return host.pending

            stale = await stage()
            sim.button.setText("Other document")
            try:
                host.decide(stale, approved=True, expected_context=b'["Test only", true, 1]')
            except ApprovalError:
                assert sim.readback() == (False, 0)
                print("Changed control rejected before dispatch")
            else:
                raise AssertionError("stale target accepted")
            sim.button.setText("Test only")

            for case, expected in (("deny", (False, 0)), ("approve", (True, 1)),
                                   ("cancel", (True, 1)), ("recover", (False, 2))):
                before = sim.readback()
                proposal = await stage()
                assert sim.readback() == before and proposal.point == (100, 50)
                # Only the trusted harness decides. No real desktop can be selected.
                if case == "cancel":
                    host.cancel()
                else:
                    host.decide(proposal, approved=case != "deny",
                                expected_context=json.dumps(["Test only", *expected]).encode())
                try:
                    host.decide(proposal, approved=True)
                except ApprovalError:
                    pass
                else:
                    raise AssertionError("stale decision accepted")
                assert sim.readback() == expected
                print(case, "checked, click count", sim.readback())
            orphan = await stage()
        assert host.pending is None
        try:
            host.decide(orphan, approved=True)
        except ApprovalError:
            assert sim.readback() == (False, 2)
            print("Disconnect revoked the pending proposal")
        else:
            raise AssertionError("disconnected decision accepted")


if __name__ == "__main__":
    app = QApplication([sys.argv[0], "-platform", "offscreen"])
    asyncio.run(asyncio.wait_for(exercise(), timeout=30))
