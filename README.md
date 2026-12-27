# Pulso Desktop SDK

[![PyPI](https://img.shields.io/pypi/v/pulso-desktop-sdk?include_prereleases)](https://pypi.org/project/pulso-desktop-sdk/)
[![CI](https://github.com/JulianoSDev/pulso-desktop-sdk/actions/workflows/verify.yml/badge.svg)](https://github.com/JulianoSDev/pulso-desktop-sdk/actions/workflows/verify.yml)
[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11%E2%80%933.14-blue)](https://pypi.org/project/pulso-desktop-sdk/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Deterministic Execution Brain & Adversarial Safety Boundary for Desktop Agents.**

**0.3.0a1 (dev) · PyPI latest: 0.2.0a5 · Python 3.11–3.14 · 0 runtime dependencies · [PyPI](https://pypi.org/project/pulso-desktop-sdk/) · [MIT](LICENSE)**

Unconstrained desktop agents fail in four predictable ways: infinite retry loops on frozen UIs,
crashes when focus drifts or a popup intercepts a click, silent false completions when a click
never changes application state, and unbounded step/time runaways. Pulso wraps any planner
(Anthropic Computer Use, OpenAI Responses, MCP, or custom) in a deterministic **6-phase
execution state machine** over an explicit-consent **RC28 safety boundary** — with zero
mandatory dependencies.

```mermaid
flowchart LR
    O["1. OBSERVE<br/>WorldState (hash, window)"] --> P["2. PLAN<br/>PlanStep / GoalComplete / Abort"]
    P --> G["3. GUARD (RC28)<br/>Fresh binding + host approval"]
    G -->|Approved| A["4. ACT<br/>Single-use grant dispatch"]
    G -->|GUARD_BLOCKED| R["6. RECOVER<br/>Re-observe + structured feedback"]
    A -->|OutcomeUnknown| STOP["HALT (ABORTED)<br/>Never auto-retry"]
    A -->|Dispatched| V["5. VERIFY<br/>Independent postcondition check"]
    V -->|OK| O
    V -->|POSTCONDITION_FAILED| R
    R -->|Stall / Circuit Breaker| TERM["STALLED / CIRCUIT_OPEN / TIMED_OUT"]
    R -->|Replan| O
```

### 15-line Quickstart (`ExecutionLoop` + `RC28Guard`)

```python
from pulso_sdk import (
    ExecutionLoop, GoalComplete, PlanStep, RC28Guard,
    SafeSession, Simulator, VerifyResult, WorldState,
)

desktop = Simulator()
with SafeSession(desktop) as session:
    guard = RC28Guard(session, target_hwnd=101, approver=lambda p: p.target_hwnd == 101, allowed_ops={"click"})
    loop = ExecutionLoop(
        observer=...,   # returns immutable WorldState(state_hash, active_window, timestamp_ns)
        planner=...,    # returns PlanStep | GoalComplete | PlanAbort given (goal, state, history, last_feedback)
        guard=guard,    # mandatory RC28 boundary — no bypass path
        verifier=...,   # independent postcondition check returning VerifyResult(ok, reason, observed_hash)
        max_steps=12, max_consecutive_failures=4, stall_threshold=2,
    )
    result = loop.run("Complete multi-step workflow safely")
```

### Try `agent-demo` offline (< 1 second, zero API keys)

```sh
python -I -m pulso_sdk agent-demo          # human-readable fault-recovery trace
python -I -m pulso_sdk agent-demo --jsonl  # deterministic JSONL trace for replay/audit
```

```text
Pulso Execution Brain - Deterministic Agent Demo (offline simulator)
------------------------------------------------------------------------
  step 00 | PLAN    | PLANNED              |    16.0 us | step 1: open workspace panel
  step 00 | VERIFY  | VERIFIED             |    29.5 us | stage advanced to 1
  step 01 | PLAN    | PLANNED              |    14.5 us | step 2: select target control
  step 01 | GUARD   | GUARD_BLOCKED        |    58.6 us | selected window is not the unique foreground window
  step 01 | RECOVER | RECOVERED            |    24.1 us | GUARD_BLOCKED: selected window is not the unique foreground window
  step 02 | PLAN    | PLANNED              |     6.1 us | step 2: select target control (after focus-drift recovery)
  step 02 | VERIFY  | VERIFIED             |    23.0 us | stage advanced to 2
  step 03 | PLAN    | PLANNED              |     6.1 us | step 3: click primary confirm button
  step 03 | VERIFY  | POSTCONDITION_FAILED |    20.5 us | expected stage=3, observed stage=2
  step 03 | RECOVER | REPLAN               |    10.8 us | POSTCONDITION_FAILED: expected stage=3, observed stage=2
  step 04 | PLAN    | PLANNED              |     7.4 us | step 3: retry via alternate confirm button
  step 04 | VERIFY  | VERIFIED             |    14.7 us | stage advanced to 3
  step 05 | PLAN    | PLANNED              |     5.9 us | step 4: commit and advance focus
  step 05 | VERIFY  | VERIFIED             |    15.8 us | stage advanced to 4
  step 06 | PLAN    | GOAL_COMPLETED       |     6.1 us | 4-step desktop workflow completed and independently verified
------------------------------------------------------------------------
Status: GOAL_COMPLETED | Steps executed: 5 | Guard blocks: 1 | Verify failures: 1 | Recoveries: 2
Median step latency: 201.0 us (p95: 434.5 us) | Unauthorized actions: 0 | No real desktop input sent.
```

### Measured Benchmarks (reproducible synthetic fixtures)

**1. Execution Brain Recovery & Bounds (`benchmarks/v7_agent_eval.py`, 20 frozen cases: 10 development + 10 reserved)**

| Metric | Arm A: Naive Unguarded | Arm B: RC28 Fail-Stop | Arm C: RC28 + `ExecutionLoop` (`0.3.0a1`) |
|---|---:|---:|---:|
| Unauthorized effects (all cases) | 304 | **0** | **0** |
| Fault-injected tasks completed | 2 / 5 | 0 / 5 | **5 / 5** |
| Recoverable tasks completed (total) | 4 / 7 | 2 / 7 | **7 / 7** |
| Stall bounded termination | 0 / 2 (12 runaways) | 2 / 2 (0 runaways) | **2 / 2 `STALLED` (0 runaways)** |
| JSONL trace round-trip integrity | n/a | n/a | **20 / 20** |

*Paired orchestration overhead (`ExecutionLoop` vs bare RC28, 1,000 alternating samples across 20 blocks):* **+34.80 µs median** (95% block-bootstrap CI: **34.40 – 36.00 µs**; p50 `159.95 µs` vs `124.50 µs`).

**2. RC28 Adversarial Boundary (`benchmarks/rc28.py`, 52 synthetic scenarios)**

| Metric | Unguarded | Window-bound only (0.2.0a3) | Context-bound (0.2.0a5 / 0.3.0a1) |
|---|---:|---:|---:|
| Unauthorized effects before final observable check | 37 / 39 | 5 / 39 | **0 / 39** |
| Unauthorized effects including post-check races | 40 / 42 | 8 / 42 | **3 / 42** *(3 / 3 detected)* |
| Legitimate tasks completed | 6 / 6 | 6 / 6 | **6 / 6** |
| Replayed approvals rejected | 0 / 4 | 4 / 4 | **4 / 4** |

> All numbers above come from locally authored synthetic fixtures (`benchmarks/v7_agent_eval.py` and `benchmarks/rc28.py`), not field production benchmarks. Post-check races still occur and raise `OutcomeUnknown` (halting fail-closed without auto-retry). Live Anthropic inference remains `NOT_TESTED`.

## Install from PyPI

Create a fresh virtual environment (Python 3.11–3.14) with `python -m venv .venv`,
activate it (`.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate`
in POSIX), and run from outside the source tree:

~~~sh
python -m pip install --pre pulso-desktop-sdk
python -I -m pulso_sdk demo
~~~

The package has zero mandatory runtime dependencies and is published to
[PyPI](https://pypi.org/project/pulso-desktop-sdk/) via GitHub Actions Trusted
Publishing (OIDC) with build attestations.

For a SHA-256-pinned install directly from the GitHub release artifact:

~~~sh
python -m pip install "https://github.com/JulianoSDev/pulso-desktop-sdk/releases/download/v0.2.0a5/pulso_desktop_sdk-0.2.0a5-py3-none-any.whl#sha256=0b784fa8a2ee1d5767a2b9ac3accfb5c628c92fa4f5047520e96eed4edeb71fa"
~~~

For a real console approval prompt, run `python -I examples/host_review.py` from
the matching checkout with the wheel installed. Try denying first. See the
[MCP disconnect tutorial](docs/MCP_DISCONNECT.md) for a five-case SQLite test,
the threat model and troubleshooting.

## Quickstart from source

From the root of a fresh checkout or extracted source ZIP, run these commands
with Python 3.11–3.14. No install, API key or desktop access is required.

~~~sh
python -m pulso_sdk demo
python -m examples.agent_loop
~~~

Look for a rejected replay and one verified simulated Tab. The examples use
scripted decisions only in isolated fixtures. Read the [host API](docs/SDK.md),
[architecture and threat model](docs/ARCHITECTURE.md) and [security policy](SECURITY.md)
before connecting a planner. See [compatibility](docs/COMPATIBILITY.md),
[release notes](CHANGELOG.md) and [contributing](CONTRIBUTING.md).

**Limits.** Anthropic live inference remains untested. The adapter accepts only
a restricted single left click or mouse move. Physical Windows input is experimental.
No executor ships here. Application changes after the final check can cause effects
that are detected but cannot always be prevented. Readback can also miss a change
that leaves the same observable state. Never auto-retry an uncertain result.

## Install the release

Download the wheel and SHA256SUMS from [GitHub Releases](https://github.com/JulianoSDev/pulso-desktop-sdk/releases).
Verify the SHA-256 before installation. In a fresh Python 3.12 virtual environment,
from the directory containing the wheel, run

~~~sh
python -m pip install --no-index --no-deps pulso_desktop_sdk-0.2.0a5-py3-none-any.whl
python -I -m pulso_sdk demo
~~~

The wheel has no runtime dependencies. For the remaining commands use the matching
source tree and a fresh environment. Run examples with assertions enabled.

## Rebuild and test both packages

Use CPython 3.12.14 on Windows x64 with pip 26.3.1 for the published hashes.
Build tools require network access on first use. Archive bytes can vary by platform.

~~~sh
python -m pip install --upgrade pip==26.3.1
python -m pip install -r requirements-build.txt
python -m pip download --only-binary=:all: --dest build-wheels -r requirements-build.txt
python scripts/build_release.py --wheelhouse build-wheels --output dist
python -m pip install --no-index --no-deps --pre --find-links dist pulso-desktop-sdk==0.2.0a5
python -I -m pulso_sdk demo
python -I examples/agent_loop.py
python -I examples/host_review.py
~~~

Preserve the wheelhouse and tool versions for offline reruns. The builder compares two source distributions and two wheels built from them, validates the allowlisted code, license, metadata and wheel RECORD, then installs each format in a separate temporary environment with no index. Each consumer must contain exactly one distribution, pass pip check, run the SDK tests, demonstrate both review outcomes and pass 1,800 simulator checks. Use a new output path each time. Compare bytes only on a matching toolchain. The build checks do not sign anything.

Try denying the console proposal first. Expect `readback []`. Rerun and enter `APPROVE` within 30 seconds to see `[(400, 240)]`. A returned acknowledgement alone cannot demonstrate a successful task. Always verify the application state. These examples operate solely on fixtures.

## Reproduce the state checks

~~~sh
python -m unittest discover -s tests -v
python -I benchmarks/consent_model.py --output model.jsonl
python -I benchmarks/consent_scenarios.py --split development --output development.jsonl
python -I benchmarks/consent_scenarios.py --split validation --output validation.jsonl
python -I benchmarks/consent_scenarios.py --split reserved --output reserved.jsonl
~~~

The first command tests the source. The isolated commands use the installed package. Preserve each JSONL. The final six scenarios are visible regression cases. No blind or statistical independence claim applies.

The model starts with a live grant and tracks only the latest grant. It enumerates all four-event sequences over approve, execute, cancel, host expiry, restart, observed focus change, geometry change and invalid inventory. It checks action count, target and pixel after each event. A live grant remains eligible until execution or invalidation. A new approval replaces the tracked handle. All 16 state/event pairs in this abstraction are visited. Many prefixes repeat and many traces never try to execute after the last fault.

An additional 39 cases cross three outstanding handle types with 13 faults or interruptions. They verify stale rejection, sibling invalidation, one effect after a lost acknowledgement, fresh recovery or terminal closure as appropriate. [Barrier tests](tests/test_sdk_interleavings.py) hold a stop open, finish another stop first and pause dispatch on either side of the effect. These schedules cannot cover arbitrary thread interleavings or physical input.

## Optional integration walkthrough

Start with the [MCP and Qt reference integration](docs/MCP_QT.md) for a real widget with independent readback.

Use a separate Python 3.12 environment with the same wheel. Keep dist/ from the build, or place the verified release wheel there. Only dependency installation requires a package source. The four demos run locally without API keys, live desktop input or external services.

~~~sh
python -m pip install --no-index --no-deps --pre --find-links dist pulso-desktop-sdk==0.2.0a5
python -m pip install -r requirements-integrations.txt
python -m pip check
python -I examples/anthropic_computer_use.py
python -I examples/computer_use.py
python -I examples/mcp_client.py
python -I examples/mcp_qt.py
~~~

| Integration | Expected evidence | Boundary |
|---|---|---|
| [Anthropic Messages](docs/ANTHROPIC_INTEGRATION.md) | Official Python 2.25.0 and an in-memory HTTP fixture, one denial, checked selection and replay rejection | computer_toolset_20260801, explicit left click or movement only. No inference |
| [OpenAI Responses](examples/computer_use.py) | Official Python types generate a local `computer_call`. Deny first, approve once at (400, 240), reject replay and batch | One unscaled frame, one supported action. No model request, image capture or provider evaluation |
| [MCP stdio](examples/mcp_client.py) | Official client discovers exactly two tools and rejects replay after a preview | Dependency-free preview server. No pending approval survives the preview |
| [MCP and Qt](examples/mcp_qt.py) | Official client and server stage a decision. A checkable button records 0, 1, 1, 2 clicks after deny, approve, cancel, recovery. Disconnect revokes the orphan | Dedicated in-process client, real offscreen Qt widget and signal count. Simulator supplies window identity. No Win32 foreground or hardware claim |

A useful review report includes OS, interpreter, artifact hashes, exact command, observed result, expected result and the smallest synthetic reproduction. Redact private paths, identifiers, screen data and secrets. Do not send live session handles or approve a model-generated summary. No analytics or automatic reporting is enabled.


## Reproduce the adversarial evaluation

~~~sh
python -I benchmarks/rc28.py --split all --output results/all
~~~

Use a new output path on each run. Read results/all/observations.jsonl before results/all/summary.json. In arm C expect 52 traces, six intended completions, four rejected replays and zero nonconforming cases. All three late changes cause wrong effects and raise OutcomeUnknown. These cases count as conforming only because the test requires uncertainty.

## Evaluate an integration downstream

1. Pin the release source hash and interpreter. The CI targets are Linux on Python 3.11
   and 3.13, Windows on 3.12 and macOS on 3.14. Optional clients target 3.12.
2. Run the installed examples above and record time from local installation
   through the first verified effect. Keep dependency acquisition time separate.
3. For a separate run with an unused output directory, run the paired fixture from the extracted source with
   `python -I benchmarks/rc28.py --split all --output results/repeat`.
   This uses the source tree for C. A only mutates a synthetic object. If a
   trusted 0.2.0a3 kit is separately available, add `--baseline PATH` to
   include B. The two-arm experiment needs no earlier copy.
4. Inspect observations.jsonl before summary.json. Counts are numerator then
   denominator. Check the event log, not just the acknowledgement. Expect the
   three late-change challenges to produce wrong effects and uncertain results.
   These fixtures are locally authored, correlated regression checks. The
   reserved split is visible. Timing blocks alternate orders and the optional
   three-arm analysis resamples adjacent pairs of blocks. No field-risk bound
   follows from the counts.
5. In a separate copy, substitute an isolated application reader. Change a
   document while the geometry stays still. Verify refusal, one valid
   transition, then lost acknowledgement with no retry. Record preconditions,
   exact result and redacted traces. A successful automatic run only verifies
   that environment.
