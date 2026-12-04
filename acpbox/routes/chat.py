"""OpenAI /v1/chat/completions via per-worker ACP runner."""

import asyncio
import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from acp import text_block

from acpbox.acp_stdio import AcpStdioError
from acpbox.errors import openai_error_body
from acpbox.mapping import (
    acp_aggregated_text_to_chat_completion,
    acp_stop_reason_to_openai_finish,
    chat_completion_chunk_sse_dict,
    openai_messages_to_acp_prompt_blocks,
)
from acpbox.schemas import CreateChatCompletionRequest
from acpbox.schemas import ChatCompletionToolChoiceMessage
from acpbox.tool_bridge import build_tool_prompt, parse_tool_call, validate_tool_definitions

router = APIRouter(prefix="/v1/chat/completions", tags=["Chat"])


def _sse_data(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@router.post("")
async def create_chat_completion(
    body: CreateChatCompletionRequest,
    request: Request,
):
    """POST /v1/chat/completions: use per-worker ACP runner, session/prompt, return chat completion or SSE stream."""
    unsupported_tool_fields = body.model_fields_set & {"tools", "tool_choice", "parallel_tool_calls", "stream_options"}
    has_tool_history = any(
        message.role == "tool" or message.model_fields_set & {"tool_calls", "tool_call_id"}
        for message in body.messages
    )
    tool_request = bool(unsupported_tool_fields or has_tool_history)
    if tool_request and not request.app.state.config.gateway.client_tools:
        raise HTTPException(status_code=400, detail=openai_error_body("Client tools are not supported", "invalid_input"))
    if tool_request:
        if body.stream_options is not None and (
            not body.stream or set(body.stream_options) - {"include_usage"}
            or not isinstance(body.stream_options.get("include_usage", False), bool)
        ):
            raise HTTPException(status_code=400, detail=openai_error_body("Invalid stream options", "invalid_input"))
        if body.tool_choice not in (None, "auto", "none") or body.parallel_tool_calls not in (None, False):
            raise HTTPException(status_code=400, detail=openai_error_body("Unsupported tool selection", "invalid_input"))
        if body.metadata and "model" in body.metadata:
            raise HTTPException(status_code=400, detail=openai_error_body("metadata.model is not supported", "invalid_input"))
        if any(getattr(body, name) is not None for name in ("max_tokens", "temperature", "top_p")):
            raise HTTPException(status_code=400, detail=openai_error_body("Unsupported parameter", "invalid_input"))
        try:
            tools = body.tools if body.tools is not None else []
            schemas = validate_tool_definitions(tools) if tools else {}
            active_tools = tools if body.tool_choice != "none" else []
            prompt = build_tool_prompt([m.model_dump(exclude_unset=True) for m in body.messages], active_tools)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=openai_error_body("Invalid tool request", "invalid_input")) from e
        if body.stream:
            result = await _tool_completion_until_disconnect(request, body, prompt, schemas if active_tools else {})
        else:
            result = await _tool_completion(request, body, prompt, schemas if active_tools else {})
        if body.stream:
            return _tool_sse_response(result, body)
        return result
    if body.metadata and "model" in body.metadata:
        raise HTTPException(status_code=400, detail=openai_error_body("metadata.model is not supported", "invalid_input"))
    unsupported_parameters = [
        name for name in ("max_tokens", "temperature", "top_p") if getattr(body, name) is not None
    ]
    if unsupported_parameters:
        names = ", ".join(unsupported_parameters)
        raise HTTPException(
            status_code=400,
            detail=openai_error_body(f"Unsupported parameter(s): {names}", "invalid_input"),
        )
    try:
        prompt_blocks = openai_messages_to_acp_prompt_blocks(
            [m.model_dump() for m in body.messages],
            metadata=body.metadata,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=openai_error_body(str(e), "invalid_input")) from e
    if not prompt_blocks:
        raise HTTPException(
            status_code=400,
            detail=openai_error_body("messages cannot be empty", "invalid_input"),
        )
    runner = request.app.state.runner

    if body.stream:
        return await _chat_completion_stream(
            runner=runner,
            body=body,
            prompt_blocks=prompt_blocks,
        )

    try:
        text, stop_reason, acp_updates = await runner.run_turn(
            prompt_blocks=prompt_blocks,
            model_id=body.model,
            effort=body.reasoning_effort,
        )
    except AcpStdioError as e:
        raise HTTPException(
            status_code=400 if e.code in ("invalid_model", "invalid_effort") else 503,
            detail=openai_error_body(str(e), e.code),
        ) from e
    return acp_aggregated_text_to_chat_completion(
        text,
        body.model,
        finish_reason=stop_reason,
        acp_raw=acp_updates,
    )


async def _tool_completion(request: Request, body: CreateChatCompletionRequest, prompt: str, schemas: dict):
    text_parts: list[str] = []
    updates: list[dict] = []
    size = 0
    stop_reason: str | None = None
    stream = request.app.state.runner.run_turn_stream(
        prompt_blocks=[text_block(prompt)], model_id=body.model, effort=body.reasoning_effort,
    )
    try:
        async for kind, payload in stream:
            if kind == "text":
                size += len(payload.encode("utf-8"))
                if size > 256 * 1024:
                    raise ValueError("Invalid tool response")
                text_parts.append(payload)
            elif kind == "session":
                updates.append(payload)
            elif kind == "done":
                stop_reason = payload
    except AcpStdioError as e:
        raise HTTPException(status_code=400 if e.code in ("invalid_model", "invalid_effort") else 503,
                            detail=openai_error_body(str(e), e.code)) from e
    except ValueError as e:
        raise HTTPException(status_code=502, detail=openai_error_body("Invalid tool response", "tool_bridge_invalid_response")) from e
    finally:
        await stream.aclose()
    if stop_reason != "end_turn":
        raise HTTPException(status_code=502, detail=openai_error_body("Incomplete agent response", "tool_bridge_invalid_response"))
    text = "".join(text_parts)
    try:
        call = parse_tool_call(text, schemas) if schemas else None
    except ValueError as e:
        raise HTTPException(status_code=502, detail=openai_error_body("Invalid tool response", "tool_bridge_invalid_response")) from e
    response = acp_aggregated_text_to_chat_completion(text if call is None else "", body.model, acp_raw=updates)
    if call is not None:
        name, arguments = call
        response.choices[0].message = ChatCompletionToolChoiceMessage(role="assistant", content=None, tool_calls=[{
            "id": f"call_{uuid.uuid4().hex}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
        }])
        response.choices[0].finish_reason = "tool_calls"
    return response


