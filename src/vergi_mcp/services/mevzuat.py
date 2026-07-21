"""GIB vergi mevzuati, sirkuler ve ozelge arama servisleri."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from pydantic import Field

from vergi_mcp.clients.gib import GibClient
from vergi_mcp.models import LEGAL_DISCLAIMER, SourceRef, StrictModel, WarningItem

BelgeTuru = Literal[
    "tum",
    "kanun",
    "madde",
    "gerekce",
    "cumhurbaskani_karari",
    "bkk",
    "yonetmelik",
    "teblig",
    "sirkuler",
    "ozelge",
    "ic_genelge",
    "genel_yazi",
]


@dataclass(frozen=True, slots=True)
class DocumentSpec:
    endpoint: str
    display_name: str
    path_segment: str
    date_fields: tuple[str, ...]
    number_fields: tuple[str, ...]
    sort_field: str
    sort_type: str = "DESC"


DOCUMENT_SPECS: dict[str, DocumentSpec] = {
    "kanun": DocumentSpec(
        "gibportal/mevzuat/kanunlarFromMadde",
        "Kanun",
        "",
        ("resmiGazeteTarih", "kanunKabulTarihi"),
        ("kanunNo",),
        "priority",
        "ASC",
    ),
    "madde": DocumentSpec(
        "gibportal/mevzuat/madde/list", "Madde", "madde", (), (), "priority", "ASC"
    ),
    "gerekce": DocumentSpec(
        "gibportal/mevzuat/gerekce/list", "Gerekce", "gerekce", (), (), "id", "ASC"
    ),
    "cumhurbaskani_karari": DocumentSpec(
        "gibportal/mevzuat/cbk/list",
        "Cumhurbaskani Karari",
        "cbk",
        ("resmiGazeteTarih",),
        ("no", "kararNo"),
        "resmiGazeteTarih",
    ),
    "bkk": DocumentSpec(
        "gibportal/mevzuat/bkk/list",
        "Bakanlar Kurulu Karari",
        "bkk",
        ("resmiGazeteTarih",),
        ("no", "kararNo"),
        "resmiGazeteTarih",
    ),
    "yonetmelik": DocumentSpec(
        "gibportal/mevzuat/yonetmelikler/list",
        "Yonetmelik",
        "yonetmelikler",
        ("resmiGazeteTarih",),
        ("resmiGazeteSayi",),
        "resmiGazeteTarih",
    ),
    "teblig": DocumentSpec(
        "gibportal/mevzuat/teblig/list",
        "Teblig",
        "teblig",
        ("resmiGazeteTarih", "tarih"),
        ("tebligNo", "resmiGazeteSayi"),
        "resmiGazeteTarih",
    ),
    "sirkuler": DocumentSpec(
        "gibportal/mevzuat/sirkuler/list",
        "Sirkuler",
        "sirkuler",
        ("sirkulerTarih", "tarih"),
        ("sirkulerNo", "no"),
        "sirkulerTarih",
    ),
    "ozelge": DocumentSpec(
        "gibportal/mevzuat/ozelge/list",
        "Ozelge",
        "ozelge",
        ("ozelgeTarih", "tarih"),
        ("ozelgeNo", "no"),
        "ozelgeTarih",
    ),
    "ic_genelge": DocumentSpec(
        "gibportal/mevzuat/icGenelge/list",
        "Ic Genelge",
        "icgenelge",
        ("tarih",),
        ("no",),
        "tarih",
    ),
    "genel_yazi": DocumentSpec(
        "gibportal/mevzuat/genelYazilar/list",
        "Genel Yazi",
        "genelyazilar",
        ("tarih",),
        ("no",),
        "tarih",
    ),
}

_RECENT_TYPES = (
    "cumhurbaskani_karari",
    "bkk",
    "yonetmelik",
    "teblig",
    "sirkuler",
    "ozelge",
    "ic_genelge",
    "genel_yazi",
)


class MevzuatItem(StrictModel):
    belge_turu: str
    belge_turu_adi: str
    id: int
    kanun_id: int | None = None
    kanun_no: str | None = None
    baslik: str
    belge_no: str | None = None
    tarih: date | None = None
    url: str
    ozet: str | None = None


class MevzuatSearchResult(StrictModel):
    sorgu: str
    belge_turu: str
    toplam_sonuc: int
    donen_sonuc: int
    sayfa: int
    sonuclar: list[MevzuatItem]
    alinti_zamani: datetime
    kaynak: SourceRef
    uyarilar: list[WarningItem] = Field(default_factory=list)
    yasal_uyari: str = LEGAL_DISCLAIMER


class MevzuatDocumentResult(StrictModel):
    url: str
    baslik: str | None = None
    icerik: str
    karakter_sayisi: int
    kirpildi: bool
    alinti_zamani: datetime
    kaynak: SourceRef
    yasal_uyari: str = LEGAL_DISCLAIMER


class ChangesResult(StrictModel):
    baslangic_tarihi: date
    bitis_tarihi: date
    degisiklikler: list[MevzuatItem]
    toplam: int
    alinti_zamani: datetime
    kaynak: SourceRef
    uyarilar: list[WarningItem] = Field(default_factory=list)
    yasal_uyari: str = LEGAL_DISCLAIMER


async def mevzuat_ara(
    sorgu: str,
    belge_turu: BelgeTuru = "tum",
    *,
    tam_ifade: bool = False,
    kanun_no: str | None = None,
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    sayfa: int = 0,
    limit: int = 10,
    client: GibClient | None = None,
) -> MevzuatSearchResult:
    """GIB'in kamuya acik mevzuat servislerinde kaynakli arama yapar."""

    query = _normalize_query(sorgu)
    if not 1 <= limit <= 50:
        raise ValueError("limit 1 ile 50 arasinda olmalidir")
    if sayfa < 0 or sayfa > 100:
        raise ValueError("sayfa 0 ile 100 arasinda olmalidir")
    if baslangic_tarihi and bitis_tarihi and baslangic_tarihi > bitis_tarihi:
        raise ValueError("baslangic_tarihi bitis_tarihinden sonra olamaz")

    gib = client or GibClient()
    requested_types = list(DOCUMENT_SPECS) if belge_turu == "tum" else [belge_turu]
    semaphore = asyncio.Semaphore(2)

    async def limited_search(kind: str) -> tuple[list[MevzuatItem], int]:
        async with semaphore:
            return await _search_one(
                gib,
                kind,
                query,
                exact=tam_ifade,
                kanun_no=kanun_no,
                start_date=baslangic_tarihi,
                end_date=bitis_tarihi,
                page=sayfa,
                size=limit,
            )

    batches = await asyncio.gather(*(limited_search(kind) for kind in requested_types))
    items = [item for batch, _ in batches for item in batch]
    total = sum(batch_total for _, batch_total in batches)
    items.sort(key=lambda item: _relevance_key(item, query), reverse=True)
    items = items[:limit]
    fetched_at = datetime.now(UTC)
    warnings: list[WarningItem] = []
    if belge_turu == "tum" and sayfa > 0:
        warnings.append(
            WarningItem(
                code="COMBINED_PAGINATION",
                message="Tum belge turlerinde sayfalama her kaynak turune ayri uygulanmistir.",
                severity="info",
            )
        )
    return MevzuatSearchResult(
        sorgu=query,
        belge_turu=belge_turu,
        toplam_sonuc=total,
        donen_sonuc=len(items),
        sayfa=sayfa,
        sonuclar=items,
        alinti_zamani=fetched_at,
        kaynak=SourceRef(
            title="GIB Mevzuat Arama",
            url=f"{gib.settings.gib_site_base_url}/mevzuat/arama?tur=vergi-mevzuati",
            accessed_at=fetched_at,
        ),
        uyarilar=warnings,
    )


