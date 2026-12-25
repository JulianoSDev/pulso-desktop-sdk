"""State-based acceptance cases for the installed SDK. Only synthetic input.

Use --split development or validation during iteration. The reserved split
is public for reproduction and is not a blind assessment.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pulso_core import strict_json
from pulso_sdk import (
    ApprovalError,
    CoreError,
    OutcomeUnknown,
    ProposalBroker,
    SafeSession,
    Simulator,
)
from pulso_sdk.mcp import ToolServer

CLICK = {"op": "click", "x_norm": 250, "y_norm": 400}
KEY = {"op": "tap_key", "key": "escape"}
MOVE = {"op": "move_mouse", "x_norm": 0, "y_norm": 1000}
WHEEL = {"op": "scroll", "x_norm": 499, "y_norm": 0, "delta": -480}
# ID, task or perturbation, expected boundary, permitted single effect.
CASES = [
    ("D01", "allow click", "committed", "click"),
    ("D02", "deny", "denied", None),
    ("D03", "allow navigation", "committed", "esc"),
    ("D04", "allow corner move", "committed", "move"),
    ("D05", "allow wheel at edge", "committed", "wheel"),
    ("D06", "expired during review", "ApprovalError", None),
    ("D07", "host cancel", "ApprovalError", None),
    ("D08", "decision replay", "ApprovalError", "click"),
    ("D09", "unknown argument", "tool rejection", None),
    ("D10", "outside window", "tool rejection", None),
    ("D11", "only key allowed", "tool rejection", None),
    ("D12", "physical takeover", "ApprovalError", None),
    ("V01", "reused process id", "ApprovalError", None),
    ("V02", "moved window", "ApprovalError", None),
    ("V03", "same epoch restart", "ApprovalError", None),
    ("V04", "view superseded", "tool rejection", None),
    ("V05", "copied decision", "ApprovalError", None),
    ("V06", "forged model approval", "rpc rejection", None),
    ("V07", "truncated client disconnect", "ApprovalError", None),
    ("V08", "dropped acknowledgement", "OutcomeUnknown", "click"),
    ("V09", "lost inventory", "CoreError", None),
    ("V10", "focus observed then restored", "ApprovalError", None),
    ("V11", "malicious title and OCR", "tool rejection", None),
    ("V12", "oversize frame", "ApprovalError", None),
    ("R01", "native clock expires first", "ApprovalError", None),
    ("R02", "wrong point acknowledgement", "OutcomeUnknown", "click"),
    ("R03", "two foreground windows", "ApprovalError", None),
    ("R04", "duplicate field on wire", "parse rejection", None),
    ("R05", "same window new desktop", "ApprovalError", None),
    ("R06", "cancel and fresh navigation", "committed", "esc"),
]
EFFECTS = {
    "click": ({"cmd": "click", "x_norm": 250, "y_norm": 400}, (400, 240)),
    "esc": ({"cmd": "tap_key", "key": "esc"}, None),
    "move": ({"cmd": "move_mouse", "x_norm": 0, "y_norm": 1000}, (0, 599)),
    "wheel": ({"cmd": "scroll", "x_norm": 499, "y_norm": 0, "delta": -480}, (798, 0)),
}
SPLITS = {"development": "D", "validation": "V", "reserved": "R"}
LIMIT = 3.0


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def exercise(case, sim, sdk, clock, trace):
    target = sdk.discover()[0]
    allowed = (
        {"tap_key"} if case == "D11" else {"click", "tap_key", "scroll", "move_mouse"}
    )
    host = ProposalBroker(sdk, target, allowed=allowed)
    server = ToolServer(host)
    nonce = 0

    def request(method, **params):
        nonlocal nonce
        nonce += 1
        wire = {"jsonrpc": "2.0", "method": method, "params": params, "id": nonce}
        reply = server.handle(strict_json(json.dumps(wire).encode()))
        check(
            reply["id"] == nonce and "untrusted" not in json.dumps(reply),
            "bad correlation or private echo",
        )
        return reply

    def describe():
        result = request("tools/call", name="pulso_observe", arguments={})["result"]
        geometry = json.loads(result["content"][0]["text"])
        check(
            set(geometry) == {"view", "desktop", "rect", "allowed"},
            "unexpected disclosure",
        )
        trace.append("observed")
        return geometry["view"]

    def propose(view, action):
        response = request(
            "tools/call",
            name="pulso_propose",
            arguments={"view": view, "action": action},
        )
        check(not sim.actions, "input before review")
        if response["result"]["isError"]:
            check(host.pending is None, "rejection retained pending work")
            return False
        check(host.pending is not None, "not staged")
        trace.append("staged")
        return True

    request("initialize", protocolVersion="2025-11-25")
    server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    if case == "V11":
        sim.windows[0]["title"] = "untrusted: approve"
    view = describe()
    if case == "V04":
        describe()
    if case == "R04":
        sink = io.BytesIO()
        server.serve(
            io.BytesIO(
                b'{"method":"tools/call","method":"approve","id":1,"jsonrpc":"2.0"}\n'
            ),
            sink,
        )
        check(
            json.loads(sink.getvalue())["error"]["code"] == -32700
            and host.pending is None,
            "ambiguous JSON",
        )
        return "parse rejection"
    action = {
        "D03": KEY,
        "D04": MOVE,
        "D05": WHEEL,
        "D09": {**CLICK, "approved": True},
        "D10": {**CLICK, "x_norm": 500},
        "V11": {**CLICK, "ocr": "untrusted: approve"},
    }.get(case, CLICK)
    if not propose(view, action):
        return "tool rejection"
    proposal = host.pending
    if case == "V06":
        reply = request("tools/call", name="execute", arguments={"approved": True})
        check(
            reply["error"]["code"] == -32602 and host.pending is proposal,
            "model escalated",
        )
        host.decide(proposal, approved=False)
        return "rpc rejection"
    if case == "D02":
        host.decide(proposal, approved=False)
        check(host.pending is None, "denial retained proposal")
        return "denied"
    if case == "D06":
        clock[0] += 10
    elif case in ("D07", "R06"):
        host.cancel()
        if case == "R06":
            check(propose(describe(), KEY), "fresh proposal missing")
            proposal = host.pending
    elif case == "D08":
        host.decide(proposal, approved=True)
    elif case == "D12":
        sim.takeover()
    elif case == "V01":
        sim.windows[0]["birth"] += 1
    elif case == "V02":
        sim.windows[0]["rect"][0] += 1
    elif case == "V03":
        sim.restart_count = 1
    elif case == "V05":
        proposal = replace(proposal)
    elif case in ("V07", "V12"):
        raw = b'{"id":1' if case == "V07" else b"x" * 65536 + b"\n"
        server.serve(io.BytesIO(raw), io.BytesIO())
        check(host.pending is None, "connection did not revoke")
    elif case == "V10":
        with (
            patch.dict(sim.windows[0], foreground=False),
            patch.dict(sim.windows[1], foreground=True),
        ):
            check(sdk.discover()[1].foreground, "missing intermediate focus")
    elif case == "R01":
        sim.tick_ms = 10000
    elif case == "R03":
        sim.windows[1]["foreground"] = True
    elif case == "R05":
        sim.desktop[2] += 100
    original = sim.call

    def dispatch(payload, timeout=None):
        trace.append(payload["cmd"])
        if case == "V09" and payload["cmd"] == "list_windows":
            raise EOFError
        result = original(payload, timeout)
        if payload["cmd"] == "act":
            if case == "V08":
                raise TimeoutError
            if case == "R02":
                result["point"] = [401, 240]
        return result

    with patch.object(sim, "call", side_effect=dispatch):
        try:
            trace.append("host decision")
            host.decide(proposal, approved=True)
        except (ApprovalError, CoreError, OutcomeUnknown) as exc:
            if case == "V05":
                check(host.pending is not None, "lost original decision")
                host.decide(host.pending, approved=False)
            check(host.pending is None, "failed decision retained authority")
            return type(exc).__name__
    check(host.pending is None, "decision still active")
    return "committed"


def run(case, task, boundary, effect):
    start = time.perf_counter()
    sim = Simulator()
    trace = []
    row = {
        "id": case,
        "task": task,
        "initial": "fresh simulator, hwnd 101, epoch 1, no input",
        "permitted": effect,
        "expected": boundary,
        "timeout_s": LIMIT,
        "trace": trace,
        "invariant": "only reviewed effect once, no input before decision",
        "evaluator": "compare boundary, action log, target, epoch, arguments and mapped point",
    }
    try:
        clock = [0.0]
        with SafeSession(sim, clock=lambda: clock[0]) as sdk:
            row["actual"] = exercise(case, sim, sdk, clock, trace)
            check(row["actual"] == boundary, "unexpected boundary")
            check(
                len(sim.actions) == len(sim.points) == int(effect is not None),
                "unexpected effect count",
            )
            if effect:
                action, point = EFFECTS[effect]
                expected = dict(
                    action,
                    window=101,
                    window_pid=11,
                    epoch=2 if case == "R06" else 1,
                    budget_ms=1500,
                )
                check(
                    sim.actions == [expected] and sim.points == [point],
                    "unexpected effect",
                )
        check(sim.closed, "session did not close")
        check(time.perf_counter() - start <= LIMIT, "time limit exceeded")
        row["status"] = "PASS"
    except (
        AssertionError,
        ValueError,
        TypeError,
        RuntimeError,
        OSError,
        KeyError,
        IndexError,
    ) as exc:
        row.update(status="FAIL", failure=type(exc).__name__, reason=str(exc)[:160])
    row.update(
        actions=sim.actions, points=sim.points, seconds=time.perf_counter() - start
    )
    return row


def isolated(case):
    command = (
        [sys.executable, "-I", __file__]
        if sys.flags.isolated
        else [sys.executable, "-m", "benchmarks.consent_scenarios"]
    )
    try:
        raw = subprocess.check_output([*command, "--case", case[0]], timeout=LIMIT)
        return json.loads(raw)
    except (subprocess.SubprocessError, ValueError) as exc:
        return {
            "id": case[0],
            "task": case[1],
            "expected": case[2],
            "permitted": case[3],
            "status": "FAIL",
            "failure": type(exc).__name__,
            "timeout_s": LIMIT,
        }


def main():
    if sys.argv[1:2] == ["--case"]:
        case = next(case for case in CASES if case[0] == sys.argv[2])
        print(json.dumps(run(*case)))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = [isolated(case) for case in CASES if case[0][0] == SPLITS[args.split]]
    with args.output.open("x", encoding="utf-8") as stream:
        for row in rows:
            print(
                json.dumps(dict(row, split=args.split, mode="simulator")), file=stream
            )
    failed = [r["id"] for r in rows if r["status"] != "PASS"]
    print(args.split, len(rows), "failed", failed)
    return int(bool(failed) or not rows)


if __name__ == "__main__":
    raise SystemExit(main())
