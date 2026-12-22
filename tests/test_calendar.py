from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from vergi_mcp.services.calendar import vergi_takvimi_getir


class FakeCalendarClient:
    title = "Katma Deger Vergisinin Beyan ve Odemesi"
    settings = SimpleNamespace(gib_site_base_url="https://gib.gov.tr")

    async def post_json(
        self, path: str, *, body: dict[str, Any], params: dict[str, Any], use_cache: bool = True
    ) -> dict[str, Any]:
        assert path.endswith("vergiTakvimi/specification/listAll")
        return {
            "status": 200,
            "resultContainer": [
                {
                    "id": 1,
                    "title": self.title,
                    "description": "Haziran 2026 KDV",
                    "startdate": "2026-07-01T00:00:00",
                    "stopdate": "2026-07-27T00:00:00",
                    "taxType": "Katma Deger Vergisi",
                    "periodDescription": "Haziran 2026",
                    "subject": "Beyan ve Odeme",
                },
                {
                    "id": 2,
                    "title": "Motorlu Tasitlar Vergisi",
                    "description": "Ikinci taksit",
                    "startdate": "2026-07-01T00:00:00",
                    "stopdate": "2026-07-31T00:00:00",
                    "taxType": "Motorlu Tasitlar Vergisi",
                    "periodDescription": "2026 ikinci taksit",
                    "subject": "Odeme",
                },
            ],
        }


@pytest.mark.anyio
async def test_calendar_filters_deadlines_and_generates_ics() -> None:
    result = await vergi_takvimi_getir(
        date(2026, 7, 20),
        date(2026, 7, 28),
        vergi_turu="katma deger",
        ics_olustur=True,
        client=FakeCalendarClient(),  # type: ignore[arg-type]
    )

    assert result.toplam == 1
    assert result.etkinlikler[0].son_tarih == date(2026, 7, 27)
    assert result.ics is not None
    assert "BEGIN:VCALENDAR" in result.ics
    assert "DTSTART;VALUE=DATE:20260727" in result.ics


@pytest.mark.anyio
async def test_calendar_rejects_overlong_range() -> None:
    with pytest.raises(ValueError, match="366"):
        await vergi_takvimi_getir(
            date(2025, 1, 1),
            date(2026, 7, 1),
            client=FakeCalendarClient(),  # type: ignore[arg-type]
        )


@pytest.mark.anyio
async def test_ics_folds_long_utf8_titles_without_losing_text() -> None:
    client = FakeCalendarClient()
    client.title = "A" * 66 + "Ödeme günü " * 15 + "📅"
    result = await vergi_takvimi_getir(
        date(2026, 7, 27),
        date(2026, 7, 27),
        ics_olustur=True,
        client=client,  # type: ignore[arg-type]
    )

    assert result.ics is not None
    assert all(len(line.encode("utf-8")) <= 75 for line in result.ics.split("\r\n"))
    unfolded = result.ics.replace("\r\n ", "")
    assert f"SUMMARY:{client.title}\r\n" in unfolded
