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
