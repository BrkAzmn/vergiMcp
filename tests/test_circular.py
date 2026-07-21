from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

import vergi_mcp.services.circular as circular_module
from vergi_mcp.services.circular import sirkuler_taslagi_olustur
from vergi_mcp.services.mevzuat import MevzuatItem


def _item(kind: str, item_id: int) -> MevzuatItem:
    return MevzuatItem(
        belge_turu=kind,
        belge_turu_adi=kind.title(),
        id=item_id,
        kanun_id=436,
        kanun_no="3065",
        baslik=f"KDV duzenlemesi {item_id}",
        belge_no=f"NO-{item_id}",
        tarih=date(2026, 6, item_id),
        url=f"https://gib.gov.tr/mevzuat/kanun/436/{kind}/{item_id}",
        ozet="Resmi belgeden otomatik alinmis kisa aciklama.",
    )


@pytest.mark.anyio
async def test_circular_builds_deduplicated_source_backed_markdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared = _item("teblig", 1)

    async def fake_search(*args: object, **kwargs: object) -> SimpleNamespace:
        kind = str(kwargs["belge_turu"])
        return SimpleNamespace(sonuclar=[shared, _item(kind, 2)])

    monkeypatch.setattr(circular_module, "mevzuat_ara", fake_search)
    result = await sirkuler_taslagi_olustur(
        "KDV tevkifati",
        hedef_kitle="Finans ekibi",
        baslangic_tarihi=date(2026, 1, 1),
        bitis_tarihi=date(2026, 7, 1),
        azami_kaynak=5,
        client=object(),  # type: ignore[arg-type]
    )

    assert result.hedef_kitle == "Finans ekibi"
    assert len(result.kanitlar) <= 5
    assert len({source.url for source in result.kaynaklar}) == len(result.kaynaklar)
    assert "## Onerilen aksiyonlar" in result.taslak_markdown
    assert "https://gib.gov.tr" in result.taslak_markdown
    assert result.uyarilar[0].code == "DRAFT_REQUIRES_REVIEW"


@pytest.mark.anyio
async def test_circular_marks_missing_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    async def empty_search(*args: object, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(sonuclar=[])

    monkeypatch.setattr(circular_module, "mevzuat_ara", empty_search)
    result = await sirkuler_taslagi_olustur(
        "bulunmayan konu", client=object()  # type: ignore[arg-type]
    )

    assert result.kanitlar == []
    assert any(warning.code == "NO_EVIDENCE_FOUND" for warning in result.uyarilar)
    assert "Resmi kaynak bulunamadi" in result.taslak_markdown


@pytest.mark.anyio
async def test_circular_falls_back_to_historical_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    async def fake_search(*args: object, **kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        if kwargs.get("baslangic_tarihi") is not None:
            return SimpleNamespace(sonuclar=[])
        return SimpleNamespace(sonuclar=[_item("ozelge", 3)])

    monkeypatch.setattr(circular_module, "mevzuat_ara", fake_search)
    result = await sirkuler_taslagi_olustur(
        "KDV tevkifati", client=object()  # type: ignore[arg-type]
    )

    assert result.kanitlar
    assert any(
        warning.code == "HISTORICAL_SOURCE_FALLBACK" for warning in result.uyarilar
    )
    assert len(calls) == 8


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"konu": "x"},
        {"konu": "gecerli", "hedef_kitle": ""},
        {"konu": "gecerli", "azami_kaynak": 0},
        {
            "konu": "gecerli",
            "baslangic_tarihi": date(2026, 2, 1),
            "bitis_tarihi": date(2026, 1, 1),
        },
    ],
)
async def test_circular_validates_inputs(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        await sirkuler_taslagi_olustur(**kwargs)  # type: ignore[arg-type]
