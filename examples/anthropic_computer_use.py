"""Official Python Messages client, in-memory HTTP peer, synthetic application only."""
from __future__ import annotations

import base64
import json
import struct
import zlib

import httpx2
from anthropic import Anthropic
from anthropic.tools.computer import BetaAbstractComputerToolset20260801
from anthropic.types import Message, ToolUseBlock
from anthropic.types.beta import BetaComputerLeftClickInput

from pulso_sdk import ApprovalError, SafeSession, Simulator
from pulso_sdk.anthropic_computer_use import AnthropicGate

MODEL = "claude-opus-5-6"
SIZE = (640, 480)


class Declaration(BetaAbstractComputerToolset20260801):
    """Use the official member configuration serializer. Never run a driver."""

    def left_click(self, context, input):
        raise AssertionError("no automatic dispatch")

    def mouse_move(self, context, input):
        raise AssertionError("no automatic dispatch")


class Checkbox(Simulator):
    checked = False

    def __init__(self):
        super().__init__()
        self.desktop = [0, 0, *SIZE]
        self.windows[0]["rect"] = self.desktop.copy()
        self.windows = self.windows[:1]

    def read(self):
        return b"draft/box/on" if self.checked else b"draft/box/off"

    def call(self, payload, timeout=None):
        result = super().call(payload, timeout)
        if payload["cmd"] == "act" and result["ok"] and payload["action"]["op"] == "click":
            x, y = self.points[-1]
            if 300 <= x < 340 and 220 <= y < 260:
                self.checked = not self.checked
        return result

    def frame(self):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        header = struct.pack(">IIBBBBB", *SIZE, 8, 0, 0, 0, 0)
        white = b"\0" + b"\xff" * 640
        box = b"\0" + b"\xff" * 300 + (b"\x20" if self.checked else b"\x80") * 40 + b"\xff" * 300
        pixels = white * 220 + box * 40 + white * 220
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
               + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
        return base64.b64encode(png).decode("ascii")


def peer(request):
    """Inspect the actual serialized request. This handler never opens a socket."""
    body = json.loads(request.content)
    tool, = body["tools"]
    if (request.headers["anthropic-version"] != "2026-10-21" or tool["type"] != "computer_toolset_20260801"
            or len(tool["configs"]) != 15 or any(v != {"enabled": False} for v in tool["configs"].values())
            or {"left_click", "mouse_move"}.intersection(tool["configs"])
            or not body["tool_choice"]["disable_parallel_tool_use"]):
        raise RuntimeError("unexpected toolset declaration")
    index = request.headers["x-fixture-turn"]
    action = BetaComputerLeftClickInput(coordinate=[320, 240])
    block = ToolUseBlock(type="tool_use", toolset_name="computer", id="toolu_" + index,
                         name="left_click", input=action.model_dump(exclude_none=True))
    return httpx2.Response(200, headers={"request-id": "req_" + index}, json={
        "id": "msg_" + index, "type": "message", "role": "assistant", "model": MODEL,
        "stop_reason": "tool_use", "stop_sequence": None, "content": [block.model_dump(exclude_none=True)],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    })


def main():
    app = Checkbox()
    declaration = Declaration(confirm=lambda context: False).to_dict()
    http = httpx2.Client(transport=httpx2.MockTransport(peer), trust_env=False)
    with Anthropic(http_client=http, api_key="offline", base_url="https://fixture.invalid", max_retries=0) as client, \
            SafeSession(app, context_reader=app.read) as session:
        gate = AnthropicGate(session, session.discover()[0], allowed={"click", "move_mouse"}, model=MODEL)
        for i, fixture_decision in enumerate((False, True)):
            turn = gate.begin(frame_size=SIZE)
            response = client.messages.with_raw_response.create(
                model=MODEL, max_tokens=256, tools=[declaration], extra_headers={"x-fixture-turn": str(i)},
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": "Select the square."},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": app.frame()}},
                ]}],
            )
            # The original bytes retain duplicate fields, warnings and other blocks.
            raw = response.http_response.content
            parsed = response.parse()
            if not isinstance(parsed, Message) or not isinstance(parsed.content[0], ToolUseBlock):
                raise TypeError("unexpected SDK types")
            review = gate.stage(turn, raw, request_id=parsed._request_id, safety_clear=True)
            if review.proposal.point != (320, 240) or app.checked:
                raise RuntimeError("unexpected proposal or early effect")
            # Scripted decisions solely for this synthetic checkbox.
            result = gate.decide(review, approved=fixture_decision, expected_context=b"draft/box/on")
            if (result["tool_use_id"] != parsed.content[0].id or result["is_error"] == fixture_decision
                    or app.checked != fixture_decision):
                raise RuntimeError("wrong correlation or independent application readback")
            print(review.request_id, result["content"], app.read().decode())
        try:
            gate.stage(gate.begin(frame_size=SIZE), raw, request_id=parsed._request_id, safety_clear=True)
        except ApprovalError:
            print("Replay rejected")
        else:
            raise RuntimeError("unexpected replay")


if __name__ == "__main__":
    main()
