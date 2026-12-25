# Review a Claude computer action in a Python host

The [offline example](../examples/anthropic_computer_use.py) exercises the official
Messages request serializer and response types with an in-memory HTTP peer and
a synthetic grayscale image. No socket, model inference, OS input or credential
is needed. Run from an extracted kit after installing the local wheel in a fresh
Python 3.12 environment.

```sh
python -m pip install anthropic==2.25.0 httpx2==2.18.2
python -I examples/anthropic_computer_use.py
```

Expect a denial with the box off, verified selection with the box on, then a
rejected replay. Scripted decisions are confined to this fixture. The SDK imports
neither optional package. The example uses the official driver for declaration
only, disables 15 members and gives it a deny-all confirmation callback. No
driver method can execute an action.

| Interface | Tested subset | Refuse or stop |
|---|---|---|
| [Messages API](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool) 2026-10-21 | One complete non-streamed assistant message, pinned model, stop reason `tool_use`, exactly one direct member of `computer_toolset_20260801` | Any second block, including prose, thinking, screenshots and batches. Refusals, non-null stop details, unexpected metadata, older `computer` actions and streaming fragments fail closed |
| [Python SDK](https://platform.claude.com/docs/en/agents-and-tools/tool-use/browser-use-sdk) 2.25.0 | `toolset_name=computer` and `left_click` or `mouse_move` with one explicit integer coordinate pair | Implicit cursor, modifiers, keyboard, scrolling, zoom, aliases, other tools and unknown fields |
| Pixel space | Entire unchanged virtual desktop, 1 image pixel per physical pixel. Map through the 0–1000 grid and round-trip exactly, then add the desktop origin | Reject crops, scaling, unrepresentable pixels and points outside the pinned window. Host must establish frame provenance, scale and alignment |

## Host contract

1. Dedicate a session and gate to one host loop. Pin target, model and minimal
   operations. Supply a fast, trusted `context_reader` over application state,
   including the intended control, revision, display transform and result.
   Define the expected transition from the user task, independently of model output.
2. Call `begin` before capture and inference. Capture the matching full frame in
   an isolated environment. Keep the original Turn object in the request's
   callback. Use a non-streaming manual Messages loop, no automatic execution,
   no retries, no speculative start. Disable parallel tool use. Never register
   a second input path. Do not share a gate or expose it, the broker, native
   client, review channel or application reader to the model.
3. Pass the unmodified HTTP response body (at most 65,536 bytes) and the actual
   response request ID from that same callback to `stage`. Preserve all provider
   protections and any host confirmation requirements. `safety_clear` requires
   a separate explicit policy decision. On warnings, refusal, missing information
   or any unresolved signal, stop. Never extract a block, reserialize parsed
   objects or strip other blocks to force acceptance. Tool output, images and
   model text are untrusted. No classifier or prompt-injection detector is provided.
4. Show the exact Review on a trusted independent surface. Include request,
   message and tool IDs, application intent, window identity, action, point,
   expected transition and expiry. Only pass a genuine human decision on this
   object to `decide`. Approval requires distinct expected bytes. If the application
   cannot support an independent check, do not dispatch through this adapter.
   A denial or checked success returns a `tool_result` with the original tool ID
   and family. Unsupported or unsafe turns stop the entire loop without results.
5. From a separate host control path call `cancel` on withdrawal, timeout or
   disconnect. Observations expire from before inference (default 10 seconds,
   maximum 30). Expiry is checked on use. Never renew a pending proposal.
   On `OutcomeUnknown`, including lost delivery acknowledgement, failed readback
   or interruption during delivery, the gate halts. Inspect the application and
   close the session. Never resubmit. A failed stop also requires replacement.

The service does not echo a Pulso nonce. Correlation relies on trusted host
routing, exact Turn and Review object identity, and rejection of previously
seen request, message and tool IDs within the gate. Storage stops at 4,096
identifiers without eviction. A new process cannot detect historical IDs.
Never reuse cached responses. A dishonest host can replace bytes, lie about
safety or consent, misroute a never-seen response, or bypass the gate entirely.

Valid provider responses with extra fields, surrounding prose or usage details
outside the pinned subset can be rejected. A model may frequently return these.
Live acceptance frequency is unknown. An unchanged witness can hide semantic
changes. A final-check race, dishonest readback or another actor producing the
same state can defeat verification. No atomic execution, attribution, sandbox,
physical approval or general Computer Use compatibility claim is made.
