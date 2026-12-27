# Pulso Desktop SDK

**Python 3.11+ · 0.3.0a1 · experimental.** A portable, standard-library-only deterministic Execution Brain and explicit-consent safety boundary for desktop AI agents. Use the same host API and `ExecutionLoop` with the in-memory simulator or a matching Windows core. The package contains neither an executable nor a model client.

## Install and try

From a reviewed source directory run

```sh
python -m pip install .
python -m pulso_sdk demo
python -m pulso_sdk agent-demo
python -m pulso_sdk benchmark --iterations 200
```

Alternatively install the locally built wheel with `python -m pip install --no-index --no-deps path/to/file.whl`. The commands above have no desktop or network access at runtime. The CLI benchmark accepts 1 to 10,000 iterations per scenario and exits nonzero on a failed check.

## Minimal integration

```python
from pulso_sdk import ApprovalError, SafeSession, Simulator

desktop = Simulator()
with SafeSession(desktop) as session:
    view = session.observe(101)
    # Only the action dictionary needs to come from the planner.
    proposal = session.propose(view, {"op": "click", "x_norm": 250, "y_norm": 400})
    assert proposal.point == (400, 240)
    # Scripted approval only for this in-memory test.
    grant = session.approve(proposal)
    session.execute(grant)
    assert desktop.points == [(400, 240)]
    try:
        session.execute(grant)
    except ApprovalError:
        print("Replay rejected")
```

Never automate approval on a live desktop. A planner may see a limited observation and return untrusted JSON. Keep all Python objects, native transport handles and approval methods with the trusted host. Validate duplicate fields, non-finite numbers and byte sizes when implementing your own JSON boundary. The built-in stdio adapter does so.

## Operations and coordinates

Use exactly the fields below. Floats and booleans are invalid coordinates. Extra fields, arbitrary text, macros, clipboard, shell, application launch, capture and focus changes are unavailable.

| `op` | Additional required fields | Constraints |
|---|---|---|
| `click` | `x_norm`, `y_norm` | One left click |
| `move_mouse` | `x_norm`, `y_norm` | One absolute move |
| `scroll` | `x_norm`, `y_norm`, `delta` | Signed multiple of 120, absolute value 120 to 480 |
| `tap_key` | `key` | tab, up, down, left, right, home, end, pageup, pagedown, escape |

Coordinates are integers from 0 through 1000 on the **virtual desktop**. For each axis the physical pixel equals `origin + (normalized * (size - 1) + 500) // 1000`. Origins can be negative. Rectangles are `(left, top, width, height)`, inclusive on the top and left and exclusive on the bottom and right. The SDK checks the mapped point against the reviewed window. Native input additionally checks the root window at the point. A point inside the rectangle can still hit an unintended control. A grid this coarse cannot address every pixel on a large monitor.

## Public API

Import the following names from `pulso_sdk`. The API is synchronous. Run blocking operations off a GUI event loop. Use a dedicated session and transport per human-controlled target. A context manager closes the session even on errors.

### SafeSession

| Method | Contract |
|---|---|
| `SafeSession(transport, *, ttl_s=10.0, clock=time.monotonic, context_reader=None)` | Trusted host constructor. TTL in (0, 30] seconds. Use a monotonic clock. Values below 1 ms cannot yield usable permits. |
| `SafeSession.from_native(exe, *, ttl_s=10.0, context_reader=None)` | Windows only. Absolute path to a trusted, locally built matching executable. Starts lazily on the first read. |
| `discover() -> tuple[Window, ...]` | Minimal window metadata. Native v2 only inspects the foreground. |
| `observe(target_hwnd) -> Observation` | Record identity, geometry, input generation and expiry **before inference**. Up to 16 outstanding observations, proposals and approvals combined. |
| `propose(view, raw) -> Proposal` | Parse a single mapping and bind it to the original view. A successfully parsed request consumes the view. No input. |
| `prepare(target_hwnd, raw) -> Proposal` | Validate an already known operation and take a fresh view. Use the two-step form for planning across time. |
| `discard(item) -> None` | Withdraw an observation or proposal. To revoke existing approvals, use cancel. |
| `approve(proposal) -> Approval` | Trusted host only, after explicit human review. Consumes the original object. Copies are invalid. |
| `execute(approval, *, expected_context=None) -> None` | Serialize execution, consume the approval before revalidation, revoke sibling plans at dispatch, then check the response. Never retry automatically. |
| `cancel() -> None` | Immediately invalidate local authority and request native stop. Can run from another thread. With the v2 transport a failed stop write discards the child and raises CoreError. A completed write cannot establish when the core handled it. |
| `close() -> None` | Idempotent shutdown. Revokes grants and closes the transport. |

An approved operation may change focus or trigger irreversible effects. A successful return acknowledges input submission. Check the resulting application state independently before deciding whether a task succeeded.

### Value objects

