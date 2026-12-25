# Verify a desktop proposal with MCP and Qt

Use the [optional installation steps](../README.md) on Windows with Python 3.12.
Run **python -I examples/mcp_qt.py** from the checkout. Do not enable Python
optimization, which removes assertions. The example uses the offscreen Qt plugin.

The [host](../examples/mcp_qt.py) opens a dedicated MCP client and server.
Only observation and proposal are exposed. The planner submits the center
of a simulated 200 × 100 target. The trusted harness owns all decisions.
A real QPushButton receives a QTest event only after simulator checks.
The host reads the label, checked state and clicked signal count separately.

| Step | Expected button state | Signals so far |
|---|---|---|
| Rename after proposal | Off, stale approval rejected | 0 |
| Deny a fresh proposal | Off | 0 |
| Approve | On | 1 |
| Cancel | On | 1 |
| Approve a new proposal | Off | 2 |
| Disconnect with a pending proposal | Off, orphan rejected | 2 |

To adapt this pattern, replace the witness with a bounded trusted read of the
actual control identity, document revision and value. Compute the expected result
from the user's intent. Keep the human decision separate from tool calls. Wire
connection loss to host cancellation and inspect uncertain results before resuming.
The example tests server lifetime exit, not arbitrary network disconnections.