async def _tool_completion_until_disconnect(request: Request, body: CreateChatCompletionRequest,
                                            prompt: str, schemas: dict) -> Any:
    async def wait_disconnect() -> None:
        while (await request.receive())["type"] != "http.disconnect":
            pass

    completion = asyncio.create_task(_tool_completion(request, body, prompt, schemas))
    disconnect = asyncio.create_task(wait_disconnect())
    try:
        done, _ = await asyncio.wait((completion, disconnect), return_when=asyncio.FIRST_COMPLETED)
        if disconnect in done:
            await disconnect
            raise asyncio.CancelledError()
        return await completion
    finally:
        for task in (completion, disconnect):
            if not task.done():
                task.cancel()
        await asyncio.gather(completion, disconnect, return_exceptions=True)


def _tool_sse_response(response: Any, body: CreateChatCompletionRequest) -> StreamingResponse:
    """Emit a fully validated tool response as OpenAI-compatible chunks."""
    choice = response.choices[0]
    message = choice.message
    delta: dict[str, Any] = {"role": "assistant"}
    if choice.finish_reason == "tool_calls":
        delta["tool_calls"] = [{"index": 0, **message.tool_calls[0]}]
    else:
        delta["content"] = message.content

    async def events():
        common = {"completion_id": response.id, "created": response.created, "model": body.model}
        yield _sse_data(chat_completion_chunk_sse_dict(**common, delta=delta))
        yield _sse_data(chat_completion_chunk_sse_dict(**common, delta={}, finish_reason=choice.finish_reason))
        if body.stream_options and body.stream_options.get("include_usage"):
            yield _sse_data({"id": response.id, "object": "chat.completion.chunk", "created": response.created,
                             "model": body.model, "choices": [], "usage": response.usage.model_dump()})
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


async def _chat_completion_stream(
    *,
    runner: Any,
    body: CreateChatCompletionRequest,
    prompt_blocks: list[Any],
) -> StreamingResponse:
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())
    model = body.model

    agen = runner.run_turn_stream(
        prompt_blocks=prompt_blocks,
        model_id=body.model,
        effort=body.reasoning_effort,
    )
    aiter = agen.__aiter__()
    try:
        first_evt = await aiter.__anext__()
    except StopAsyncIteration:
        first_evt = None
    except AcpStdioError as e:
        await aiter.aclose()
        raise HTTPException(
            status_code=400 if e.code in ("invalid_model", "invalid_effort") else 503,
            detail=openai_error_body(str(e), e.code),
        ) from e
    except BaseException:
        await aiter.aclose()
        raise

    async def sse_body():
        role_sent = False
        if first_evt is None:
            yield _sse_data(
                chat_completion_chunk_sse_dict(
                    completion_id=completion_id,
                    created=created,
                    model=model,
                    delta={"role": "assistant"},
                ),
            )
            yield _sse_data(
                chat_completion_chunk_sse_dict(
                    completion_id=completion_id,
                    created=created,
                    model=model,
                    delta={},
                    finish_reason="stop",
                ),
            )
            yield "data: [DONE]\n\n"
            return

        def role_chunk() -> str:
            return _sse_data(
                chat_completion_chunk_sse_dict(
                    completion_id=completion_id,
                    created=created,
                    model=model,
                    delta={"role": "assistant"},
                ),
            )

        pending = first_evt
        while pending is not None:
            kind, payload = pending
            if kind == "session" and isinstance(payload, dict):
                yield _sse_data(
                    chat_completion_chunk_sse_dict(
                        completion_id=completion_id,
                        created=created,
                        model=model,
                        delta={},
                        acp=payload,
                    ),
                )
            elif kind == "text":
                if not role_sent:
                    yield role_chunk()
                    role_sent = True
                if payload:
                    yield _sse_data(
                        chat_completion_chunk_sse_dict(
                            completion_id=completion_id,
                            created=created,
                            model=model,
                            delta={"content": payload},
                        ),
                    )
            elif kind == "done":
                if not role_sent:
                    yield role_chunk()
                    role_sent = True
                finish = acp_stop_reason_to_openai_finish(payload)
                yield _sse_data(
                    chat_completion_chunk_sse_dict(
                        completion_id=completion_id,
                        created=created,
                        model=model,
                        delta={},
                        finish_reason=finish,
                    ),
                )
                yield "data: [DONE]\n\n"
                return
            try:
                pending = await aiter.__anext__()
            except StopAsyncIteration:
                if not role_sent:
                    yield role_chunk()
                    role_sent = True
                yield _sse_data(
                    chat_completion_chunk_sse_dict(
                        completion_id=completion_id,
                        created=created,
                        model=model,
                        delta={},
                        finish_reason="stop",
                    ),
                )
                yield "data: [DONE]\n\n"
                return

    async def closing_sse_body():
        try:
            async for chunk in sse_body():
                yield chunk
        finally:
            await aiter.aclose()

    return StreamingResponse(
        closing_sse_body(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
