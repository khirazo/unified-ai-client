# Source Provenance

This document records the source history and design references relevant to the current ACP implementation.

[日本語版](source-provenance.ja.md)

## ACPBox

Unified AI Client continues the development history of ACPBox and `llm-via-acp`. The gateway implementation was removed from this repository, but ACP functionality remains. In particular, the Windows ACP child-process helper in `src/unified_ai_client/providers/_windows_job_child.py` was adapted from the corresponding ACPBox implementation. The ACP tool-call handling also carries forward adapted work from the repository's ACP-era tool bridge.

The retained ACPBox-derived portions are distributed under the MIT License. The root `LICENSE` preserves the original ACPBox copyright notice and includes the copyright notice for Unified AI Client-specific additions by `khirazo`.

## Hermes Agent

ACPBox surfaced tool activity reported by the ACP agent through ACP updates, including `tool_call` updates. It did not support calls to client-defined tools that the HTTP client would execute. The prompt-mediated client-tool bridge was added later in the `llm-via-acp` history, and Unified AI Client carries this client-tool capability forward. The prompt-based approach was informed by the ACP integration in [Hermes Agent at revision `90f5ed2c426c6eb41f8975d243e4f697033ee760`](https://github.com/NousResearch/hermes-agent/tree/90f5ed2c426c6eb41f8975d243e4f697033ee760), especially `agent/acp_openai_bridge.py` and `agent/acp_client.py`. This was a design reference. No Hermes Agent source code was imported into this repository.

## History

- `a792b3a` in the `llm-via-acp` history added the experimental client-tool bridge and created `acpbox/tool_bridge.py` and `acpbox/tool_schema.py`. Its README and API mapping describe client-defined functions for the HTTP client separately from agent-native ACP tools.
- `fb202ac` later enabled client tools by default and clarified that the ACP agent should use client-provided tools where available.
- `02db6c7` recorded that the bridge design was informed by Hermes Agent's prompt-based tool conversion, naming `agent/acp_openai_bridge.py` and `agent/acp_client.py` at the pinned Hermes revision.
- `21ca50d` began the Unified AI Client library implementation; `06505a0` added ACP application-tool-call support to the library.
- `dda56cf` removed the deprecated gateway implementation while retaining ACP functionality.

This is a provenance record for the ACP implementation, not a complete license audit of every dependency or historical file.
