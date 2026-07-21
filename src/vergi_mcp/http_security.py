"""Streamable HTTP dagitimi icin kimlik ve transport guvenligi."""

from __future__ import annotations

import hmac
import json
from collections.abc import Collection
from typing import cast

from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from vergi_mcp.config import Settings

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
PUBLIC_PATHS = frozenset({"/healthz"})


def is_loopback_host(host: str) -> bool:
    """Bir bind adresinin yalnizca yerel erisim saglayip saglamadigini belirtir."""

    return host.strip().lower() in LOOPBACK_HOSTS


def validate_http_settings(settings: Settings) -> None:
    """Guvenli olmayan uzak HTTP baslatma kombinasyonlarini reddeder."""

    if is_loopback_host(settings.http_host):
        return
    if not settings.remote_enabled:
        raise RuntimeError(
            "Uzak HTTP bind icin VERGI_MCP_REMOTE_ENABLED=true ayarlanmalidir"
        )
    if settings.api_key is None:
        raise RuntimeError(
            "Uzak HTTP bind icin VERGI_MCP_API_KEY (en az 32 karakter) gereklidir"
        )
    if settings.allow_file_input:
        raise RuntimeError(
            "Uzak HTTP bind icin VERGI_MCP_ALLOW_FILE_INPUT=false ayarlanmalidir"
        )


def transport_security_for(settings: Settings) -> TransportSecuritySettings | None:
    """FastMCP Host/Origin denetimini dagitim ayarlarina gore kurar."""

    if is_loopback_host(settings.http_host) and not (
        settings.allowed_hosts or settings.allowed_origins
    ):
        # None, FastMCP'nin guvenli localhost varsayilanlarini etkinlestirir.
        return None
    if settings.allowed_origins and not settings.allowed_hosts:
        raise ValueError("VERGI_MCP_ALLOWED_ORIGINS icin ALLOWED_HOSTS da gereklidir")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(settings.allowed_hosts),
        allowed_hosts=settings.allowed_hosts,
        allowed_origins=settings.allowed_origins,
    )


class ApiKeyAuthMiddleware:
    """MCP HTTP isteklerini X-API-Key veya Bearer anahtariyla korur.

    Saf ASGI middleware kullanimi Streamable HTTP GET/SSE akislarini tamponlamaz.
    """

    def __init__(
        self,
        app: ASGIApp,
        api_key: str,
        *,
        public_paths: Collection[str] = PUBLIC_PATHS,
    ) -> None:
        if len(api_key) < 32:
            raise ValueError("API anahtari en az 32 karakter olmalidir")
        self.app = app
        self._expected = api_key.encode("utf-8")
        self._public_paths = frozenset(public_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in self._public_paths:
            await self.app(scope, receive, send)
            return

        supplied = self._credential(scope)
        if supplied is None or not hmac.compare_digest(supplied, self._expected):
            await self._unauthorized(send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _credential(scope: Scope) -> bytes | None:
        headers = cast(list[tuple[bytes, bytes]], scope.get("headers", []))
        api_keys = [
            value.strip()
            for name, value in headers
            if name.lower() == b"x-api-key"
        ]
        if api_keys:
            return api_keys[0] if len(api_keys) == 1 else None

        authorization = [
            value.strip()
            for name, value in headers
            if name.lower() == b"authorization"
        ]
        if len(authorization) != 1:
            return None
        scheme, separator, token = authorization[0].partition(b" ")
        if not separator or scheme.lower() != b"bearer" or not token:
            return None
        return token.strip()

    @staticmethod
    async def _unauthorized(send: Send) -> None:
        body = json.dumps(
            {"error": "unauthorized", "message": "Gecerli API anahtari gerekli"},
            separators=(",", ":"),
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                    (b"www-authenticate", b'Bearer realm="vergi-mcp"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def secure_http_app(app: ASGIApp, settings: Settings) -> ASGIApp:
    """Yapilandirilmissa HTTP uygulamasina API anahtari korumasi ekler."""

    if settings.api_key is None:
        return app
    return ApiKeyAuthMiddleware(app, settings.api_key.get_secret_value())
