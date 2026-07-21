from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

import vergi_mcp.clients.gib as gib_module
from vergi_mcp.clients.gib import GibClient, GibClientError, clear_gib_cache
from vergi_mcp.config import Settings


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: Any = None,
        *,
        content_type: str = "application/json",
        raw: bytes | None = None,
        json_error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = {"status": 200, "resultContainer": {}} if payload is None else payload
        self.content = raw if raw is not None else json.dumps(self._payload).encode()
        self.headers = {"content-type": content_type}
        self.text = self.content.decode(errors="replace")
        self.json_error = json_error

    def json(self) -> Any:
        if self.json_error:
            raise self.json_error
        return self._payload


class FakeAsyncClient:
    def __init__(self, responses: list[FakeResponse | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    async def __aenter__(self) -> FakeAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def _next(self) -> FakeResponse:
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    async def request(self, method: str, url: str, **kwargs: object) -> FakeResponse:
        self.calls.append((method, url))
        return self._next()

    async def get(self, url: str) -> FakeResponse:
        self.calls.append(("GET", url))
        return self._next()


@pytest.fixture(autouse=True)
def empty_gib_cache() -> Iterator[None]:
    clear_gib_cache()
    yield
    clear_gib_cache()


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)


def _patch_client(monkeypatch: pytest.MonkeyPatch, fake: FakeAsyncClient) -> None:
    monkeypatch.setattr(gib_module.httpx, "AsyncClient", lambda **kwargs: fake)


def test_rejects_absolute_or_traversing_api_paths() -> None:
    with pytest.raises(GibClientError):
        GibClient._validate_relative_path("https://evil.example/api")
    with pytest.raises(GibClientError):
        GibClient._validate_relative_path("gibportal/../../secret")
    assert GibClient._validate_relative_path("/gibportal/search") == "gibportal/search"


@pytest.mark.anyio
async def test_rejects_non_gib_document_url_before_network() -> None:
    with pytest.raises(GibClientError, match="resmi GIB"):
        await GibClient().get_official_html("https://example.com/mevzuat/document")


@pytest.mark.anyio
async def test_json_success_is_cached_and_copied(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAsyncClient([FakeResponse(payload={"status": 200, "resultContainer": {"x": 1}})])
    _patch_client(monkeypatch, fake)
    client = GibClient(_settings(cache_ttl_seconds=60))

    first = await client.get_json("gibportal/search", params={"term": "KDV"})
    first["resultContainer"]["x"] = 999
    second = await client.get_json("gibportal/search", params={"term": "KDV"})

    assert second["resultContainer"]["x"] == 1
    assert len(fake.calls) == 1


@pytest.mark.anyio
async def test_post_retries_transient_status(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAsyncClient([FakeResponse(503), FakeResponse(payload={"status": 200})])
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    _patch_client(monkeypatch, fake)
    monkeypatch.setattr(gib_module.asyncio, "sleep", fake_sleep)
    result = await GibClient(_settings(cache_ttl_seconds=0)).post_json(
        "gibportal/mevzuat/ozelge/list", body={"status": 2}
    )

    assert result["status"] == 200
    assert sleeps == [0.25]
    assert len(fake.calls) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("status", [400, 503])
async def test_json_http_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    responses = [FakeResponse(status)] * 3
    fake = FakeAsyncClient(responses)

    async def no_sleep(seconds: float) -> None:
        return None

    _patch_client(monkeypatch, fake)
    monkeypatch.setattr(gib_module.asyncio, "sleep", no_sleep)
    with pytest.raises(GibClientError, match=f"HTTP {status}"):
        await GibClient(_settings(cache_ttl_seconds=0)).get_json("gibportal/search")


@pytest.mark.anyio
async def test_network_timeout_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    request = httpx.Request("GET", "https://gib.gov.tr/api/gibportal/search")
    fake = FakeAsyncClient([httpx.ReadTimeout("late", request=request)] * 3)

    async def no_sleep(seconds: float) -> None:
        return None

    _patch_client(monkeypatch, fake)
    monkeypatch.setattr(gib_module.asyncio, "sleep", no_sleep)
    with pytest.raises(GibClientError, match="zaman asimina"):
        await GibClient(_settings(cache_ttl_seconds=0)).get_json("gibportal/search")


@pytest.mark.anyio
async def test_invalid_json_and_service_status_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_json = json.JSONDecodeError("bad", "x", 0)
    fake = FakeAsyncClient([FakeResponse(json_error=bad_json)])
    _patch_client(monkeypatch, fake)
    with pytest.raises(GibClientError, match="yanit okunamadi"):
        await GibClient(_settings(cache_ttl_seconds=0)).get_json("gibportal/search")

    fake = FakeAsyncClient([FakeResponse(payload={"status": 500})])
    _patch_client(monkeypatch, fake)
    with pytest.raises(GibClientError, match="basarisiz"):
        await GibClient(_settings(cache_ttl_seconds=0)).get_json("gibportal/search")


@pytest.mark.anyio
async def test_non_object_json_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAsyncClient([FakeResponse(payload=[1, 2])])
    _patch_client(monkeypatch, fake)
    with pytest.raises(GibClientError, match="beklenmeyen"):
        await GibClient(_settings(cache_ttl_seconds=0)).get_json("gibportal/search")


@pytest.mark.anyio
async def test_official_html_success_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAsyncClient(
        [FakeResponse(raw=b"<html><main>ok</main></html>", content_type="text/html; charset=utf-8")]
    )
    _patch_client(monkeypatch, fake)
    client = GibClient(_settings(cache_ttl_seconds=60))
    url = "https://gib.gov.tr/mevzuat/kanun/436"

    assert "main" in await client.get_official_html(url)
    assert "main" in await client.get_official_html(url)
    assert len(fake.calls) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(404, content_type="text/html"), "HTTP 404"),
        (FakeResponse(content_type="application/pdf"), "HTML dondurmedi"),
    ],
)
async def test_official_html_response_contract(
    monkeypatch: pytest.MonkeyPatch, response: FakeResponse, message: str
) -> None:
    fake = FakeAsyncClient([response])
    _patch_client(monkeypatch, fake)
    with pytest.raises(GibClientError, match=message):
        await GibClient(_settings(cache_ttl_seconds=0)).get_official_html(
            "https://www.gib.gov.tr/mevzuat/kanun/436"
        )


@pytest.mark.anyio
async def test_ping_returns_true_and_false(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAsyncClient([FakeResponse(payload={"status": 200})])
    _patch_client(monkeypatch, fake)
    assert await GibClient(_settings(cache_ttl_seconds=0)).ping() is True

    fake = FakeAsyncClient([FakeResponse(400)])
    _patch_client(monkeypatch, fake)
    assert await GibClient(_settings(cache_ttl_seconds=0)).ping() is False
