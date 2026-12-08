"""Tests for POST /v1/responses, DELETE /v1/responses/{id}, GET /v1/responses/{id}."""

import pytest


def test_responses_sends_tool_policy_and_keeps_user_input(client, monkeypatch):
    seen = []

    async def run(prompt_blocks, **kwargs):
        seen.append(prompt_blocks[0].text)
        return "Reply", "end_turn", []

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/responses", json={"model": "my-agent", "input": "Translate this"})
    assert response.status_code == 200
    assert "Do not use your own tools" in seen[0]
    assert seen[0].endswith("Translate this")



def test_create_response_ok(client):
    """POST /v1/responses with model and input returns response with id and chat_id."""
    r = client.post(
        "/v1/responses",
        json={
            "model": "my-agent",
            "input": "Hello",
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["object"] == "response"
    assert data["model"] == "my-agent"
    assert data["id"].startswith("resp_")
    assert data["chat_id"] is not None
    assert len(data["output"]) == 1
    assert data["output"][0]["content"][0]["text"] == "Reply"


def test_create_response_with_chat_id(client):
    """POST /v1/responses with chat_id returns same chat_id."""
    r = client.post(
        "/v1/responses",
        json={
            "model": "my-agent",
            "input": "Hi",
            "chat_id": "session-123",
        },
    )
    assert r.status_code == 200
    assert r.json()["chat_id"] == "session-123"


def test_create_response_empty_input(client):
    """POST /v1/responses with empty input returns 400."""
    r = client.post(
        "/v1/responses",
        json={
            "model": "my-agent",
            "input": [],
        },
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_input"


def test_delete_response_ok(client):
    """DELETE /v1/responses/{id} after creating one returns 200 and deleted body."""
    create_r = client.post("/v1/responses", json={"model": "m", "input": "hi"})
    assert create_r.status_code == 200
    response_id = create_r.json()["id"]

    r = client.delete(f"/v1/responses/{response_id}")
    assert r.status_code == 200
    assert r.json()["id"] == response_id
    assert r.json()["deleted"] is True


def test_delete_response_not_found(client):
    """DELETE /v1/responses/{id} for unknown id returns 404."""
    r = client.delete("/v1/responses/resp_nonexistent")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_get_response_not_implemented(client):
    """GET /v1/responses/{id} returns 501."""
    r = client.get("/v1/responses/resp_any")
    assert r.status_code == 501
    assert "not implemented" in r.json()["error"]["message"].lower() or "not stored" in r.json()["error"]["message"].lower()
def test_responses_passes_model_and_reasoning_effort(client, monkeypatch):
    """Responses reasoning effort selects the agent's advertised thought level."""
    seen = {}

    async def run(**kwargs):
        seen.update(kwargs)
        return ("ok", "end_turn", [])

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/responses", json={"model": "model-a", "input": "hello",
                                                  "reasoning": {"effort": "high"}})
    assert response.status_code == 200
    assert seen["model_id"] == "model-a"
    assert seen["effort"] == "high"


def test_responses_rejects_legacy_metadata_model(client):
    """The legacy prompt hint cannot contradict the selected OpenAI model."""
    response = client.post("/v1/responses", json={"model": "model-a", "metadata": {"model": "other"},
                                                  "input": "hello"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"


@pytest.mark.parametrize("part", [
    {"type": "input_image", "image_url": "https://example.invalid/image.png"},
    {"type": "input_audio", "data": "ignored"},
    {"type": "input_text"},
])
def test_responses_reject_non_text_content_parts(client, monkeypatch, part):
    """The text-only responses contract rejects unsupported parts before prompting."""
    called = False

    async def run(**kwargs):
        nonlocal called
        called = True
        return ("unexpected", "end_turn", [])

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/responses", json={
        "model": "model-a",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "hello"}, part]}],
    })

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert not called


@pytest.mark.parametrize("parameters", [
    {"instructions": "Do this"},
    {"max_output_tokens": 12},
    {"tools": []},
])
def test_responses_reject_unsupported_parameters(client, monkeypatch, parameters):
    """Unsupported Responses parameters fail instead of being silently ignored."""
    called = False

    async def run(**kwargs):
        nonlocal called
        called = True
        return ("unexpected", "end_turn", [])

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/responses", json={"model": "model-a", "input": "hello", **parameters})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert not called
