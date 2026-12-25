# Revoke a pending review when a client leaves

A tool requests a save in document A. The host can deny it, revoke it on
disconnect or allow it once. The test asks SQLite which document changed.
No desktop, listener, model key or personal data is needed.

## Run on CPython 3.12

Use the [wheel installation](../README.md#install-in-a-fresh-environment)
in a new environment. From a matching source checkout, with that environment
active, run the following commands. Only installation uses the network.

~~~sh
python -m pip install --only-binary=:all: --require-hashes -r requirements-mcp.txt
python -m pip check
python -I examples/mcp_disconnect.py
~~~

The lock includes MCP and mcp-types 2.4.1. Keep assertions enabled.
Each result includes save counts for A and B and the number of dispatched
actions. Every case must reject a second decision on the same proposal.

| Case | Host result | A, B | Dispatches |
|---|---|---|---|
| default JSON | denied by fixture after disconnect queued | 0, 0 | 0 |
| disconnect with opt-in | revoked before approval | 0, 0 | 0 |
| normal | verified | 1, 0 | 1 |
| misdirected with positive reply | unknown | 0, 1 | 1 |
| lost acknowledgement after commit | unknown | 1, 0 | 1 |

## Adapt the example

1. Read [the standalone program](../examples/mcp_disconnect.py). It sends a
   modern 2026-07-28 tools/call POST into the official MCPServer ASGI app.
   A queue supplies the request and an ASGI http.disconnect event. There
   is one request and one dedicated broker per case. In production isolate
   clients, authenticate them and bind each decision to its exact request.
2. Set `json_response=True, json_cancel_on_disconnect=True` on
   `streamable_http_app`. [Upstream #4094](https://github.com/modelcontextprotocol/python-sdk/pull/4094)
   made JSON cancellation opt-in. Default JSON can keep running. Modern
   SSE already cancels. Legacy transports and the SDK's stdio preview are
   separate. Check whether your server and proxy actually deliver disconnects.
3. Keep approval in a trusted host. Replace the scripted event with a human
   review of the exact proposal. Catch cancellation while waiting, call
   `host.cancel()` and re-raise. Revoke separately on user withdrawal.
   A cooperative cancellation cannot interrupt synchronous dispatch or undo
   a committed action. Do not share a broker across unrelated requests.
4. Use a read-only application connection for `context_reader`. Compare with
   an independently chosen `expected_context` after dispatch. A mismatched
   state or lost acknowledgement yields `OutcomeUnknown`. Pause, inspect
   both documents and ask for a fresh decision. Never automatically retry.

## Threat model and troubleshooting

Treat the planner and transport acknowledgement as untrusted. Trust the
host, its decision channel and the separate application reader. A compromised
host, unobserved effects and changes between checks remain possible. One-use
handles do not deduplicate a new network request or survive process restart.
See [capabilities](COMPATIBILITY.md) and [security](../SECURITY.md).

- **Import error or unexpected keyword** — check `python -I -m pip show mcp pulso-desktop-sdk`.
  Use the same interpreter for install and execution. Start a clean environment
  if another project constrains MCP. Keep the tutorial lock separate.
- **Expired approval** — rerun the simulator and review within the deadline.
  Never extend an old grant.
- **Timeout or unexpected readback** — check the protocol version and event
  delivery, then inspect the application separately. A successful HTTP status
  cannot verify an effect.
- **Release unavailable** — use the source quickstart or rebuild following the
  [README](../README.md). For registry installs only after publication, use
  `python -m pip install --pre pulso-desktop-sdk` and verify the selected version.
