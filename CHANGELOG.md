# Changelog

## 0.2.0a5 · 2026-12-25

Correct the packaged MIT review status and add repository, issue and guide
links to the metadata. No runtime behavior change. The source checkout adds
an [MCP disconnect example](docs/MCP_DISCONNECT.md) and a gated PyPI workflow.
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
