"""GIB'in canli vergi takvimini sorgulayan servis."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import Field

from vergi_mcp.clients.gib import GibClient
from vergi_mcp.models import LEGAL_DISCLAIMER, SourceRef, StrictModel, WarningItem

DateMode = Literal["son_tarih", "aktif_aralik"]


class TaxCalendarEvent(StrictModel):
    id: int
    baslik: str
    aciklama: str
    baslangic_tarihi: date
    son_tarih: date
    vergi_turu: str | None = None
    donem: str | None = None
    konu: str | None = None
    kaynak_url: str


class TaxCalendarResult(StrictModel):
    baslangic_tarihi: date
    bitis_tarihi: date
    tarih_alani: DateMode
    etkinlikler: list[TaxCalendarEvent]
    toplam: int
    alinti_zamani: datetime
    kaynak: SourceRef
    ics: str | None = None
    stale: bool = False
    uyarilar: list[WarningItem] = Field(default_factory=list)
    yasal_uyari: str = LEGAL_DISCLAIMER


async def vergi_takvimi_getir(
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    *,
    vergi_turu: str | None = None,
    konu: str | None = None,
    tarih_alani: DateMode = "son_tarih",
    limit: int = 100,
    ics_olustur: bool = False,
    client: GibClient | None = None,
) -> TaxCalendarResult:
    """Canli GIB kaynagindan beyan, odeme ve belge yukleme tarihlerini getirir."""

    start = baslangic_tarihi or date.today()
    end = bitis_tarihi or (start + timedelta(days=30))
    if start > end:
        raise ValueError("baslangic_tarihi bitis_tarihinden sonra olamaz")
    if end - start > timedelta(days=366):
        raise ValueError("Tek sorguda en fazla 366 gunluk takvim araligi alinabilir")
    if not 1 <= limit <= 500:
        raise ValueError("limit 1 ile 500 arasinda olmalidir")

    gib = client or GibClient()
    payload = await gib.post_json(
        "gibportal/vergiTakvimi/specification/listAll",
        body={
            "searchRequestListDTOS": [
                {
                    "column": "startdate",
                    "value": f"{end.isoformat()}T23:59:59",
                    "operation": "LESS_THAN",
                    "joinTable": "subject",
                    "formatDate": True,
                    "formatBoolean": False,
                },
                {
                    "column": "stopdate",
                    "value": f"{start.isoformat()}T00:00:00",
                    "operation": "GREATER_THAN",
                    "joinTable": "subject",
                    "formatDate": True,
                    "formatBoolean": False,
                },
            ],
            "globalOperator": "AND",
        },
        params={
            "page": 0,
            "size": 500,
            "sortFieldName": "stopdate",
            "sortType": "ASC",
        },
    )
    container = payload.get("resultContainer") or []
    raw_events = container if isinstance(container, list) else container.get("content", [])
    source_url = f"{gib.settings.gib_site_base_url}/vergi-takvimi?selectedDate={start.isoformat()}"
    events: list[TaxCalendarEvent] = []
    tax_filter = _normalize_filter(vergi_turu)
    subject_filter = _normalize_filter(konu)
    for raw in raw_events:
        if not isinstance(raw, dict):
            continue
        event = _normalize_event(raw, source_url)
        if event is None or not _date_matches(event, start, end, tarih_alani):
            continue
        if tax_filter and tax_filter not in (event.vergi_turu or "").casefold():
            continue
        searchable_subject = f"{event.konu or ''} {event.baslik} {event.aciklama}".casefold()
        if subject_filter and subject_filter not in searchable_subject:
            continue
        events.append(event)

    events.sort(key=lambda event: (event.son_tarih, event.baslangic_tarihi, event.id))
    events = events[:limit]
    fetched_at = datetime.now(UTC)
    warnings: list[WarningItem] = []
    if not events:
        warnings.append(
            WarningItem(
                code="NO_CALENDAR_EVENTS",
                message="Secilen aralik ve filtrelerde GIB takvim kaydi bulunamadi.",
                severity="info",
            )
        )
    return TaxCalendarResult(
        baslangic_tarihi=start,
        bitis_tarihi=end,
        tarih_alani=tarih_alani,
        etkinlikler=events,
        toplam=len(events),
        alinti_zamani=fetched_at,
        kaynak=SourceRef(
            title="GIB Vergi Takvimi",
            url=source_url,
            accessed_at=fetched_at,
        ),
        ics=_to_ics(events) if ics_olustur else None,
        uyarilar=warnings,
    )


def _normalize_event(raw: dict[str, Any], source_url: str) -> TaxCalendarEvent | None:
    start = _parse_date(raw.get("startdate"))
    stop = _parse_date(raw.get("stopdate"))
    if start is None or stop is None or raw.get("id") is None:
        return None
    return TaxCalendarEvent(
        id=int(raw["id"]),
        baslik=_clean(raw.get("title")) or "Vergi takvimi kaydi",
        aciklama=_clean(raw.get("description")),
        baslangic_tarihi=start,
        son_tarih=stop,
        vergi_turu=_clean(raw.get("taxType")) or None,
        donem=_clean(raw.get("periodDescription")) or None,
        konu=_clean(raw.get("subject")) or None,
        kaynak_url=source_url,
    )


def _date_matches(event: TaxCalendarEvent, start: date, end: date, mode: DateMode) -> bool:
    if mode == "son_tarih":
        return start <= event.son_tarih <= end
    return event.baslangic_tarihi <= end and event.son_tarih >= start


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _clean(value: Any) -> str:
    return " ".join(str(value or "").replace("\xa0", " ").split())


def _normalize_filter(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _to_ics(events: list[TaxCalendarEvent]) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Vergi MCP//GIB Vergi Takvimi//TR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for event in events:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:gib-vergi-takvimi-{event.id}@vergi-mcp",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{event.son_tarih.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{(event.son_tarih + timedelta(days=1)).strftime('%Y%m%d')}",
                f"SUMMARY:{_ics_escape(event.baslik)}",
                f"DESCRIPTION:{_ics_escape(event.aciklama)}",
                f"URL:{_ics_escape(event.kaynak_url)}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(_ics_fold(line) for line in lines) + "\r\n"


def _ics_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _ics_fold(line: str) -> str:
    """Fold at 75 octets including continuation whitespace (RFC 5545 §3.1)."""
    if len(line.encode("utf-8")) <= 75:
        return line

    parts: list[str] = []
    start = size = 0
    for index, character in enumerate(line):
        width = len(character.encode("utf-8"))
        if size + width > 75:
            parts.append(line[start:index])
            start = index
            size = 1  # Leading space on the continuation line.
        size += width
    parts.append(line[start:])
    return "\r\n ".join(parts)
