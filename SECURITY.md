# Security policy for the Pulso Desktop SDK

Report issues in 0.2.0a4 or 0.2.0a5. Earlier versions are unsupported. Keep evaluation inside the simulator or an isolated
test fixture. Never use an active desktop, personal account or production credential.
A Python library cannot isolate a hostile host. Any code with access to the transport
can bypass the approval API. Restrict the planner to observations and proposals.

A trusted host must authenticate the person, present the exact target, action,
expiry and consequences on an independent surface, and require fresh consent.
Only a trusted application can supply reliable postconditions. A click can still
land after focus, content or permissions change. Cancellation cannot undo delivery.
On interruption, readback mismatch or a lost reply, stop and inspect the target
independently. Do not retry. See the [host contract](docs/SDK.md).

## Report privately

Use [GitHub private vulnerability reporting](https://github.com/JulianoSDev/pulso-desktop-sdk/security/advisories/new).
If unavailable, withhold sensitive details until the private channel is restored.
There is no guaranteed response time.

Include the version and archive hash, OS, Python version, exact synthetic steps,
expected and observed state, and whether a stop was in flight. Omit tokens, live
request identifiers, screenshots, device names, application data and user paths.
Keep reproduction material and reports out of public issues.
