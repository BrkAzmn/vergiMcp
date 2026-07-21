"""GIB'in kamuya acik web servisleri icin sinirli ve dayanikli HTTP istemcisi."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import httpx

from vergi_mcp.config import Settings, get_settings

logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 20 * 1024 * 1024
_TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
_CACHE: dict[str, tuple[float, Any]] = {}


class GibClientError(RuntimeError):
    """Kullaniciya hassas yanit govdesi sizdirilmadan raporlanan GIB hatasi."""


class GibClient:
    """Yalnizca resmi GIB adreslerine istek yapan asenkron istemci."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def get_json(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        return await self._request_json("GET", path, params=params, use_cache=use_cache)

    async def post_json(
        self,
        path: str,
        *,
        body: Mapping[str, Any],
        params: Mapping[str, Any] | None = None,
        use_cache: bool = True,
    ) -> dict[str, Any]:
        return await self._request_json(
            "POST", path, body=body, params=params, use_cache=use_cache
        )

    async def get_official_html(self, url: str) -> str:
        """Resmi GIB mevzuat sayfasini SSRF korumali olarak getirir."""

        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"gib.gov.tr", "www.gib.gov.tr"}
            or not parsed.path.startswith("/mevzuat/")
            or parsed.username
            or parsed.password
            or parsed.port not in {None, 443}
        ):
            raise GibClientError("Yalnizca resmi GIB mevzuat baglantilari okunabilir")

        cache_key = self._cache_key("GET_HTML", url, None, None)
        cached = self._cache_get(cache_key)
        if cached is not None:
            return str(cached)

        headers = {"User-Agent": self.settings.user_agent, "Accept": "text/html"}
        timeout = httpx.Timeout(self.settings.request_timeout_seconds)
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=False,
                headers=headers,
            ) as client:
                response = await client.get(url)
                if response.status_code != 200:
                    raise GibClientError(f"GIB belge sayfasi HTTP {response.status_code} dondurdu")
                if len(response.content) > _MAX_RESPONSE_BYTES:
                    raise GibClientError("GIB belge yaniti guvenli boyut sinirini asti")
                content_type = response.headers.get("content-type", "").lower()
                if "text/html" not in content_type:
                    raise GibClientError("GIB belge baglantisi HTML dondurmedi")
                text = response.text
        except GibClientError:
            raise
        except httpx.TimeoutException as exc:
            raise GibClientError("GIB belge istegi zaman asimina ugradi") from exc
        except httpx.HTTPError as exc:
            raise GibClientError("GIB belge sayfasina ulasilamadi") from exc

        self._cache_set(cache_key, text)
        return text

    async def ping(self) -> bool:
        try:
            result = await self.get_json(
                "gibportal/search", params={"term": "KDV"}, use_cache=False
            )
            return result.get("status") == 200
        except GibClientError:
            return False

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        use_cache: bool,
    ) -> dict[str, Any]:
        clean_path = self._validate_relative_path(path)
        url = f"{self.settings.gib_api_base_url}/{clean_path}"
        cache_key = self._cache_key(method, url, params, body)
        if use_cache:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return copy.deepcopy(cached)

        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        timeout = httpx.Timeout(self.settings.request_timeout_seconds)
        last_error: Exception | None = None

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers=headers,
        ) as client:
            for attempt in range(3):
                try:
                    response = await client.request(method, url, params=params, json=body)
                    if response.status_code in _TRANSIENT_STATUS_CODES and attempt < 2:
                        await asyncio.sleep(0.25 * (2**attempt))
                        continue
                    if response.status_code != 200:
                        raise GibClientError(f"GIB servisi HTTP {response.status_code} dondurdu")
                    if len(response.content) > _MAX_RESPONSE_BYTES:
                        raise GibClientError("GIB yaniti guvenli boyut sinirini asti")
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise GibClientError("GIB servisi beklenmeyen yanit dondurdu")
                    if payload.get("status") not in {None, 200}:
                        raise GibClientError("GIB servisi istegi basarisiz olarak isaretledi")
                    if use_cache:
                        self._cache_set(cache_key, payload)
                    return copy.deepcopy(payload)
                except GibClientError:
                    raise
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(0.25 * (2**attempt))
                        continue
                except (httpx.HTTPError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                    last_error = exc
                    break

        logger.warning("GIB request failed: method=%s path=%s", method, clean_path)
        if isinstance(last_error, httpx.TimeoutException):
            raise GibClientError("GIB istegi zaman asimina ugradi") from last_error
        raise GibClientError("GIB servisine ulasilamadi veya yanit okunamadi") from last_error

    @staticmethod
    def _validate_relative_path(path: str) -> str:
        clean = path.strip().lstrip("/")
        if not clean or ".." in clean or "://" in clean or not clean.startswith("gibportal/"):
            raise GibClientError("Gecersiz GIB servis yolu")
        return clean

    @staticmethod
    def _cache_key(
        method: str,
        url: str,
        params: Mapping[str, Any] | None,
        body: Mapping[str, Any] | None,
    ) -> str:
        raw = json.dumps(
            [method, url, params or {}, body or {}],
            ensure_ascii=False,
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(raw).hexdigest()

    def _cache_get(self, key: str) -> Any | None:
        if self.settings.cache_ttl_seconds == 0:
            return None
        cached = _CACHE.get(key)
        if cached is None:
            return None
        created_at, value = cached
        if time.monotonic() - created_at > self.settings.cache_ttl_seconds:
            _CACHE.pop(key, None)
            return None
        return value

    def _cache_set(self, key: str, value: Any) -> None:
        if self.settings.cache_ttl_seconds == 0:
            return
        if len(_CACHE) >= 512:
            oldest_key = min(_CACHE, key=lambda candidate: _CACHE[candidate][0])
            _CACHE.pop(oldest_key, None)
        _CACHE[key] = (time.monotonic(), copy.deepcopy(value))


def clear_gib_cache() -> None:
    """Testler ve operasyonel yenileme icin sureli onbellegi temizler."""

    _CACHE.clear()
