from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message

from vergi_mcp import __version__
from vergi_mcp.config import Settings
from vergi_mcp.http_security import (
    ApiKeyAuthMiddleware,
    secure_http_app,
    transport_security_for,
    validate_http_settings,
)
from vergi_mcp.server import healthz

API_KEY = "test-vergi-mcp-api-key-0123456789abcdef"


async def _ok(_request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


def _starlette_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/mcp", _ok, methods=["GET", "POST"]),
            Route("/healthz", _ok, methods=["GET"]),
        ]
    )


async def _request(
    app: ASGIApp,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[bytes, bytes], bytes]:
    sent: list[Message] = []
    received = False

    async def receive() -> Message:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    start = next(message for message in sent if message["type"] == "http.response.start")
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return start["status"], dict(start["headers"]), body


def _remote_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "http_host": "0.0.0.0",
        "remote_enabled": True,
        "api_key": API_KEY,
        "allow_file_input": False,
        "allowed_input_dirs": [tmp_path],
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.mark.anyio
async def test_api_key_middleware_keeps_health_public_and_protects_mcp() -> None:
    app = ApiKeyAuthMiddleware(_starlette_app(), API_KEY)
    assert (await _request(app, "/healthz"))[0] == 200

    status, headers, body = await _request(app, "/mcp")
    assert status == 401
    assert headers[b"cache-control"] == b"no-store"
    assert b"Gecerli API anahtari" in body

    assert (
        await _request(app, "/mcp", headers=[(b"x-api-key", b"wrong")])
    )[0] == 401
    assert (
        await _request(app, "/mcp", headers=[(b"x-api-key", API_KEY.encode())])
    )[0] == 200
    assert (
        await _request(
            app,
            "/mcp",
            headers=[(b"authorization", f"Bearer {API_KEY}".encode())],
        )
    )[0] == 200


def test_secure_http_app_is_noop_without_key(tmp_path: Path) -> None:
    app = _starlette_app()
    settings = Settings(_env_file=None, allowed_input_dirs=[tmp_path])
    assert secure_http_app(app, settings) is app


def test_remote_http_requires_opt_in_key_and_disabled_file_paths(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="REMOTE_ENABLED"):
        validate_http_settings(
            _remote_settings(tmp_path, remote_enabled=False)
        )
    with pytest.raises(RuntimeError, match="API_KEY"):
        validate_http_settings(_remote_settings(tmp_path, api_key=None))
    with pytest.raises(RuntimeError, match="ALLOW_FILE_INPUT"):
        validate_http_settings(_remote_settings(tmp_path, allow_file_input=True))

    validate_http_settings(_remote_settings(tmp_path))


def test_transport_security_uses_local_defaults_or_exact_remote_allowlist(
    tmp_path: Path,
) -> None:
    assert transport_security_for(
        Settings(_env_file=None, allowed_input_dirs=[tmp_path])
    ) is None

    disabled = transport_security_for(_remote_settings(tmp_path))
    assert disabled is not None
    assert disabled.enable_dns_rebinding_protection is False

    enabled = transport_security_for(
        _remote_settings(
            tmp_path,
            allowed_hosts=["vergi.example.com"],
            allowed_origins=["https://portal.example.com"],
        )
    )
    assert enabled is not None
    assert enabled.enable_dns_rebinding_protection is True
    assert enabled.allowed_hosts == ["vergi.example.com"]


def test_origins_require_host_allowlist(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ALLOWED_HOSTS"):
        transport_security_for(
            _remote_settings(
                tmp_path,
                allowed_origins=["https://portal.example.com"],
            )
        )


@pytest.mark.anyio
async def test_health_route_is_dependency_free() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/healthz", "headers": []})
    response = await healthz(request)
    assert response.status_code == 200
    assert json.loads(response.body) == {
        "status": "ok",
        "service": "vergi-mcp",
        "version": __version__,
    }
