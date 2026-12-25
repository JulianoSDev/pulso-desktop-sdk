"""Synthetic policy benchmark, runnable without a model, display or provider."""
from __future__ import annotations

import math
import platform
from time import perf_counter_ns

from .session import ApprovalError, SafeSession
from .simulator import Simulator

_ACTION = {"op": "click", "x_norm": 250, "y_norm": 400}
_SCENARIOS = (
    "approved", "replayed", "stale_epoch", "wrong_foreground",
    "changed_pid", "changed_geometry", "expired", "cancelled", "unknown_operation",
)


def _scenario(name: str) -> tuple[bool, int]:
    sim = Simulator()
    now = [1.0]
    with SafeSession(sim, ttl_s=1, clock=lambda: now[0]) as sdk:
        accepted = False
        try:
            if name == "unknown_operation":
                sdk.prepare(101, {"op": "unsupported"})
            else:
                proposal = sdk.prepare(101, _ACTION)
                grant = sdk.approve(proposal)
                if name == "replayed":
                    sdk.execute(grant)
                elif name == "stale_epoch":
                    sim.takeover()
                elif name == "wrong_foreground":
                    sim.foreground(202)
                elif name == "changed_pid":
                    sim.windows[0]["pid"] += 100
                elif name == "changed_geometry":
                    sim.windows[0]["rect"][2] += 20
                elif name == "expired":
                    now[0] += 2
                elif name == "cancelled":
                    sdk.cancel()
                sdk.execute(grant)
                accepted = True
        except ApprovalError:
            pass
        expected_accept = name == "approved"
        expected_dispatches = 1 if name in {"approved", "replayed"} else 0
        return accepted == expected_accept and len(sim.actions) == expected_dispatches, len(sim.actions)


def _percentile(samples: list[int], q: float) -> float:
    return round(sorted(samples)[max(0, math.ceil(q * len(samples)) - 1)] / 1_000_000, 6)


def benchmark(iterations: int = 200) -> dict:
    """Measure local simulator+SDK overhead, never OS/model performance."""
    if type(iterations) is not int or not 1 <= iterations <= 10_000:
        raise ValueError("iterations must be 1..10000")
    rows = []
    for name in _SCENARIOS:
        elapsed = []
        passed = dispatches = 0
        for _ in range(iterations):
            start = perf_counter_ns()
            ok, count = _scenario(name)
            elapsed.append(perf_counter_ns() - start)
            passed += int(ok)
            dispatches += count
        rows.append({"scenario": name, "passed": passed, "trials": iterations,
                     "simulated_dispatches": dispatches,
                     "median_ms": _percentile(elapsed, 0.5),
                     "p95_ms": _percentile(elapsed, 0.95)})
    return {
        "benchmark": "pulso-sdk-policy-simulator-v1", "mode": "synthetic",
        "python": platform.python_version(), "platform": platform.system(),
        "iterations_per_scenario": iterations,
        "passed": sum(row["passed"] for row in rows),
        "trials": iterations * len(rows), "scenarios": rows,
        "limitations": "No native desktop, model inference, network, or physical cancellation is measured.",
    }
