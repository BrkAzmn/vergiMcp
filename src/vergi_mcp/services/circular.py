"""Resmi kanit paketinden halusinasyonsuz vergi sirkuleri iskeleti uretir."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

from pydantic import Field

from vergi_mcp.clients.gib import GibClient
from vergi_mcp.models import LEGAL_DISCLAIMER, SourceRef, StrictModel, WarningItem
from vergi_mcp.services.mevzuat import MevzuatItem, mevzuat_ara

_CIRCULAR_SOURCE_TYPES = ("teblig", "sirkuler", "cumhurbaskani_karari", "ozelge")


class CircularEvidence(StrictModel):
    belge_turu: str
    baslik: str
    tarih: date | None = None
    kanun_no: str | None = None
    belge_no: str | None = None
    alinti: str | None = None
    url: str


class CircularDraftResult(StrictModel):
    konu: str
    hedef_kitle: str
    taslak_markdown: str
    kanitlar: list[CircularEvidence]
    kaynaklar: list[SourceRef]
    olusturma_zamani: datetime
    uyarilar: list[WarningItem] = Field(default_factory=list)
    yasal_uyari: str = LEGAL_DISCLAIMER


async def sirkuler_taslagi_olustur(
    konu: str,
    *,
    hedef_kitle: str = "Sirket yonetimi ve ilgili is birimleri",
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    azami_kaynak: int = 12,
    client: GibClient | None = None,
) -> CircularDraftResult:
    """GIB belgelerini kanit olarak ekleyen, yoruma acik yerleri isaretli sirkuler taslagi kurar."""

    topic = " ".join(konu.split())
    audience = " ".join(hedef_kitle.split())
    if len(topic) < 2 or len(topic) > 200:
        raise ValueError("konu 2 ile 200 karakter arasinda olmalidir")
    if not audience or len(audience) > 200:
        raise ValueError("hedef_kitle 1 ile 200 karakter arasinda olmalidir")
    if not 1 <= azami_kaynak <= 30:
        raise ValueError("azami_kaynak 1 ile 30 arasinda olmalidir")
    end = bitis_tarihi or date.today()
    start = baslangic_tarihi or (end - timedelta(days=365))
    if start > end:
        raise ValueError("baslangic_tarihi bitis_tarihinden sonra olamaz")

    gib = client or GibClient()
    per_type = max(3, min(10, azami_kaynak))
    searches = await asyncio.gather(
        *(
            mevzuat_ara(
                topic,
                belge_turu=kind,  # type: ignore[arg-type]
                baslangic_tarihi=start,
                bitis_tarihi=end,
                limit=per_type,
                client=gib,
            )
            for kind in _CIRCULAR_SOURCE_TYPES
        )
    )
    raw_items = [item for result in searches for item in result.sonuclar]
    used_date_fallback = False
    if not raw_items and baslangic_tarihi is None and bitis_tarihi is None:
        fallback_searches = await asyncio.gather(
            *(
                mevzuat_ara(
                    topic,
                    belge_turu=kind,  # type: ignore[arg-type]
                    limit=per_type,
                    client=gib,
                )
                for kind in _CIRCULAR_SOURCE_TYPES
            )
        )
        raw_items = [item for result in fallback_searches for item in result.sonuclar]
        used_date_fallback = bool(raw_items)
    unique: dict[str, MevzuatItem] = {item.url: item for item in raw_items}
    items = sorted(
        unique.values(), key=lambda item: (item.tarih or date.min, item.id), reverse=True
    )[:azami_kaynak]
    evidence = [
        CircularEvidence(
            belge_turu=item.belge_turu_adi,
            baslik=item.baslik,
            tarih=item.tarih,
            kanun_no=item.kanun_no,
            belge_no=item.belge_no,
            alinti=item.ozet,
            url=item.url,
        )
        for item in items
    ]
    created_at = datetime.now(UTC)
    warnings: list[WarningItem] = [
        WarningItem(
            code="DRAFT_REQUIRES_REVIEW",
            message=(
                "Taslak, kaynak basliklari ve alintilarindan olusturuldu; hukuki sonuc ve "
                "sirkete ozel etki bolumleri uzman tarafindan tamamlanmalidir."
            ),
        )
    ]
    if used_date_fallback:
        warnings.append(
            WarningItem(
                code="HISTORICAL_SOURCE_FALLBACK",
                message=(
                    "Son 12 ayda sonuc bulunamadigi icin daha eski resmi belgeler kanit "
                    "olarak eklendi; guncel uygulanabilirlik ayrica dogrulanmalidir."
                ),
            )
        )
    if not evidence:
        warnings.append(
            WarningItem(
                code="NO_EVIDENCE_FOUND",
                message="Konu icin secilen tarih araliginda GIB kaynagi bulunamadi.",
                severity="error",
            )
        )
    sources = [
        SourceRef(
            title=item.baslik,
            url=item.url,
            accessed_at=created_at,
            effective_date=item.tarih,
        )
        for item in items
    ]
    rendered_start = min(
        (item.tarih for item in items if item.tarih is not None),
        default=start,
    )
    return CircularDraftResult(
        konu=topic,
        hedef_kitle=audience,
        taslak_markdown=_render_markdown(
            topic, audience, rendered_start, end, evidence, created_at
        ),
        kanitlar=evidence,
        kaynaklar=sources,
        olusturma_zamani=created_at,
        uyarilar=warnings,
    )


def _render_markdown(
    topic: str,
    audience: str,
    start: date,
    end: date,
    evidence: list[CircularEvidence],
    created_at: datetime,
) -> str:
    lines = [
        f"# [TASLAK] {topic}",
        "",
        f"**Taslak tarihi:** {created_at.date().isoformat()}",
        f"**Hedef kitle:** {audience}",
        f"**Incelenen donem:** {start.isoformat()} - {end.isoformat()}",
        "",
        "## Yonetici ozeti",
        "",
        (
            f"GIB'in resmi kaynaklarinda **{topic}** konusunda {len(evidence)} belge "
            "tespit edilmistir. Asagidaki metin bir kanit ve inceleme taslagidir; "
            "duzenlemenin sirkete etkisi uzman onayi olmadan kesinlestirilmemelidir."
        ),
        "",
        "## Tespit edilen resmi duzenlemeler",
        "",
    ]
    if evidence:
        for index, item in enumerate(evidence, 1):
            metadata = " · ".join(
                part
                for part in (
                    item.belge_turu,
                    item.tarih.isoformat() if item.tarih else None,
                    f"Kanun No: {item.kanun_no}" if item.kanun_no else None,
                    f"Belge No: {item.belge_no}" if item.belge_no else None,
                )
                if part
            )
            lines.extend(
                [
                    f"### {index}. {item.baslik}",
                    "",
                    metadata,
                    "",
                    item.alinti or "[Belge metni acilarak ilgili hukum dogrulanmalidir.]",
                    "",
                    f"Kaynak: [{item.url}]({item.url})",
                    "",
                ]
            )
    else:
        lines.extend(
            ["[Resmi kaynak bulunamadi; arama terimi ve tarih araligi kontrol edilmeli.]", ""]
        )

    lines.extend(
        [
            "## Sirket acisindan degerlendirme",
            "",
            "- **Kapsama giren sirket/islemler:** [Uzman tarafindan doldurulacak]",
            "- **Yururluk tarihi ve gecis kurallari:** [Resmi metinden dogrulanacak]",
            "- **Vergisel/mali etki:** [Hesaplama ve orneklemle belirlenecek]",
            "- **Sistem ve surec etkisi:** [ERP, faturalama ve beyan surecleri incelenecek]",
            "- **Belirsizlikler:** [Ozelge, sirkuler veya uzman gorusu gerektiren noktalar]",
            "",
            "## Onerilen aksiyonlar",
            "",
            "- [ ] Ilgili resmi metinlerin tam metnini ve yururluk durumunu teyit et.",
            "- [ ] Etkilenen islem, urun, musteri ve tedarikci gruplarini belirle.",
            "- [ ] Muhasebe, ERP, fatura ve beyan kurallarini test et.",
            "- [ ] Gerekli ic kontrol ve dokumantasyon degisikliklerini tamamla.",
            "- [ ] Vergi uzmani/hukuk birimi onayini al.",
            "",
            "## Onemli not",
            "",
            LEGAL_DISCLAIMER,
        ]
    )
    return "\n".join(lines)
