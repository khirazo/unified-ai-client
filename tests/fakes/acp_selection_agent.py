"""Fake ACP agent with model, mode, and effort selectors."""

import json
import os
import sys

session_id = "selection-session"
mode_selector = {
    "type": "select",
    "id": "mode",
    "name": "Mode",
    "category": "mode",
    "currentValue": "code",
    "options": [{"value": "code", "name": "Code"}, {"value": "ask", "name": "Ask"}],
}
model_selector = {
    "type": "select",
    "id": "model",
    "name": "Model",
    "category": "model",
    "currentValue": "model-a",
    "options": [{"value": "model-a", "name": "Model A"}, {"value": "model-b", "name": "Model B"}],
}
options = [
    *([] if os.environ.get("FAKE_ACP_LEGACY_MODE") == "1" else [mode_selector]),
    model_selector,
    {
        "type": "select",
        "id": "effort",
        "name": "Effort",
        "category": "thought_level",
        "description": "Controls reasoning depth",
        "currentValue": "low",
        "options": [
            {"value": "low", "name": "Low"},
            {"value": "high", "name": "High", "description": "Detailed reasoning"},
        ],
    },
]
if os.environ.get("FAKE_ACP_EMPTY_UNKNOWN_CATEGORY") == "1":
    options.append(
        {
            "type": "select",
            "id": "custom-config-id",
            "name": "Custom",
            "category": "custom_category",
            "currentValue": "custom-current",
            "options": [],
        }
    )
    options.append(
        {
            "type": "select",
            "id": "grouped-config-id",
            "name": "Grouped",
            "category": "grouped_category",
            "currentValue": "grouped-value",
            "options": [
                {
                    "group": "group-id",
                    "name": "Group name",
                    "options": [{"value": "grouped-value", "name": "Grouped value"}],
                }
            ],
        }
    )
trace_path = os.environ["FAKE_ACP_TRACE"]


def send(message: dict[str, object]) -> None:
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    with open(trace_path, "a", encoding="utf-8") as trace_file:
        trace_file.write(json.dumps(request) + "\n")
    method = request.get("method")
    params = request.get("params", {})
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        result = {"sessionId": session_id, "configOptions": options}
        if os.environ.get("FAKE_ACP_LEGACY_MODE") == "1":
            result["modes"] = {
                "currentModeId": "code",
                "availableModes": [{"id": "code", "name": "Code"}, {"id": "ask", "name": "Ask"}],
            }
        send({"jsonrpc": "2.0", "id": request["id"], "result": result})
    elif method == "session/set_mode":
        if os.environ.get("FAKE_ACP_DYNAMIC_MODEL") == "1":
            mode_selector["currentValue"] = params["modeId"]
            model_selector["currentValue"] = "ask-model"
            model_selector["options"] = [{"value": "ask-model", "name": "Ask model"}]
            send({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {"sessionUpdate": "config_option_update", "configOptions": options},
                },
            })
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "current_mode_update", "currentModeId": params["modeId"]}}})
        send({"jsonrpc": "2.0", "id": request["id"], "result": {}})
    elif method == "session/set_config_option":
        if params["configId"] == "mode" and os.environ.get("FAKE_ACP_DYNAMIC_MODEL") == "1":
            mode_selector["currentValue"] = params["value"]
            model_selector["currentValue"] = "ask-model"
            model_selector["options"] = [{"value": "ask-model", "name": "Ask model"}]
        if params["value"] != os.environ.get("FAKE_ACP_IGNORE_CONFIG_VALUE"):
            for option in options:
                if option["id"] == params["configId"]:
                    option["currentValue"] = params["value"]
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"configOptions": options}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "selected"}}}})
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"stopReason": "end_turn"}})
    else:
        send({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Method not found"}})
