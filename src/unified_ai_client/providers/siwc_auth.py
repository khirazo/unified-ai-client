"""Sign in with ChatGPT authentication and protected credential storage."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import os
import secrets
import tempfile
import threading
import time
import uuid
import webbrowser
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from unified_ai_client.errors import AuthenticationError, ConfigurationError

_ISSUER = "https://auth.openai.com"
_DISCOVERY_URL = f"{_ISSUER}/.well-known/openid-configuration"
_RESOURCE = "https://api.openai.com/v1"
_REQUIRED_SCOPES = {
    "openid",
    "profile",
    "email",
    "offline_access",
    "resource.invoke",
    "chatgpt.tokens.use.direct",
}
_DYNAMIC_CLIENT_ID = "dynamic_agent_client"


@dataclass(frozen=True, slots=True, repr=False)
class Credentials:
    """Validated SIWC credentials with token and account data redacted from repr."""

    client_id: str
    subject: str = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    id_token: str = field(repr=False)
    expires_at: float
    scopes: tuple[str, ...]
    email: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        return f"Credentials(client_id=[redacted], expires_at={self.expires_at!r}, scopes={self.scopes!r})"


class CredentialStore(Protocol):
    """Store credential records in a protected local store."""

    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


class SystemCredentialStore:
    """Use a supported OS credential manager and fail closed otherwise."""

    _SUPPORTED_BACKENDS = {
        "keyring.backends.Windows.WinVaultKeyring",
        "keyring.backends.macOS.Keyring",
        "keyring.backends.SecretService.Keyring",
        "keyring.backends.kwallet.DBusKeyring",
    }
    _SHARD_LIMIT = 1000
    _SHARD_PREFIX = "@siwc-shards-v1:"

    def __init__(self, service_name: str) -> None:
        try:
            keyring = import_module("keyring")
        except ImportError as error:
            raise ConfigurationError(
                "Install unified-ai-client[siwc] to use SIWC authentication."
            ) from error
        backend = keyring.get_keyring()
        backend_name = f"{type(backend).__module__}.{type(backend).__name__}"
        if backend_name not in self._SUPPORTED_BACKENDS:
            raise ConfigurationError("No supported OS credential store is available for SIWC.")
        self._keyring = keyring
        self._service_name = service_name

    def get(self, key: str) -> str | None:
        value = self._keyring.get_password(self._service_name, key)
        if value is None or not value.startswith(self._SHARD_PREFIX):
            return value
        try:
            generation, count_text, digest = value[len(self._SHARD_PREFIX) :].split(":", 2)
            count = int(count_text)
            if count < 1 or count > 10_000:
                raise ValueError
            pieces = [
                self._keyring.get_password(self._service_name, f"{key}:{generation}:{index}")
                for index in range(count)
            ]
            if any(piece is None for piece in pieces):
                raise ValueError
            combined = "".join(piece for piece in pieces if piece is not None)
            if not secrets.compare_digest(hashlib.sha256(combined.encode()).hexdigest(), digest):
                raise ValueError
            return combined
        except (ValueError, self._keyring.errors.KeyringError) as error:
            raise AuthenticationError("Stored SIWC credential data is incomplete or damaged.") from error

    def set(self, key: str, value: str) -> None:
        previous = self._keyring.get_password(self._service_name, key)
        if len(value) <= self._SHARD_LIMIT:
            self._keyring.set_password(self._service_name, key, value)
            self._delete_shards(key, previous)
            return
        generation = uuid.uuid4().hex
        shards = [value[offset : offset + self._SHARD_LIMIT] for offset in range(0, len(value), self._SHARD_LIMIT)]
        for index, shard in enumerate(shards):
            self._keyring.set_password(self._service_name, f"{key}:{generation}:{index}", shard)
        marker = f"{self._SHARD_PREFIX}{generation}:{len(shards)}:{hashlib.sha256(value.encode()).hexdigest()}"
        self._keyring.set_password(self._service_name, key, marker)
        self._delete_shards(key, previous)

    def delete(self, key: str) -> None:
        value = self._keyring.get_password(self._service_name, key)
        try:
            self._keyring.delete_password(self._service_name, key)
        except self._keyring.errors.PasswordDeleteError:
            pass
        self._delete_shards(key, value)

    def _delete_shards(self, key: str, marker: str | None) -> None:
        if marker is None or not marker.startswith(self._SHARD_PREFIX):
            return
        try:
            generation, count_text, _digest = marker[len(self._SHARD_PREFIX) :].split(":", 2)
            count = min(max(int(count_text), 0), 10_000)
        except ValueError:
            return
        for index in range(count):
            try:
                self._keyring.delete_password(self._service_name, f"{key}:{generation}:{index}")
            except self._keyring.errors.PasswordDeleteError:
                pass


class _CredentialFileLock:
    """Serialize credential read/refresh/write operations across local processes."""

    def __init__(
        self,
        lock_id: str,
        timeout_seconds: float,
        cancelled: threading.Event | None = None,
    ) -> None:
        if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            lock_root = Path(os.environ["LOCALAPPDATA"]) / "unified-ai-client" / "locks"
        else:
            lock_root = Path(tempfile.gettempdir()) / "unified-ai-client-locks"
        try:
            lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as error:
            raise AuthenticationError("Could not access the SIWC credential lock directory.") from error
        if os.name != "nt":
            lock_root.chmod(0o700)
        self.path = lock_root / f"{lock_id}.lock"
        self.timeout_seconds = timeout_seconds
        self.cancelled = cancelled
        self._handle: Any = None

    def __enter__(self) -> _CredentialFileLock:
        self._handle = self.path.open("a+b")
        if os.name == "nt":
            import msvcrt

            self._handle.seek(0, os.SEEK_END)
            if self._handle.tell() == 0:
                self._handle.write(b"0")
                self._handle.flush()
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    self._handle.seek(0)
                    msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (BlockingIOError, OSError):
                if self.cancelled is not None and self.cancelled.is_set():
                    self._handle.close()
                    self._handle = None
                    raise AuthenticationError("SIWC credential access was cancelled.") from None
                if time.monotonic() >= deadline:
                    self._handle.close()
                    self._handle = None
                    raise AuthenticationError("Timed out waiting for SIWC credential access.") from None
                time.sleep(0.05)

    def __exit__(self, *_: object) -> None:
        if self._handle is None:
            return
        if os.name == "nt":
            import msvcrt

            self._handle.seek(0)
            msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        self._handle.close()
        self._handle = None


def _post_form(url: str, values: dict[str, str], timeout: float, *, allow_empty: bool = False) -> dict[str, Any]:
    request = Request(
        url,
        data=urlencode(values).encode("ascii"),
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read()
    except HTTPError as error:
        raise AuthenticationError(f"SIWC endpoint returned HTTP status {error.code}.") from None
    except (URLError, TimeoutError, OSError) as error:
        raise AuthenticationError("Could not complete the SIWC request.") from error
    if allow_empty and not body:
        return {}
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AuthenticationError("SIWC endpoint returned invalid JSON.") from error
    if not isinstance(payload, dict):
        raise AuthenticationError("SIWC endpoint returned an invalid response.")
    return payload


def _discovery(timeout: float) -> dict[str, str]:
    request = Request(_DISCOVERY_URL, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read())
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
        raise AuthenticationError("Could not load SIWC provider metadata.") from error
    if not isinstance(payload, dict) or payload.get("issuer") != _ISSUER:
        raise AuthenticationError("SIWC provider metadata has an unexpected issuer.")
    result: dict[str, str] = {}
    for name in ("authorization_endpoint", "token_endpoint", "revocation_endpoint", "jwks_uri"):
        endpoint = payload.get(name)
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
        if parsed is None or parsed.scheme != "https" or parsed.hostname != "auth.openai.com":
            raise AuthenticationError("SIWC provider metadata contains an unexpected endpoint.")
        result[name] = endpoint
    return result


def _stable_host_id(store: CredentialStore) -> str:
    host_id = store.get("host-id")
    if host_id is None:
        host_id = f"urn:uuid:{uuid.uuid4()}"
        store.set("host-id", host_id)
        return host_id
    try:
        normalized = f"urn:uuid:{uuid.UUID(host_id.removeprefix('urn:uuid:'))}"
    except ValueError as error:
        raise AuthenticationError("The stored SIWC host identifier is invalid.") from error
    if normalized != host_id:
        store.set("host-id", normalized)
    return normalized


class _CallbackServer(ThreadingHTTPServer):
    def __init__(self, expected_state: str, timeout_seconds: float) -> None:
        self.expected_state = expected_state
        self.result: dict[str, str] | None = None
        self.callback_received = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                values = parse_qs(parsed.query)
                state = values.get("state", [""])[0]
                if parsed.path != "/auth/callback" or not secrets.compare_digest(state, server.expected_state):
                    self.send_error(400)
                    return
                if values.get("iss", [_ISSUER])[0] != _ISSUER or values.get("error"):
                    server.result = {"error": "authorization_failed"}
                else:
                    server.result = {key: values[key][0] for key in ("code", "client_id") if key in values}
                server.callback_received.set()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Sign-in response received. You can close this tab.")

            def log_message(self, format: str, *args: object) -> None:
                return

        super().__init__(("127.0.0.1", 0), Handler)
        self.timeout_seconds = timeout_seconds


class SIWCAuthenticator:
    """Manage one app-specific SIWC registration and its rotating credentials."""

    def __init__(
        self,
        app_id: str,
        app_name: str,
        *,
        store: CredentialStore | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        if not isinstance(app_id, str) or not app_id.strip() or len(app_id) > 200:
            raise ConfigurationError("app_id must be a non-empty stable identifier.")
        if not isinstance(app_name, str) or not app_name.strip() or len(app_name) > 200:
            raise ConfigurationError("app_name must be the non-empty name shown during SIWC registration.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ConfigurationError("timeout_seconds must be finite and positive.")
        namespace = hashlib.sha256(app_id.encode()).hexdigest()[:24]
        self.service_name = f"unified-ai-client:siwc:v1:{namespace}"
        self._lock_id = f"siwc-{namespace}"
        self._app_name = app_name.strip()
        self._timeout_seconds = timeout_seconds
        self.store = store if store is not None else SystemCredentialStore(self.service_name)
        self._thread_lock = threading.RLock()

    def __repr__(self) -> str:
        return "SIWCAuthenticator()"

    async def status(self) -> Credentials | None:
        return await asyncio.to_thread(self._status_locked)

    async def login(self) -> Credentials:
        cancelled = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(self._login_locked, cancelled))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled.set()
            try:
                await asyncio.shield(task)
            except Exception:
                pass
            raise

    async def logout(self) -> bool:
        return await asyncio.to_thread(self._logout_locked)

    def access_token(self) -> str:
        """Return a current access token; called by the async provider in a worker thread."""
        with self._thread_lock, self._file_lock():
            current = self._read_status()
            if current is None:
                raise AuthenticationError("Sign in with ChatGPT before making an SIWC request.")
            if current.expires_at > time.time() + 60:
                return current.access_token
            metadata = _discovery(self._timeout_seconds)
            response = _post_form(
                metadata["token_endpoint"],
                {
                    "grant_type": "refresh_token",
                    "client_id": current.client_id,
                    "refresh_token": current.refresh_token,
                    "resource": _RESOURCE,
                },
                self._timeout_seconds,
            )
            refreshed = self._validate_token(response, current.client_id, None, metadata["jwks_uri"])
            if refreshed.subject != current.subject:
                raise AuthenticationError("SIWC refresh returned a different account.")
            self._save(refreshed)
            return refreshed.access_token

    def _status_locked(self) -> Credentials | None:
        with self._thread_lock, self._file_lock():
            return self._read_status()

    def _login_locked(self, cancelled: threading.Event) -> Credentials:
        with self._thread_lock, self._file_lock(cancelled):
            metadata = _discovery(self._timeout_seconds)
            prior = self._read_status()
            host_id = _stable_host_id(self.store)
            client_id = prior.client_id if prior else _DYNAMIC_CLIENT_ID
            state = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(32)
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            server = _CallbackServer(state, self._timeout_seconds)
            redirect_uri = f"http://127.0.0.1:{server.server_port}/auth/callback"
            params = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
                "resource": _RESOURCE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "nonce": nonce,
                "ext_agent_host_id": host_id,
            }
            if prior is None:
                params["agent_name_hint"] = self._app_name
            else:
                params["id_token_hint"] = prior.id_token
                if prior.email:
                    params["login_hint"] = prior.email
            auth_url = f"{metadata['authorization_endpoint']}?{urlencode(params)}"
            callback_thread = threading.Thread(target=server.serve_forever, daemon=True)
            callback_thread.start()
            try:
                if not webbrowser.open(auth_url):
                    raise AuthenticationError("Could not open a browser for SIWC sign-in.")
                deadline = time.monotonic() + server.timeout_seconds
                while not server.callback_received.wait(0.05):
                    if cancelled.is_set():
                        raise AuthenticationError("SIWC browser sign-in was cancelled.")
                    if time.monotonic() >= deadline:
                        raise AuthenticationError("Timed out waiting for the SIWC browser callback.")
            finally:
                server.shutdown()
                server.server_close()
                callback_thread.join(timeout=5)
            callback = server.result
            if callback is None or "error" in callback or "code" not in callback:
                raise AuthenticationError("SIWC browser sign-in did not complete successfully.")
            issued_id = callback.get("client_id")
            if prior is None and not issued_id:
                raise AuthenticationError("SIWC registration did not return an issued client ID.")
            actual_client_id = issued_id or client_id
            if prior is not None and issued_id and issued_id != prior.client_id:
                raise AuthenticationError("SIWC returned a different client ID than the selected account.")
            token_response = _post_form(
                metadata["token_endpoint"],
                {
                    "grant_type": "authorization_code",
                    "client_id": actual_client_id,
                    "code": callback["code"],
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                    "resource": _RESOURCE,
                },
                self._timeout_seconds,
            )
            credentials = self._validate_token(token_response, actual_client_id, nonce, metadata["jwks_uri"])
            if prior is not None and credentials.subject != prior.subject:
                raise AuthenticationError("The signed-in SIWC account differs from the selected account.")
            self._save(credentials)
            return credentials

    def _logout_locked(self) -> bool:
        with self._thread_lock, self._file_lock():
            current = self._read_status()
            revoked = False
            if current is not None:
                try:
                    metadata = _discovery(self._timeout_seconds)
                    _post_form(
                        metadata["revocation_endpoint"],
                        {
                            "client_id": current.client_id,
                            "token": current.refresh_token,
                            "token_type_hint": "refresh_token",
                        },
                        self._timeout_seconds,
                        allow_empty=True,
                    )
                    revoked = True
                except AuthenticationError:
                    revoked = False
            self.store.delete("active")
            return revoked

    def _file_lock(
        self,
        cancelled: threading.Event | None = None,
    ) -> AbstractContextManager[object]:
        return _CredentialFileLock(self._lock_id, self._timeout_seconds, cancelled)

    def _read_status(self) -> Credentials | None:
        raw = self.store.get("active")
        if raw is None:
            return None
        try:
            payload = json.loads(raw)
            credentials = Credentials(
                client_id=payload["client_id"],
                subject=payload["subject"],
                access_token=payload["access_token"],
                refresh_token=payload["refresh_token"],
                id_token=payload["id_token"],
                expires_at=float(payload["expires_at"]),
                scopes=tuple(payload["scopes"]),
                email=payload.get("email"),
            )
            if (
                not isinstance(credentials.client_id, str)
                or not credentials.client_id
                or not isinstance(credentials.subject, str)
                or not credentials.subject
                or not math.isfinite(credentials.expires_at)
                or not isinstance(payload["scopes"], list)
                or any(not isinstance(scope, str) for scope in payload["scopes"])
                or (credentials.email is not None and not isinstance(credentials.email, str))
                or not all(
                    isinstance(token, str) and token
                    for token in (
                        credentials.access_token,
                        credentials.refresh_token,
                        credentials.id_token,
                    )
                )
            ):
                raise ValueError
            return credentials
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise AuthenticationError("The stored SIWC credential record is invalid.") from error

    def _save(self, credentials: Credentials) -> None:
        self.store.set(
            "active",
            json.dumps(
                {
                    "client_id": credentials.client_id,
                    "subject": credentials.subject,
                    "access_token": credentials.access_token,
                    "refresh_token": credentials.refresh_token,
                    "id_token": credentials.id_token,
                    "expires_at": credentials.expires_at,
                    "scopes": list(credentials.scopes),
                    "email": credentials.email,
                },
                separators=(",", ":"),
            ),
        )

    def _validate_token(
        self,
        response: dict[str, Any],
        client_id: str,
        nonce: str | None,
        jwks_uri: str,
    ) -> Credentials:
        try:
            jwt = import_module("jwt")
            access = response["access_token"]
            refresh = response["refresh_token"]
            identity = response["id_token"]
            expires = int(response["expires_in"])
            scopes = tuple(str(response["scope"]).split())
            if not all(isinstance(item, str) and item for item in (access, refresh, identity)) or expires <= 0:
                raise ValueError
            signing_key = jwt.PyJWKClient(jwks_uri, timeout=self._timeout_seconds).get_signing_key_from_jwt(identity).key
            claims = jwt.decode(
                identity,
                signing_key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=_ISSUER,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except ImportError as error:
            raise ConfigurationError("Install unified-ai-client[siwc] to validate SIWC tokens.") from error
        except Exception as error:
            raise AuthenticationError("SIWC returned an invalid or unverifiable token response.") from error
        if nonce is not None and claims.get("nonce") != nonce:
            raise AuthenticationError("SIWC identity token nonce did not match the login attempt.")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise AuthenticationError("SIWC identity token did not contain a valid account identity.")
        if not _REQUIRED_SCOPES.issubset(scopes):
            raise AuthenticationError("SIWC did not grant the scopes required for direct inference.")
        return Credentials(
            client_id=client_id,
            subject=claims["sub"],
            access_token=access,
            refresh_token=refresh,
            id_token=identity,
            expires_at=time.time() + expires,
            scopes=scopes,
            email=claims.get("email") if isinstance(claims.get("email"), str) else None,
        )
