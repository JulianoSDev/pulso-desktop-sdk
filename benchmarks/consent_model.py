"""Compare bounded consent traces with actual installed SDK effects."""
from __future__ import annotations

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from pulso_sdk import ApprovalError, CoreError, OutcomeUnknown, SafeSession, Simulator

CLICK = {"op": "click", "x_norm": 250, "y_norm": 400}
ALPHABET = "AECTRFGI"
EVENTS = {"C": "cancel", "T": "host_ttl", "R": "restart", "F": "focus", "G": "geometry", "I": "invalid"}
FAULTS = (*EVENTS.values(),
          "core_rollback", "input", "birth", "display", "sibling", "lost_ack", "close")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def reject(fn, error=ApprovalError):
    try:
        fn()
    except error:
        return
    raise AssertionError(f"expected {error.__name__}")


def issue(sdk):
    return sdk.approve(sdk.prepare(101, CLICK))


def invalidate(fault, sdk, sim, clock):
    if fault == "cancel":
        sdk.cancel()
    elif fault == "host_ttl":
        clock[0] += 10
    elif fault == "restart":
        sim.restart_count = getattr(sim, "restart_count", 0) + 1
    elif fault == "focus":
        with patch.dict(sim.windows[0], foreground=False), patch.dict(sim.windows[1], foreground=True):
            sdk.discover()
    elif fault == "geometry":
        with patch.dict(sim.windows[0], rect=[1, 0, 800, 600]):
            sdk.discover()
    elif fault == "invalid":
        with patch.dict(sim.windows[0], birth=0):
            reject(sdk.discover, CoreError)
    elif fault == "core_rollback":
        sim.tick_ms -= 1
    elif fault == "input":
        sim.takeover()
    elif fault == "birth":
        with patch.dict(sim.windows[0], birth=1002):
            sdk.discover()
    elif fault == "display":
        with patch.object(sim, "desktop", [-800, 0, 1600, 600]):
            sdk.discover()
    elif fault == "sibling":
        sdk.execute(issue(sdk))
    elif fault == "lost_ack":
        grant = issue(sdk)
        call = sim.call

        def drop(payload, timeout=None):
            result = call(payload, timeout)
            if payload["cmd"] == "act":
                raise TimeoutError
            return result

        with patch.object(sim, "call", drop):
            reject(lambda: sdk.execute(grant), OutcomeUnknown)
        reject(lambda: sdk.execute(grant))
    elif fault == "close":
        sdk.close()
    else:
        raise AssertionError("unknown fault")


def readback(sim, count):
    require(sim.points == [(400, 240)] * count and len(sim.actions) == count, "effect count or pixel")
    for action in sim.actions:
        require(action["cmd"] == "click" and action["window"] == 101 and action["window_pid"] == 11
                and action["x_norm"] == 250 and action["y_norm"] == 400, "wrong action")


def trace_case(trace, edges):
    sim, clock = Simulator(), [0.0]
    with SafeSession(sim, clock=lambda: clock[0]) as sdk:
        grant = issue(sdk)
        valid, count = True, 0
        for op in trace:
            edges[("live" if valid else "invalid") + "/" + op] += 1
            if op == "A":
                grant, valid = issue(sdk), True
            elif op == "E":
                if valid:
                    sdk.execute(grant)
                    count += 1
                else:
                    reject(lambda old=grant: sdk.execute(old))
                valid = False
            else:
                invalidate(EVENTS[op], sdk, sim, clock)
                valid = False
            readback(sim, count)
    return count


def recovery_case(stage, fault):
    sim, clock = Simulator(), [0.0]
    sim.tick_ms = 10
    with SafeSession(sim, clock=lambda: clock[0]) as sdk:
        view = sdk.observe(101)
        if stage != "view":
            proposal = sdk.propose(view, CLICK)
        if stage == "grant":
            grant = sdk.approve(proposal)
        invalidate(fault, sdk, sim, clock)
        # Reads must observe a changed epoch/restart/tick before local staging can know.
        if fault in {"restart", "core_rollback", "input"}:
            sdk.discover()
        if stage == "view":
            reject(lambda: sdk.propose(view, CLICK))
        elif stage == "proposal":
            reject(lambda: sdk.approve(proposal))
        else:
            reject(lambda: sdk.execute(grant))
        count = int(fault in {"sibling", "lost_ack"})
        readback(sim, count)
        if fault == "close":
            reject(lambda: sdk.observe(101))
        else:
            fresh = issue(sdk)
            sdk.execute(fresh)
            reject(lambda: sdk.execute(fresh))
            count += 1
            readback(sim, count)
        return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    edges, effects = Counter(), Counter()
    with args.output.open("x", encoding="utf-8", newline="\n") as out:
        def record(identity, fn, *params):
            try:
                n = fn(*params)
            except Exception as exc:
                print(json.dumps(dict(identity, status="FAILED", error=type(exc).__name__)), file=out)
                raise
            print(json.dumps(dict(identity, status="VERIFIED", effects=n)), file=out)
            return n

        for steps in itertools.product(ALPHABET, repeat=4):
            trace = "".join(steps)
            effects[record({"trace": trace}, trace_case, trace, edges)] += 1
        for stage, fault in itertools.product(("view", "proposal", "grant"), FAULTS):
            record({"stage": stage, "fault": fault}, recovery_case, stage, fault)
    require(sum(effects.values()) == 4096 and len(edges) == 16, "incomplete enumeration")
    print(json.dumps({"traces": 4096, "effects_histogram": effects, "edge_visits": edges,
                      "stage_fault_pairs": 3 * len(FAULTS)}, sort_keys=True))


if __name__ == "__main__":
    main()