| Type | Fields and use |
|---|---|
| `Window` | `hwnd`, `pid`, `rect`, `foreground`, `minimized`, `birth` (opaque process creation time) |
| `Observation` | `id`, `window`, `desktop`, `expires_at` (local monotonic seconds) |
| `Action` | `Action.parse(raw)` validates the public operation. `op`, immutable `parameters`, `point(desktop)`. The internal key spelling for escape is esc. `native_payload` is a legacy trace helper, never an authorization token. |
| `Proposal` | `id`, `target_hwnd`, `target_pid`, `target_birth`, `target_exe`, `target_rect`, `desktop`, `action`, `point` (None for a key), `expires_at` |
| `Approval` | Opaque, one-use `id` and `proposal`. Keep the original object in process. Do not log, persist or reconstruct it. |

The executable basename is for host review and can be misleading. It does not attest to software origin. Present it as untrusted text. Never use file names alone to decide whether input is safe.

### ProposalBroker and agent integration

Construct `ProposalBroker(session, target, allowed={"tap_key"})` using a `Window` chosen by the host and a nonempty subset of operations. Only export the first two methods to a planner.

| Method or property | Behavior |
|---|---|
| `describe()` | Returns JSON-compatible `view`, `desktop`, `rect`, `allowed`. Replaces an older view. No titles, process names, PIDs or pixels. |
| `propose(*, view, action)` | One pending proposal at most. Returns `status` and projected `point`. No dispatch. |
| `pending` | Original host-side proposal or None. An expired item may remain visible until denied or cancelled. |
| `decide(proposal, *, approved, expected_context=None)` | Trusted host only. Requires the exact pending object and a Python boolean from a separate human decision. False discards it. True approves and executes once. |
| `cancel()` | Revoke the session and clear outstanding work. Use on host disconnect, timeout or loss of trust. |

A new process, moved window or changed PID requires host reselection. Use `examples/agent_loop.py` for provider-neutral JSON and `examples/host_review.py` for deny-by-default console interaction in simulation.

### OpenAI Responses computer calls

