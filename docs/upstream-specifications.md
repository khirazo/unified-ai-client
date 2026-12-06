# Upstream specification references

LLM via ACP does not vendor upstream specification repositories. The previous `docs/agent-client-protocol` and `docs/openai-openapi` entries were Gitlinks without a `.gitmodules` definition, so a fresh clone could not reproduce their contents.

Use the canonical sources below when validating behavior or updating this gateway's API mapping. The fixed references record the revisions that the removed Gitlinks pointed to.

| Specification | Canonical source | Fixed reference |
| --- | --- | --- |
| Agent Client Protocol | <https://github.com/agentclientprotocol/agent-client-protocol> | `68f5d07fbb77c09776c85e0c2ee2629a7ca0a095` |
| OpenAI OpenAPI | <https://github.com/openai/openai-openapi> | `498c71ddf6f1c45b983f972ccabca795da211a3e` |

## Updating a reference

1. Review the desired upstream revision in a separate temporary checkout; do not add an upstream checkout to this repository.
2. Validate any affected gateway behavior with deterministic tests before changing code or public API documentation.
3. Update the fixed reference in this file, documentation that describes the changed contract, and tests in the same pull request.
4. Record compatibility limits when an upstream change requires a real agent, platform-specific environment, or credentialed validation that cannot run in CI.
