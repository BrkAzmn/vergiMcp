from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from vergi_mcp.services.mevzuat import (
    _parse_document_url,
    mevzuat_ara,
    mevzuat_belgesi_getir,
    mevzuat_degisikliklerini_bul,
)


class FakeGibClient:
    def __init__(self) -> None:
        self.settings = SimpleNamespace(gib_site_base_url="https://gib.gov.tr")
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    async def post_json(
        self, path: str, *, body: dict[str, Any], params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        self.calls.append((path, body, params))
        return {
            "status": 200,
            "resultContainer": {
                "content": [
                    {
                        "id": 42,
                        "kanunId": 436,
                        "kanunNo": "3065",
                        "title": "KDV tevkifati uygulamasi",
                        "description": "<p>KDV tevkifati hakkinda aciklama.</p>",
                        "ozelgeNo": "ABC-42",
                        "ozelgeTarih": "2026-04-30T00:00:00",
                    }
                ],
                "totalElements": 1,
            },
        }

    async def get_json(
        self, path: str, *, params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        assert path.endswith("ozelge/findById")
        assert params == {"id": 42}
        return {
            "status": 200,
            "resultContainer": {
                "id": 42,
                "title": "KDV Belgesi",
                "description": "<script>secret()</script><p>Resmi icerik.</p>",
            },
        }


@pytest.mark.anyio
async def test_search_normalizes_gib_result_and_exact_query() -> None:
    client = FakeGibClient()
    result = await mevzuat_ara(
        "  KDV   tevkifati ",
        belge_turu="ozelge",
        tam_ifade=True,
        baslangic_tarihi=date(2026, 1, 1),
        bitis_tarihi=date(2026, 12, 31),
        client=client,  # type: ignore[arg-type]
    )

    assert result.toplam_sonuc == 1
    assert result.sonuclar[0].url == "https://gib.gov.tr/mevzuat/kanun/436/ozelge/42"
    assert result.sonuclar[0].belge_no == "ABC-42"
    _, body, _ = client.calls[0]
    assert body["title"] == '"KDV tevkifati"'
    assert body["ozelgeStartDate"] == "2026-01-01T00:00:00"


@pytest.mark.anyio
async def test_document_fetch_strips_navigation_and_scripts() -> None:
    client = FakeGibClient()
    result = await mevzuat_belgesi_getir(
        "https://gib.gov.tr/mevzuat/kanun/436/ozelge/42",
        azami_karakter=1_000,
        client=client,  # type: ignore[arg-type]
    )

    assert "Resmi icerik" in result.icerik
    assert "secret" not in result.icerik
    assert "Menu" not in result.icerik


@pytest.mark.anyio
async def test_search_rejects_too_short_query() -> None:
    with pytest.raises(ValueError, match="en az 2"):
        await mevzuat_ara("x", belge_turu="teblig", client=FakeGibClient())  # type: ignore[arg-type]


class FakeLawClient:
    settings = SimpleNamespace(gib_site_base_url="https://gib.gov.tr")

    async def post_json(
        self, path: str, *, body: dict[str, Any], params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        assert path.endswith("kanun/listPublish")
        return {
            "status": 200,
            "resultContainer": {
                "content": [{"id": 436, "title": "Katma Deger Vergisi Kanunu"}]
            },
        }

    async def get_json(
        self, path: str, *, params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        assert path.endswith("madde/findByKanunId")
        return {
            "status": 200,
            "resultContainer": {
                "content": [
                    {
                        "bolum": "<h2>Birinci Bolum</h2>",
                        "title": "<b>Madde 1</b>",
                        "description": "<p>Verginin konusu.</p>",
                    },
                    "ignored",
                ]
            },
        }


@pytest.mark.anyio
async def test_law_document_combines_articles() -> None:
    result = await mevzuat_belgesi_getir(
        "https://www.gib.gov.tr/mevzuat/kanun/436",
        client=FakeLawClient(),  # type: ignore[arg-type]
    )

    assert result.baslik == "Katma Deger Vergisi Kanunu"
    assert "Madde 1" in result.icerik
    assert "Verginin konusu" in result.icerik


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://gib.gov.tr/mevzuat/kanun/436", ("kanun", 436)),
        ("https://gib.gov.tr/mevzuat/kanun/436/ozelge/42", ("ozelge", 42)),
    ],
)
def test_document_url_parser_accepts_canonical_urls(
    url: str, expected: tuple[str, int]
) -> None:
    assert _parse_document_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://gib.gov.tr/mevzuat/kanun/436",
        "https://evil.example/mevzuat/kanun/436",
        "https://gib.gov.tr:bad/mevzuat/kanun/436",
        "https://gib.gov.tr/mevzuat/arama",
        "https://gib.gov.tr/mevzuat/kanun/436/bilinmeyen/1",
        "https://gib.gov.tr/mevzuat/kanun/not-a-number",
        "https://gib.gov.tr/mevzuat/kanun/-1",
    ],
)
def test_document_url_parser_rejects_unsafe_or_invalid_urls(url: str) -> None:
    with pytest.raises(ValueError):
        _parse_document_url(url)


class FakeChangesClient:
    settings = SimpleNamespace(gib_site_base_url="https://gib.gov.tr")

    async def post_json(
        self, path: str, *, body: dict[str, Any], params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        return {
            "status": 200,
            "resultContainer": {
                "content": [
                    {
                        "id": 99,
                        "kanunId": 436,
                        "kanunNo": "3065",
                        "title": "Yeni KDV Tebligi",
                        "description": "Degisiklik",
                        "resmiGazeteTarih": "2026-06-15T00:00:00",
                    }
                ],
                "totalElements": 51,
            },
        }


@pytest.mark.anyio
async def test_changes_filter_and_source_window_warning() -> None:
    result = await mevzuat_degisikliklerini_bul(
        date(2026, 6, 1),
        date(2026, 6, 30),
        belge_turleri=["teblig"],
        client=FakeChangesClient(),  # type: ignore[arg-type]
    )

    assert result.toplam == 1
    assert result.degisiklikler[0].baslik == "Yeni KDV Tebligi"
    assert any(warning.code == "SOURCE_WINDOW_LIMIT" for warning in result.uyarilar)


@pytest.mark.anyio
async def test_changes_validates_range_and_document_types() -> None:
    with pytest.raises(ValueError, match="sonra"):
        await mevzuat_degisikliklerini_bul(date(2026, 2, 1), date(2026, 1, 1))
    with pytest.raises(ValueError, match="gecersiz"):
        await mevzuat_degisikliklerini_bul(
            date(2026, 1, 1), date(2026, 1, 2), belge_turleri=["madde"]
        )
