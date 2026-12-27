# Changelog

## 0.3.0a1 · Unreleased (branch `codex/v0.3.0a1-execution-brain`)

- **Deterministic Execution Brain (`pulso_sdk.agent`):** added zero-dependency
  6-phase `ExecutionLoop` (`OBSERVE -> PLAN -> GUARD -> ACT -> VERIFY -> RECOVER`),
  `RC28Guard`, `SessionExecutor`, `ExecutionTrace` (deterministic JSONL replay +
  summary telemetry), immutable `WorldState`, explicit state-hash stall detection,
  and circuit breakers (`max_steps`, `max_consecutive_failures`, `max_wall_time_s`).
  Uncertain dispatch outcomes (`OutcomeUnknown`) halt fail-closed with zero auto-retry.
- **CLI `agent-demo`:** added `python -I -m pulso_sdk agent-demo [--jsonl]`
  demonstrating a 4-step offline workflow with controlled focus-drift and silent
  postcondition fault injection, autonomous recovery, and zero unauthorized actions.
  `python -I -m pulso_sdk demo` remains 100% backward compatible.
- **Claude Computer Use Planner Integration:** added `examples/claude_agent_loop.py`
  and `tests/test_claude_agent_loop.py` integrating `computer_toolset_20260801`
  validation with `ExecutionLoop` offline (`live_inference=NOT_TESTED`).
- **Adversarial & Recovery Harness:** added `benchmarks/v7_agent_eval.py` and
  `benchmarks/v7_cases.json` comparing Naive Unguarded (Arm A), RC28 Fail-Stop
  (Arm B), and RC28 + `ExecutionLoop` (Arm C) with paired alternating-order
  block-bootstrap latency measurement.

## 0.2.0a5 · 2026-12-25

Published to [PyPI](https://pypi.org/project/pulso-desktop-sdk/) via GitHub Actions
Trusted Publishing (OIDC) with build attestations. Corrected the packaged MIT
review status, added repository/issue/guide metadata links, an
[MCP disconnect example](docs/MCP_DISCONNECT.md), and the gated PyPI workflow.
The a4 tag and assets remain unchanged.

## 0.2.0a4 · 2026-12-25

First public alpha. Includes one-use proposals, host decisions, revocation,
optional context checks and a portable simulator. Offline examples cover a
narrow Anthropic Messages subset, OpenAI Responses and MCP. The Qt example
also rejects a renamed target and verifies the signal count and widget state.

The wheel and sdist retain the exact reviewed RC28 bytes. The final sentence
of the frozen [API reference](docs/SDK.md) records the pre-release review status.
The owner has since approved this standalone release under [MIT](LICENSE).
This notice supersedes that sentence. Distribution is via GitHub Releases.
See the [component notices](THIRD_PARTY.md).
