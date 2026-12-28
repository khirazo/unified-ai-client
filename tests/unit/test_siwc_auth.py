"""Offline tests for SIWC authentication and credential lifecycle."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import pytest

from unified_ai_client.errors import AuthenticationError, ConfigurationError
from unified_ai_client.providers.siwc_auth import (
    Credentials,
    SIWCAuthenticator,
    _CredentialFileLock,
)


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


def credential(**changes: object) -> Credentials:
    values: dict[str, object] = {
        "client_id": "issued-client",
        "subject": "subject-1",
        "access_token": "access-secret",
        "refresh_token": "refresh-secret",
        "id_token": "id-secret",
        "expires_at": time.time() + 3600,
        "scopes": ("openid", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct"),
        "email": "user@example.test",
    }
    values.update(changes)
    return Credentials(**values)  # type: ignore[arg-type]


def make_auth(store: MemoryStore | None = None) -> SIWCAuthenticator:
    return SIWCAuthenticator(
        "example.product",
        "Example Product",
        store=store or MemoryStore(),
    )


def test_credentials_repr_redacts_tokens() -> None:
    rendered = repr(credential())
    assert "access-secret" not in rendered
    assert "refresh-secret" not in rendered
    assert "id-secret" not in rendered
    assert "subject-1" not in rendered


def test_authenticator_uses_app_specific_store_namespace() -> None:
    first = make_auth()
    second = SIWCAuthenticator("other.product", "Other Product", store=MemoryStore())

    assert first.service_name != second.service_name


@pytest.mark.skipif(os.name != "nt", reason="Windows SIWC lock directory")
def test_windows_credential_lock_uses_local_app_data(tmp_path, monkeypatch) -> None:
    app_data = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(app_data))

    lock = _CredentialFileLock("test-lock", 1.0)
    with lock:
        assert lock.path == app_data / "unified-ai-client" / "locks" / "test-lock.lock"
        assert lock.path.exists()


def test_authenticator_validates_app_identity() -> None:
    with pytest.raises(ConfigurationError):
        SIWCAuthenticator("", "Example Product", store=MemoryStore())
    with pytest.raises(ConfigurationError):
        SIWCAuthenticator("example.product", " ", store=MemoryStore())


def test_status_round_trips_validated_record_without_token_repr() -> None:
    auth = make_auth()
    expected = credential()
    auth._save(expected)

    restored = asyncio.run(auth.status())

    assert restored == expected
    assert "access-secret" not in repr(restored)


def test_status_rejects_corrupt_record() -> None:
    auth = make_auth()
    auth.store.set("active", "not-json")

    with pytest.raises(AuthenticationError, match="stored SIWC credential"):
        asyncio.run(auth.status())


def test_access_token_returns_unexpired_credential() -> None:
    auth = make_auth()
    auth._save(credential())

    assert auth.access_token() == "access-secret"


def test_access_token_fails_when_not_signed_in() -> None:
    with pytest.raises(AuthenticationError, match="Sign in"):
        make_auth().access_token()


def test_access_token_refreshes_and_saves_rotated_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    auth._save(credential(expires_at=time.time() - 1))
    refreshed = credential(
        access_token="new-access",
        refresh_token="new-refresh",
        expires_at=time.time() + 3600,
    )
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: {"token_endpoint": "token", "jwks_uri": "jwks"})
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", lambda *args, **kwargs: {"fake": "token response"})
    monkeypatch.setattr(auth, "_validate_token", lambda *args, **kwargs: refreshed)

    assert auth.access_token() == "new-access"
    assert asyncio.run(auth.status()) == refreshed


def test_two_authenticators_serialize_refresh_and_use_rotated_token(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore()
    first = make_auth(store)
    second = make_auth(store)
    first._save(credential(expires_at=time.time() - 1))
    refreshed = credential(
        access_token="new-access",
        refresh_token="new-refresh",
        expires_at=time.time() + 3600,
    )
    call_count = 0
    call_lock = threading.Lock()

    def refresh(*args: object, **kwargs: object) -> dict[str, str]:
        nonlocal call_count
        with call_lock:
            call_count += 1
        time.sleep(0.05)
        return {"fake": "token response"}

    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: {"token_endpoint": "token", "jwks_uri": "jwks"})
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", refresh)
    monkeypatch.setattr(first, "_validate_token", lambda *args, **kwargs: refreshed)
    monkeypatch.setattr(second, "_validate_token", lambda *args, **kwargs: refreshed)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda auth: auth.access_token(), (first, second)))

    assert results == ["new-access", "new-access"]
    assert call_count == 1


def test_login_registers_dynamic_client_and_uses_callback_issued_id(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    metadata = {
        "authorization_endpoint": "https://auth.openai.com/api/accounts/authorize",
        "token_endpoint": "https://auth.openai.com/api/accounts/oauth/token",
        "revocation_endpoint": "https://auth.openai.com/api/accounts/oauth/revoke",
        "jwks_uri": "https://auth.openai.com/oauth/jwks",
    }
    credential_result = credential()
    posted: list[dict[str, str]] = []
    browser_params: dict[str, list[str]] = {}

    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: metadata)

    def post_form(url: str, values: dict[str, str], timeout: float, **kwargs: object) -> dict[str, str]:
        posted.append(values)
        return {"fake": "token response"}

    def browser_open(url: str) -> bool:
        browser_params.update(parse_qs(urlsplit(url).query))
        redirect_uri = browser_params["redirect_uri"][0]
        callback_url = f"{redirect_uri}?{urlencode({'code': 'one-time-code', 'state': browser_params['state'][0], 'client_id': 'issued-client'})}"
        with urlopen(callback_url, timeout=2):
            pass
        return True

    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", post_form)
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth.webbrowser.open", browser_open)
    monkeypatch.setattr(auth, "_validate_token", lambda *args, **kwargs: credential_result)

    result = asyncio.run(auth.login())

    assert result == credential_result
    assert browser_params["client_id"] == ["dynamic_agent_client"]
    assert browser_params["agent_name_hint"] == ["Example Product"]
    assert browser_params["ext_agent_host_id"][0].startswith("urn:uuid:")
    assert browser_params["redirect_uri"][0].startswith("http://127.0.0.1:")
    assert posted[0]["client_id"] == "issued-client"
    assert posted[0]["redirect_uri"] == browser_params["redirect_uri"][0]


def test_reauthorization_reuses_issued_id_and_account_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    previous = credential()
    auth._save(previous)
    metadata = {
        "authorization_endpoint": "https://auth.openai.com/api/accounts/authorize",
        "token_endpoint": "https://auth.openai.com/api/accounts/oauth/token",
        "revocation_endpoint": "https://auth.openai.com/api/accounts/oauth/revoke",
        "jwks_uri": "https://auth.openai.com/oauth/jwks",
    }
    browser_params: dict[str, list[str]] = {}
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: metadata)

    def browser_open(url: str) -> bool:
        browser_params.update(parse_qs(urlsplit(url).query))
        redirect_uri = browser_params["redirect_uri"][0]
        callback_url = f"{redirect_uri}?{urlencode({'code': 'one-time-code', 'state': browser_params['state'][0]})}"
        with urlopen(callback_url, timeout=2):
            pass
        return True

    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", lambda *args, **kwargs: {"fake": "token response"})
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth.webbrowser.open", browser_open)
    monkeypatch.setattr(auth, "_validate_token", lambda *args, **kwargs: previous)

    asyncio.run(auth.login())

    assert browser_params["client_id"] == ["issued-client"]
    assert browser_params["id_token_hint"] == ["id-secret"]
    assert browser_params["login_hint"] == ["user@example.test"]
    assert "agent_name_hint" not in browser_params


def test_cancelled_login_stops_waiting_for_browser_callback(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    metadata = {
        "authorization_endpoint": "https://auth.openai.com/api/accounts/authorize",
        "token_endpoint": "https://auth.openai.com/api/accounts/oauth/token",
        "revocation_endpoint": "https://auth.openai.com/api/accounts/oauth/revoke",
        "jwks_uri": "https://auth.openai.com/oauth/jwks",
    }
    browser_opened = threading.Event()
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: metadata)

    def browser_open(_: str) -> bool:
        browser_opened.set()
        return True

    monkeypatch.setattr("unified_ai_client.providers.siwc_auth.webbrowser.open", browser_open)

    async def cancel_flow() -> None:
        task = asyncio.create_task(auth.login())
        assert await asyncio.to_thread(browser_opened.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

    asyncio.run(cancel_flow())


def test_token_validation_checks_jwt_context_scopes_and_nonce(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    checked: dict[str, object] = {}

    class FakeJwkClient:
        def __init__(self, uri: str, timeout: float) -> None:
            checked["jwks_uri"] = uri
            checked["timeout"] = timeout

        def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
            checked["identity_token"] = token
            return SimpleNamespace(key="verified-key")

    def decode(token: str, key: str, **kwargs: object) -> dict[str, object]:
        checked.update(kwargs)
        assert token == "id-token"
        assert key == "verified-key"
        return {"sub": "subject-1", "email": "user@example.test", "nonce": "expected-nonce"}

    fake_jwt = SimpleNamespace(PyJWKClient=FakeJwkClient, decode=decode)
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth.import_module", lambda _: fake_jwt)
    response = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "id_token": "id-token",
        "expires_in": "3600",
        "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
    }

    result = auth._validate_token(response, "issued-client", "expected-nonce", "https://auth.openai.com/jwks")

    assert result.subject == "subject-1"
    assert result.client_id == "issued-client"
    assert checked["audience"] == "issued-client"
    assert checked["issuer"] == "https://auth.openai.com"
    assert checked["algorithms"] == ["RS256"]


def test_token_validation_rejects_missing_direct_inference_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    fake_jwt = SimpleNamespace(
        PyJWKClient=lambda *args, **kwargs: SimpleNamespace(
            get_signing_key_from_jwt=lambda _: SimpleNamespace(key="verified-key")
        ),
        decode=lambda *args, **kwargs: {"sub": "subject-1", "nonce": "expected-nonce"},
    )
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth.import_module", lambda _: fake_jwt)
    response = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "id_token": "id-token",
        "expires_in": 3600,
        "scope": "openid profile email offline_access resource.invoke",
    }

    with pytest.raises(AuthenticationError, match="scopes required"):
        auth._validate_token(response, "issued-client", "expected-nonce", "https://auth.openai.com/jwks")


def test_refresh_rejects_account_change_without_overwriting(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    original = credential(expires_at=time.time() - 1)
    auth._save(original)
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: {"token_endpoint": "token", "jwks_uri": "jwks"})
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", lambda *args, **kwargs: {"fake": "token response"})
    monkeypatch.setattr(auth, "_validate_token", lambda *args, **kwargs: replace(credential(), subject="other-subject"))

    with pytest.raises(AuthenticationError, match="different account"):
        auth.access_token()
    assert asyncio.run(auth.status()) == original


def test_logout_clears_local_tokens_even_when_revoke_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    auth = make_auth()
    auth._save(credential())
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._discovery", lambda _: {"revocation_endpoint": "revoke"})
    monkeypatch.setattr("unified_ai_client.providers.siwc_auth._post_form", lambda *args, **kwargs: (_ for _ in ()).throw(AuthenticationError("failed")))

    revoked = asyncio.run(auth.logout())

    assert revoked is False
    assert asyncio.run(auth.status()) is None


def test_save_record_contains_no_repr_or_derived_plaintext_side_channel() -> None:
    store = MemoryStore()
    auth = make_auth(store)
    auth._save(credential())
    decoded = json.loads(store.get("active") or "{}")

    assert decoded["client_id"] == "issued-client"
    assert decoded["refresh_token"] == "refresh-secret"
    assert "dynamic_agent_client" not in decoded.values()