The optional input format follows the [structured computer actions](https://developers.openai.com/api/docs/guides/tools-computer-use) in a completed `computer_call` item. Import `ComputerTurn` from `pulso_sdk.computer_use`. Construct `turn = ComputerTurn(broker, frame_size=(width, height))` **before inference**. Keep the object with its original request. Pass `turn.stage(item_bytes)` the original UTF-8 JSON bytes of one item, at most 65,536 bytes. Never retry on a fresh turn with the old response. Validate request correlation and the entire response envelope yourself. Do not split batches or strip safety checks to make an item fit.

The input requires exactly `id`, `call_id`, `type`, `status`, `pending_safety_checks` and `actions`. Pending checks, batches, the older singular action field, modifiers and arbitrary typing are rejected. A single unmodified left click, move or supported navigation key can become a proposal. Use a full, unscaled virtual-desktop image whose top left is pixel (0, 0) in the image. Dimensions are checked. The host must verify origin, scale and freshness independently. Inexact grid conversions fail. Every staging attempt consumes the turn. Keep host approval separate and honor provider safety decisions independently. The adapter neither captures nor uploads images.

`examples/computer_use.py` generates fixtures with `openai==3.76.1`. The core adapter uses only the standard library. Model-specific deserialization can discard duplicate keys or coerce numbers. Validate original input before such transformations.

### Anthropic Messages

Use Pulso's anthropic_computer_use.AnthropicGate with a dedicated session and
a mandatory application-state reader. It accepts one original, complete direct
computer_toolset_20260801 response for a plain left click or movement. See
docs/ANTHROPIC_INTEGRATION.md and examples/anthropic_computer_use.py in the
source kit for policy, correlation, verification and the offline example.
Never attach a driver that can also execute these actions.

### Embedded MCP Python v2 server

With `mcp==2.4.1` installed, `pulso_sdk.mcp.create_server(broker)` returns an official Python SDK server. In a trusted host use `async with Client(create_server(broker)) as client`. Start a dedicated server, broker and session for each in-process client lifetime. The server exposes only `pulso_observe` and `pulso_propose`. The host reviews `broker.pending` through its own channel. Server lifespan exit cancels outstanding work. Client calls and server handlers share a process, so keep untrusted code outside it. The surrounding host owns authentication, frame limits and disconnect handling for other transports. Never mount this single-broker instance as a shared HTTP service.

Run `examples/mcp_qt.py` with `PySide6-Essentials==6.12.1` and the MCP package for a scripted demonstration on one offscreen checkable button. Qt receives test events on its own thread. Real desktop authority is outside this fixture.

### MCP stdio

Start `python -m pulso_sdk mcp` in a client using the SDK environment. A typical local launch entry is

```json
{"mcpServers":{"pulso":{"command":"python","args":["-m","pulso_sdk","mcp"]}}}
```

Use the absolute interpreter path in shared environments. The CLI only previews synthetic proposals and discards each one. The [MCP 2025-11-25 lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) is supported over newline-delimited UTF-8 stdio with a 65,536-byte frame limit including LF. Supported methods are initialize, notifications/initialized, ping, tools/list and tools/call. No HTTP listener or external client credentials are needed. Modern clients need legacy negotiation support.

1. Call `pulso_observe` with `{}`.
2. Pass the returned view in `pulso_propose` with `{"view":"…","action":{"op":"tap_key","key":"tab"}}`.
3. Inspect the JSON in the text content. The CLI returns `preview_only`. Tool rejection has `isError=true`. There is no approval RPC.

To test with the official Python client in a separate environment, install the SDK and `python -m pip install mcp==2.4.1`, then run `python -I examples/mcp_client.py` from the source root. For an embedded integration use `pulso_sdk.mcp.ToolServer(broker, preview=False).serve(binary_input, binary_output)`. Use one server per client. The host reads `broker.pending` on a separate control surface. In this mode the tool returns `pending` and the host owns expiry and decisions. EOF revokes outstanding work. `handle(decoded_message)` processes a single JSON-RPC object for hosts which enforce their own framing and lifecycle. Keep the host decision channel separate from the client.

### Simulator and custom transports

`Simulator()` exposes synthetic `windows`, `desktop`, `epoch`, `tick_ms`, `actions` and `points`. Use `foreground(hwnd)` to change focus, `takeover()` to increment the input generation, or advance `tick_ms` to test core expiry. For deterministic host time inject a test clock. IDs remain random. Only mutate fixture data while the simulator is idle. Its trace grows with the number of actions. It does not emulate applications, DPI, occlusion, device events or pixel capture.

`Transport` is a trusted structural protocol with `call(payload, timeout=None) -> dict`, `cancel()` and `close()`. Calls use seconds. Implementations must bound IO, honor cancellation and enforce target and expiry independently. See `pulso_sdk/simulator.py`. Do not give an agent access to these methods.

### Context continuity

If the host can read application state independently, supply a bounded, non-reentrant
`context_reader` to `SafeSession`. Return 1–4096 immutable bytes encoding the
document, control identity, scale and revision relevant to the proposed action.
Read through a trusted channel. Never derive authority from page text, a model
summary, an acknowledgement or a screenshot alone. Every inventory samples this
state. A change or failed read invalidates outstanding work, even with the same window.
Pass a distinct `expected_context` to `execute` or the broker's `decide` to
require an exact post-action readback. A mismatch or read failure after dispatch
raises `OutcomeUnknown`. A host that omits this option only gets a transport
acknowledgement. Keep reads fast and time-bounded. They run under the dispatch
lock. Cancellation can revoke during a read. The final check and the effect are
separate operations, so an intervening change can still misdirect input.

Each inventory read can invalidate all older views, proposals and approvals. A changed foreground identity, executable name, geometry, desktop, epoch, restart count, a backwards core tick or a failed inventory breaks continuity. Restoring the old geometry cannot restore the old approval. Obtain a new observation. A transient change between reads may go undetected. In particular, a matching window can contain a different document or UI control.

A physical Escape event advances the SDK input epoch even on the first key press. This depends on a functioning Windows hook.

### Failure handling

During stop delivery the host rejects new observations and grants until **all** overlapping stop calls return. Any failed delivery disables new work for the rest of that session, even if a later stop succeeds. Close and replace both session and transport. A returned stop call cannot prove that an in-flight effect was prevented.

| Exception | Host response |
|---|---|
| `ApprovalError` | This call did not dispatch. Drop stale state. Re-observe only when the user still wants the action. |
| `CoreError` | Read, protocol or stop failure. Re-establish a trusted session. Stop failure cannot guarantee cancellation of in-flight input. |
| `OutcomeUnknown` | Dispatch may have happened. Stop the workflow, inspect the application, then obtain fresh consent if appropriate. Never blindly retry. |

### Native Windows host

This standalone package does not supply a Windows executor. Use the simulator for evaluation. Only use SafeSession.from_native with an absolute path to an independently verified matching SDK v2 executable. Older binaries can ignore the mode flag and start their legacy capture loop. A v2 client rejects uncorrelated replies, but cannot control what an arbitrary executable does at startup.

Native v2 installs physical-input hooks and queries foreground identity. It does not start the capture stream. Provide a trusted approval surface on another device or control channel that does not move focus or generate input on the target desktop. Console approval on that desktop can invalidate the proposal. A built-in physical approval UI is outside this release. Use a disposable, unprivileged Windows session with synthetic content only. Follow the security policy supplied with the kit.

### Compatibility

The package follows semantic versioning with PEP 440 prerelease spelling. Pin the exact alpha. Minor versions may break protocols before 1.0. The v1 client cannot provide the new binding guarantees. The standalone SDK is distributed under the [MIT license](https://github.com/JulianoSDev/pulso-desktop-sdk/blob/v0.2.0a5/LICENSE).
