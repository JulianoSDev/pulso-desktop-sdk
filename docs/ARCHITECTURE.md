# Architecture and threat model

The trusted host selects a target and an operation allowlist. It owns the
transport, application reader, clock, approval interface and session. Keep
untrusted code in a separate process without access to those resources.

```mermaid
sequenceDiagram
    participant Planner as Untrusted Planner / Agent
    participant Host as Trusted Host + SafeSession
    participant App as Target Application / Reader

    Host->>App: observe(window, geometry, epoch, app witness)
    Host->>Planner: single-use view_id + allowed ops
    Planner->>Host: propose(view_id, action)
    Host->>Host: out-of-band human decision (grant or deny)
    Host->>App: re-check focus, geometry, app witness & expiry
    Host->>App: execute single action (consumes grant, invalidates siblings)
    Host->>App: independent readback vs expected_context
    alt matches expected state
        Host-->>Planner: verified
    else mismatch or lost ACK
        Host-->>Planner: OutcomeUnknown (stop, no automatic replay)
    end
```

1. Before inference, SafeSession observes a window, process birth, input epoch,
   geometry, deadline and optional application witness. ProposalBroker returns
   a single-use view ID, geometry and allowed operations to the planner.
2. An adapter parses one proposal. The host displays the exact operation,
   target, resolved point, expiry and intended transition on an independent
   surface. Denial discards the proposal. Only the host can grant approval.
3. Execution consumes the grant, reads state again, checks continuity and
   invalidates sibling work before asking the transport for one effect.
4. With a context reader and distinct expected bytes, the session checks the
   resulting state. Without both, success can mean only an acknowledgement.
   After an unknown outcome, stop and inspect independently. Never replay.

Treat model text, screenshots, tool arguments and embedded instructions as
untrusted. Replay, changed coordinates, stale grants and disconnects have
[regression tests](../tests). A valid click can still be harmful. No sandbox,
human authentication or prompt injection detection is provided. Raw transport
access bypasses approval. A compromised host, a misleading reader, a transient
state change or concurrent input can defeat the checks. Cancellation cannot
undo an effect. Keep private application state out of planner messages and logs.

See the [host API](SDK.md) and [worked example](MCP_QT.md).

## Deterministic Execution Brain (`pulso_sdk.agent`)

`ExecutionLoop` layers a deterministic 6-phase state machine on top of `SafeSession`:

1. **`OBSERVE`** — `Observer.observe()` returns an immutable `WorldState(state_hash, active_window, timestamp_ns, metadata)`.
2. **`PLAN`** — `Planner.plan(goal, state, history, last_feedback)` returns `PlanStep(action, expected_postcondition, rationale)`, `GoalComplete(summary)`, or `PlanAbort(reason)`. Any malformed return halts fail-closed (`ABORTED`).
3. **`GUARD`** — `RC28Guard.authorize(step)` binds a fresh `SafeSession` observation, validates the closed action schema and optional `allowed_ops`, invokes the host-side `approver(proposal)`, and emits a single-use `Approval`. `ExecutionLoop` requires an `RC28Guard` instance and verifies `type(approval) is Approval` before `ACT`; there is no bypass path.
4. **`ACT`** — `Executor.execute(approval, step)` (default: `SessionExecutor`) dispatches the single approved action. If `OutcomeUnknown` is raised, the loop emits `OUTCOME_UNKNOWN` and halts immediately (`ABORTED`) — never auto-retrying an uncertain effect.
5. **`VERIFY`** — `Verifier.verify(before, after, expected_postcondition)` independently checks the post-action `WorldState` and returns `VerifyResult(ok, reason, observed_hash)`.
6. **`RECOVER`** — Triggered on `GUARD_BLOCKED`, `POSTCONDITION_FAILED`, `EXECUTOR_ERROR`, or `STALL_DETECTED`. Re-observes the post-fault state, invokes an optional host-owned `recovery_hook(feedback, state)`, and feeds structured `StepFeedback` into the next `PLAN` turn.

### Stall Detection and Circuit Breakers

- **Stall detection:** tracks consecutive observations with an identical `state_hash`. At `stall_threshold`, emits `STALL_DETECTED` and injects recovery feedback to force an alternative plan. If state remains unchanged past `max_stall_recoveries`, terminates cleanly with `STALLED`.
- **Circuit breakers:** enforces hard caps on `max_steps` (`CIRCUIT_OPEN`), `max_consecutive_failures` (`CIRCUIT_OPEN`), and `max_wall_time_s` (`TIMED_OUT`).

### `ExecutionTrace` JSONL Schema

Each phase appends an immutable `TraceEvent` serialized as one JSON object per line via `trace.to_jsonl()` (and round-trippable via `ExecutionTrace.from_jsonl()`):

```json
{"latency_us":58.6,"phase":"GUARD","reason":"selected window is not the unique foreground window","state_hash":"a1b2c3d4e5f6","status":"GUARD_BLOCKED","step_index":1,"timestamp_ns":123456789}
```

`trace.summary()` aggregates `status`, `total_steps`, `total_events`, `guard_blocks`, `postcondition_failures`, `stall_detections`, `recoveries`, `outcome_unknowns`, and `latency_p50_us` / `latency_p95_us` / `latency_p99_us`.
