# Compatibility for 0.2.0a5

| Surface | CI or fixture target | Limit |
|---|---|---|
| Source, wheel and sdist | Linux CPython 3.11 and 3.13, Windows 3.12, macOS 3.14 | Simulator only |
| Anthropic 2.25.0 with httpx2 2.18.2 | [Offline Messages](ANTHROPIC_INTEGRATION.md) on Windows 3.12 | One explicit left click or move, no live inference |
| OpenAI 3.76.1 | Completed computer_call fixture on Windows 3.12 | Single unmodified left click, move or allowed navigation key. No pending safety checks or live calls |
| MCP 2.4.1 HTTP | [2026-07-28 ASGI disconnect](MCP_DISCONNECT.md), CPython 3.12 | One synthetic request per session. No proxy or network test |
| MCP 2.4.1 | stdio preview and dedicated in-process client on Windows 3.12 | Preview uses 2025-11-25 negotiation. No shared HTTP service |
| PySide6 Essentials 6.12.1 | [Offscreen Qt](MCP_QT.md) on Windows 3.12 | Widget events only |
| Physical Windows input | Experimental, external executor required | Outside this distribution and CI |

Pin the exact alpha and [optional dependencies](../requirements-integrations.txt).
Check [third-party notices](../THIRD_PARTY.md) before redistributing software.