async def mevzuat_belgesi_getir(
    url: str,
    *,
    azami_karakter: int = 30_000,
    client: GibClient | None = None,
) -> MevzuatDocumentResult:
    """Bir GIB belge sayfasini temiz metin olarak getirir."""

    if not 1_000 <= azami_karakter <= 100_000:
        raise ValueError("azami_karakter 1000 ile 100000 arasinda olmalidir")
    gib = client or GibClient()
    kind, document_id = _parse_document_url(url)
    if kind == "kanun":
        title, full_content = await _fetch_law_document(gib, document_id)
    else:
        spec = DOCUMENT_SPECS[kind]
        detail_base = spec.endpoint.removesuffix("/list")
        params: dict[str, Any] = (
            {"maddeId": document_id, "status": 2}
            if kind == "madde"
            else {"id": document_id}
        )
        payload = await gib.get_json(f"{detail_base}/findById", params=params)
        raw = payload.get("resultContainer") or {}
        if not isinstance(raw, dict) or raw.get("id") is None:
            raise ValueError("GIB belge servisi kaydi bulamadi")
        title = _clean_text(str(raw.get("title") or spec.display_name))
        html_parts = [
            str(raw.get(field) or "")
            for field in ("summary", "bolum", "description")
            if raw.get(field)
        ]
        clean_body = _html_to_text("\n".join(html_parts))
        full_content = "\n".join(part for part in (title, clean_body) if part)

    was_truncated = len(full_content) > azami_karakter
    content = full_content[:azami_karakter]
    fetched_at = datetime.now(UTC)
    return MevzuatDocumentResult(
        url=url,
        baslik=title,
        icerik=content,
        karakter_sayisi=len(content),
        kirpildi=was_truncated,
        alinti_zamani=fetched_at,
        kaynak=SourceRef(title=title or "GIB Mevzuat Belgesi", url=url, accessed_at=fetched_at),
    )


