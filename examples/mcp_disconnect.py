"""One isolated ASGI request per host. Run with assertions enabled, no sockets."""
import asyncio
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY

from pulso_sdk import ApprovalError, OutcomeUnknown, ProposalBroker, SafeSession, Simulator


class Editor(Simulator):
    """A synthetic click saves one document, possibly the wrong one."""

    def __init__(self, path, case):
        super().__init__()
        self.path, self.case = path, case
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE docs (name TEXT PRIMARY KEY, saved INTEGER)")
            db.executescript("INSERT INTO docs VALUES ('A', 0), ('B', 0);")

    def call(self, payload, timeout=None):
        reply = super().call(payload, timeout)
        if payload["cmd"] == "act" and reply["ok"]:
            assert self.points == [(400, 240)]
            document = "B" if self.case == "misdirected" else "A"
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE docs SET saved = saved + 1 WHERE name = ?", (document,))
            if self.case == "lost_ack":
                raise TimeoutError
        return reply


async def exchange(path, case):
    editor = Editor(path, case)

    def readback():
        # Open an independent read-only connection each time, outside the input path.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            return bytes(row[0] for row in db.execute("SELECT saved FROM docs ORDER BY name"))

    with SafeSession(editor, context_reader=readback, ttl_s=15) as session:
        host = ProposalBroker(session, session.discover()[0], allowed={"click"})
        ready, decision = asyncio.Event(), asyncio.Event()
        abandoned = case in {"default", "disconnect"}
        server = MCPServer("isolated-editor")
        review = []

        @server.tool()
        async def save() -> str:
            """Ask the host to review saving document A."""
            host.propose(view=host.describe()["view"],
                         action={"op": "click", "x_norm": 250, "y_norm": 400})
            proposal = host.pending
            review.append(proposal)
            ready.set()
            try:
                await decision.wait()
                host.decide(proposal, approved=not abandoned, expected_context=bytes([1, 0]))
                return "denied" if abandoned else "verified"
            except asyncio.CancelledError:
                host.cancel()
                raise
            except OutcomeUnknown:
                return "unknown"

        app = server.streamable_http_app(
            json_response=True, json_cancel_on_disconnect=case != "default"
        )
        incoming, replies = asyncio.Queue(), []
        version = "2026-07-28"
        meta = {PROTOCOL_VERSION_META_KEY: version, CLIENT_CAPABILITIES_META_KEY: {}}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "save", "arguments": {}, "_meta": meta}}
        headers = {"host": "127.0.0.1:8000", "content-type": "application/json",
                   "accept": "application/json, text/event-stream", "mcp-method": "tools/call",
                   "mcp-name": "save", "mcp-protocol-version": version}
        scope = {"type": "http", "method": "POST", "path": "/mcp", "scheme": "http",
                 "query_string": b"", "http_version": "1.1",
                 "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
        incoming.put_nowait({"type": "http.request", "body": json.dumps(body).encode()})

        async def send(message):
            replies.append(message)

        async with server.session_manager.run(), asyncio.TaskGroup() as tasks:
            request = tasks.create_task(app(scope, incoming.get, send))
            waiter = tasks.create_task(ready.wait())
            await asyncio.wait((request, waiter), return_when=asyncio.FIRST_COMPLETED)
            assert ready.is_set() and review[0].point == (400, 240), replies
            if abandoned:
                incoming.put_nowait({"type": "http.disconnect"})
            if case != "disconnect":
                # Scripted host choice, never a model-controlled tool argument.
                decision.set()

        if case == "disconnect":
            assert editor.epoch > 1 and host.pending is None
            outcome = "revoked"
        else:
            raw = b"".join(m.get("body", b"") for m in replies)
            outcome = json.loads(raw)["result"]["content"][0]["text"]
        try:
            host.decide(review[0], approved=True)
        except ApprovalError:
            pass
        else:
            raise AssertionError("replayed proposal")
        return outcome, list(readback()), len(editor.actions)


async def main():
    for case, expected in {
        "default": ("denied", [0, 0], 0),
        "disconnect": ("revoked", [0, 0], 0),
        "normal": ("verified", [1, 0], 1),
        "misdirected": ("unknown", [0, 1], 1),
        "lost_ack": ("unknown", [1, 0], 1),
    }.items():
        with tempfile.TemporaryDirectory() as folder:
            actual = await asyncio.wait_for(exchange(Path(folder) / "docs.db", case), 10)
            assert actual == expected, (case, actual)
            print(case, actual, "replay rejected")


if __name__ == "__main__":
    asyncio.run(main())
