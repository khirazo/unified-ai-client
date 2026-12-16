"""Common instructions for using an ACP agent as an LLM backend."""

TOOL_POLICY = (
    "The agent's execution environment and the client's workspace are separate contexts, even on the same machine. "
    "Do not infer the client's state from the agent's files. "
    "Do not use your own tools or execution environment to perform operations. "
    "Use client-provided tools when they are available and needed for the request. "
    "Do not invent tool results. If a required operation cannot be performed with available "
    "client-provided tools, explain the limitation."
)