def _parse_document_url(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Gecersiz GIB belge URL'si") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"gib.gov.tr", "www.gib.gov.tr"}
        or port not in {None, 443}
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Yalnizca resmi GIB mevzuat baglantilari okunabilir")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) == 3 and parts[:2] == ["mevzuat", "kanun"]:
        kind = "kanun"
        raw_id = parts[2]
    elif len(parts) == 5 and parts[:2] == ["mevzuat", "kanun"]:
        segment_to_kind = {
            spec.path_segment.casefold(): document_kind
            for document_kind, spec in DOCUMENT_SPECS.items()
            if spec.path_segment
        }
        kind = segment_to_kind.get(parts[3].casefold(), "")
        raw_id = parts[4]
    else:
        raise ValueError("Gecersiz GIB mevzuat belge yolu")
    if kind not in DOCUMENT_SPECS:
        raise ValueError("Desteklenmeyen GIB belge turu")
    try:
        document_id = int(raw_id)
    except ValueError as exc:
        raise ValueError("GIB belge kimligi sayisal olmalidir") from exc
    if document_id <= 0:
        raise ValueError("GIB belge kimligi pozitif olmalidir")
    return kind, document_id


async def _fetch_law_document(client: GibClient, law_id: int) -> tuple[str, str]:
    law_payload = await client.post_json(
        "gibportal/mevzuat/kanun/listPublish",
        body={"id": law_id, "status": 2, "deleted": False},
        params={"page": 0, "size": 1, "sortFieldName": "id", "sortType": "DESC"},
    )
    law_container = law_payload.get("resultContainer") or {}
    if isinstance(law_container, dict) and "content" in law_container:
        law_items = law_container.get("content") or []
        law = law_items[0] if law_items else {}
    else:
        law = law_container
    if not isinstance(law, dict) or law.get("id") is None:
        raise ValueError("GIB kanun kaydi bulunamadi")
    title = _clean_text(str(law.get("title") or f"Kanun {law_id}"))

    articles_payload = await client.get_json(
        "gibportal/mevzuat/madde/findByKanunId",
        params={
            "kanunId": law_id,
            "status": 2,
            "page": 0,
            "size": 5_000,
            "sortFieldName": "id",
            "sortType": "ASC",
        },
    )
    container = articles_payload.get("resultContainer") or []
    articles = container.get("content", []) if isinstance(container, dict) else container
    sections = [title]
    for article in articles:
        if not isinstance(article, dict):
            continue
        section_html = "\n".join(
            str(article.get(field) or "") for field in ("bolum", "title", "description")
        )
        section = _html_to_text(section_html)
        if section:
            sections.append(section)
    return title, "\n\n".join(sections)


async def mevzuat_degisikliklerini_bul(
    baslangic_tarihi: date,
    bitis_tarihi: date | None = None,
    *,
    belge_turleri: list[str] | None = None,
    limit: int = 100,
    client: GibClient | None = None,
) -> ChangesResult:
    """Tarihli GIB belgelerini tarayarak yeni duzenlemeleri listeler."""

    end_date = bitis_tarihi or date.today()
    if baslangic_tarihi > end_date:
        raise ValueError("baslangic_tarihi bitis_tarihinden sonra olamaz")
    if end_date - baslangic_tarihi > timedelta(days=366):
        raise ValueError("Tek sorguda en fazla 366 gunluk aralik taranabilir")
    if not 1 <= limit <= 200:
        raise ValueError("limit 1 ile 200 arasinda olmalidir")
    kinds = belge_turleri or list(_RECENT_TYPES)
    invalid = sorted(set(kinds) - set(_RECENT_TYPES))
    if invalid:
        raise ValueError(f"Tarih alanina sahip olmayan/gecersiz belge turu: {', '.join(invalid)}")

    gib = client or GibClient()
    semaphore = asyncio.Semaphore(2)

    async def fetch_kind(kind: str) -> tuple[list[MevzuatItem], int]:
        async with semaphore:
            return await _search_one(
                gib,
                kind,
                "",
                exact=False,
                kanun_no=None,
                start_date=baslangic_tarihi,
                end_date=end_date,
                page=0,
                size=min(50, limit),
            )

    batches = await asyncio.gather(*(fetch_kind(kind) for kind in kinds))
    items = [
        item
        for batch, _ in batches
        for item in batch
        if item.tarih is not None and baslangic_tarihi <= item.tarih <= end_date
    ]
    deduplicated = {(item.belge_turu, item.id): item for item in items}
    sorted_items = sorted(
        deduplicated.values(), key=lambda item: (item.tarih or date.min, item.id), reverse=True
    )
    warnings: list[WarningItem] = []
    if any(total > min(50, limit) for _, total in batches):
        warnings.append(
            WarningItem(
                code="SOURCE_WINDOW_LIMIT",
                message=(
                    "Bazi belge turlerinde kaynak sonucu tarama penceresini asti; "
                    "dar bir tarih araligiyla tekrar sorgulayin."
                ),
            )
        )
    sorted_items = sorted_items[:limit]
    fetched_at = datetime.now(UTC)
    return ChangesResult(
        baslangic_tarihi=baslangic_tarihi,
        bitis_tarihi=end_date,
        degisiklikler=sorted_items,
        toplam=len(sorted_items),
        alinti_zamani=fetched_at,
        kaynak=SourceRef(
            title="GIB Vergi Mevzuatina Yeni Eklenenler",
            url=f"{gib.settings.gib_site_base_url}/mevzuat",
            accessed_at=fetched_at,
        ),
        uyarilar=warnings,
    )


async def _search_one(
    client: GibClient,
    kind: str,
    query: str,
    *,
    exact: bool,
    kanun_no: str | None,
    start_date: date | None,
    end_date: date | None,
    page: int,
    size: int,
) -> tuple[list[MevzuatItem], int]:
    spec = DOCUMENT_SPECS[kind]
    term = f'"{query}"' if exact and query else query
    body: dict[str, Any] = {"status": 2, "deleted": False, "ktype": 99}
    if kind == "kanun":
        body = {"ktype": 99}
    if term:
        body.update({"title": term, "kanunNo": term, "description": term})
    if kanun_no:
        body["kanunNo"] = str(kanun_no).strip()
    if kind == "ozelge":
        if start_date:
            body["ozelgeStartDate"] = f"{start_date.isoformat()}T00:00:00"
        if end_date:
            body["ozelgeEndDate"] = f"{end_date.isoformat()}T23:59:59"

    payload = await client.post_json(
        spec.endpoint,
        body=body,
        params={
            "page": page,
            "size": size,
            "sortFieldName": spec.sort_field,
            "sortType": spec.sort_type,
        },
    )
    container = payload.get("resultContainer") or {}
    if isinstance(container, list):
        raw_items = container
        total = len(raw_items)
    elif isinstance(container, dict):
        raw_items = container.get("content") or []
        total = int(container.get("totalElements") or len(raw_items))
    else:
        raw_items = []
        total = 0
    items = [
        _normalize_item(kind, cast(dict[str, Any], raw), client.settings.gib_site_base_url, query)
        for raw in raw_items
        if isinstance(raw, dict) and raw.get("id") is not None
    ]
    if start_date or end_date:
        items = [
            item
            for item in items
            if item.tarih is None
            or ((start_date is None or item.tarih >= start_date)
            and (end_date is None or item.tarih <= end_date))
        ]
    return items, total


def _normalize_item(kind: str, raw: dict[str, Any], site_base: str, query: str) -> MevzuatItem:
    spec = DOCUMENT_SPECS[kind]
    item_id = int(raw["id"])
    kanun_id = _as_int(raw.get("kanunId"))
    raw_title = raw.get("title") or raw.get("kanunTitle") or f"{spec.display_name} {item_id}"
    title = _clean_text(str(raw_title))
    document_date = _first_date(raw, spec.date_fields)
    number = _first_string(raw, spec.number_fields)
    kanun_no = _first_string(raw, ("kanunNo",))
    description = str(raw.get("summary") or raw.get("description") or "")
    url = str(raw.get("siteLink") or "").strip()
    if not url:
        if kind == "kanun":
            url = f"{site_base}/mevzuat/kanun/{kanun_id or item_id}"
        elif kanun_id:
            url = f"{site_base}/mevzuat/kanun/{kanun_id}/{spec.path_segment}/{item_id}"
        else:
            url = f"{site_base}/mevzuat/arama?tur=vergi-mevzuati"
    elif url.startswith("/"):
        url = f"{site_base}{url}"
    return MevzuatItem(
        belge_turu=kind,
        belge_turu_adi=spec.display_name,
        id=item_id,
        kanun_id=kanun_id,
        kanun_no=kanun_no,
        baslik=title,
        belge_no=number,
        tarih=document_date,
        url=url,
        ozet=_make_excerpt(description, query) or None,
    )


def _normalize_query(value: str) -> str:
    query = " ".join(value.strip().split())
    if len(query) < 2:
        raise ValueError("sorgu en az 2 karakter olmalidir")
    if len(query) > 200:
        raise ValueError("sorgu en fazla 200 karakter olabilir")
    return query


def _clean_text(value: str) -> str:
    if "<" in value and ">" in value:
        value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    return _collapse_whitespace(value)


def _html_to_text(value: str) -> str:
    if not value:
        return ""
    soup = BeautifulSoup(value, "html.parser")
    for unwanted in soup.select("script, style, noscript, svg"):
        unwanted.decompose()
    return _collapse_whitespace(soup.get_text("\n", strip=True), preserve_lines=True)


def _make_excerpt(html: str, query: str, max_chars: int = 600) -> str:
    if not html:
        return ""
    text = _clean_text(html)
    if len(text) <= max_chars:
        return text
    needle = query.strip('"\' ').casefold()
    position = text.casefold().find(needle) if needle else 0
    start = max(0, position - max_chars // 3) if position >= 0 else 0
    end = min(len(text), start + max_chars)
    prefix = "..." if start else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _collapse_whitespace(value: str, *, preserve_lines: bool = False) -> str:
    if not preserve_lines:
        return re.sub(r"\s+", " ", value).strip()
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def _first_string(raw: dict[str, Any], fields: tuple[str, ...]) -> str | None:
    for field in fields:
        value = raw.get(field)
        if value not in {None, ""}:
            return _clean_text(str(value))
    return None


def _first_date(raw: dict[str, Any], fields: tuple[str, ...]) -> date | None:
    for field in fields:
        parsed = _parse_date(raw.get(field))
        if parsed:
            return parsed
    return None


def _parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        for pattern in ("%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text[:10], pattern).date()
            except ValueError:
                continue
    return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _relevance_key(item: MevzuatItem, query: str) -> tuple[int, date, int]:
    query_folded = query.casefold()
    title_folded = item.baslik.casefold()
    score = 0
    if title_folded == query_folded:
        score += 100
    elif query_folded in title_folded:
        score += 60
    score += sum(5 for token in query_folded.split() if token in title_folded)
    if item.kanun_no == query:
        score += 80
    return score, item.tarih or date.min, item.id
