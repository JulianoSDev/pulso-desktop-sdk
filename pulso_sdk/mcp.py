"""Bounded single-client MCP stdio adapter. CLI uses simulated previews only."""
from __future__ import annotations

import json
import sys
from typing import BinaryIO

from pulso_core import strict_json

from . import (
    ApprovalError,
    CoreError,
    ProposalBroker,
    SafeSession,
    Simulator,
    __version__,
)
from .broker import OPERATIONS
from .session import _NAV_KEYS

_VERSION = "2025-11-25"
_LIMIT = 65536


def _schema(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


_COORD = {"type": "integer", "minimum": 0, "maximum": 1000}
_XY = {"x_norm": _COORD, "y_norm": _COORD}
_TOOLS = [
    {"name": "pulso_observe", "description": "Get a new one-use geometry view, replacing any older view.",
     "inputSchema": _schema()},
    {"name": "pulso_propose", "description": (
        "Propose one operation for review. Never executes input. Use only allowed operations. "
        "Coordinates are on the virtual desktop grid 0..1000, not window-relative."
    ), "inputSchema": _schema(
        view={"type": "string", "maxLength": 64},
        action={"oneOf": [
            _schema(op={"enum": ["click", "move_mouse"]}, **_XY),
            _schema(op={"const": "scroll"}, **_XY, delta={"enum": [-480, -360, -240, -120, 120, 240, 360, 480]}),
            _schema(op={"const": "tap_key"}, key={"enum": sorted(_NAV_KEYS)}),
        ]})},
]


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _result(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _offer(broker, name, args):
    if name == "pulso_observe" and not args:
        return broker.describe()
    if name == "pulso_propose" and set(args) == {"view", "action"}:
        return broker.propose(**args)
    return None


def create_server(broker: ProposalBroker):
    """Return an optional official MCP Python v2 Server for one trusted host.

    Dedicate one broker and one server lifetime to one client. Use an
    in-process transport with a trusted harness. Never share across tenants.
    """
    from contextlib import asynccontextmanager

    import anyio
    from mcp import types
    from mcp.server import Server

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield None
        finally:
            # A cancelled client scope must still revoke outstanding decisions.
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(broker.cancel)

    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=[types.Tool(**tool) for tool in _TOOLS])

    async def call_tool(ctx, params):
        try:
            data = await anyio.to_thread.run_sync(_offer, broker, params.name, params.arguments or {})
        except (ApprovalError, CoreError):
            data = None
        text = "Request rejected" if data is None else json.dumps(data, allow_nan=False)
        return types.CallToolResult(isError=data is None, content=[types.TextContent(text=text)])

    return Server("pulso-proposals", version=__version__, lifespan=lifespan,
                  on_list_tools=list_tools, on_call_tool=call_tool)


class ToolServer:
    """Embedded server for a dedicated broker. Only the trusted host can decide."""

    def __init__(self, broker: ProposalBroker, *, preview: bool = False):
        self.broker = broker
        self.preview = preview
        self._state = "new"

    def handle(self, msg: object) -> dict | None:
        """Handle a decoded request. External streams should use serve for framing limits."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or type(msg.get("method")) is not str:
            return _error(None, -32600, "Invalid request")
        method = msg["method"]
        params = msg.get("params", {})
        if "id" not in msg:
            if method == "notifications/initialized" and self._state == "initializing" and isinstance(params, dict):
                self._state = "ready"
            return None
        rid = msg["id"]
        if (type(rid) not in (int, str) or (type(rid) is str and len(rid) > 128)
                or (type(rid) is int and abs(rid) >= 2**53)):
            return _error(None, -32600, "Invalid request")
        if not isinstance(params, dict):
            return _error(rid, -32602, "Invalid params")
        if method == "initialize" and self._state == "new":
            if not isinstance(params.get("protocolVersion"), str):
                return _error(rid, -32602, "Invalid protocol version")
            self._state = "initializing"
            return _result(rid, {
                "protocolVersion": _VERSION, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "pulso-preview" if self.preview else "pulso-proposals", "version": __version__},
            })
        if method == "ping":
            return _result(rid, {})
        if method not in ("tools/list", "tools/call"):
            return _error(rid, -32601, "Method not found")
        if self._state != "ready":
            return _error(rid, -32600, "Initialize first")
        if method == "tools/list":
            return _result(rid, {"tools": _TOOLS})
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(args, dict) or set(params) - {"name", "arguments", "_meta"}:
            return _error(rid, -32602, "Invalid tool request")
        try:
            data = _offer(self.broker, name, args)
            if data is None:
                return _error(rid, -32602, "Invalid tool or arguments")
            if self.preview and name == "pulso_propose":
                self.broker.decide(self.broker.pending, approved=False)
                data["status"] = "preview_only"
        except (ApprovalError, CoreError):
            return _result(rid, {"isError": True, "content": [{"type": "text", "text": "Request rejected"}]})
        return _result(rid, {"isError": False, "content": [{"type": "text", "text": json.dumps(data)}]})

    def serve(self, source: BinaryIO, sink: BinaryIO) -> None:
        """Own one connection. Revoke on EOF, invalid framing or broken pipe."""
        try:
            while line := source.readline(_LIMIT + 1):
                if len(line) > _LIMIT or not line.endswith(b"\n"):
                    return
                try:
                    message = strict_json(line)
                except (ValueError, RecursionError):
                    result = _error(None, -32700, "Parse error")
                else:
                    result = self.handle(message)
                if result is not None:
                    data = json.dumps(result, ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"
                    if len(data) > _LIMIT:
                        return
                    sink.write(data)
                    sink.flush()
        finally:
            self.broker.cancel()
            self._state = "closed"


def main() -> int:
    with SafeSession(Simulator()) as sdk:
        broker = ProposalBroker(sdk, sdk.discover()[0], allowed=OPERATIONS)
        try:
            ToolServer(broker, preview=True).serve(sys.stdin.buffer, sys.stdout.buffer)
        except BrokenPipeError:
            return 1
    return 0
