"""Vergi MCP sunucusu ve arac sozlesmeleri."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, date, datetime
from importlib.resources import files
from typing import Literal

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from vergi_mcp import __version__
from vergi_mcp.clients.gib import GibClient, GibClientError
from vergi_mcp.config import get_settings
from vergi_mcp.http_security import (
    is_loopback_host,
    secure_http_app,
    transport_security_for,
    validate_http_settings,
)
from vergi_mcp.models import LEGAL_DISCLAIMER, HealthResult
from vergi_mcp.services.calculations import (
    KDVCalculationResult,
    LateFeeCalculationResult,
    LateFeeRateTableResult,
    StopajCalculationResult,
)
from vergi_mcp.services.calculations import (
    gecikme_zammi_hesapla as calculate_late_fee,
)
from vergi_mcp.services.calculations import (
    gecikme_zammi_oranlari as list_late_fee_rates,
)
from vergi_mcp.services.calculations import (
    kdv_hesapla as calculate_vat,
)
from vergi_mcp.services.calculations import (
    stopaj_hesapla as calculate_withholding,
)
from vergi_mcp.services.calendar import TaxCalendarResult, vergi_takvimi_getir
from vergi_mcp.services.circular import (
    CircularDraftResult,
)
from vergi_mcp.services.circular import (
    sirkuler_taslagi_olustur as build_circular,
)
from vergi_mcp.services.invoice import (
    InvoiceInputError,
    InvoiceValidationResult,
    validate_invoice,
)
from vergi_mcp.services.mevzuat import (
    BelgeTuru,
    ChangesResult,
    MevzuatDocumentResult,
    MevzuatSearchResult,
)
from vergi_mcp.services.mevzuat import (
    mevzuat_ara as search_legislation,
)
from vergi_mcp.services.mevzuat import (
    mevzuat_belgesi_getir as fetch_legislation_document,
)
from vergi_mcp.services.mevzuat import (
    mevzuat_degisikliklerini_bul as find_legislation_changes,
)

logger = logging.getLogger(__name__)
settings = get_settings()

READ_ONLY_LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
READ_ONLY_EXTERNAL = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

mcp = FastMCP(
    "Turkiye Vergi MCP",
    instructions=(
        "Resmi GIB kaynaklarinda vergi mevzuati arar; KDV, stopaj ve gecikme zammi "
        "hesaplar; vergi takvimini getirir; yerel e-Fatura/CSV/XLSX dosyalarini "
        "matematiksel ve yapisal olarak denetler; kaynakli sirkuler taslagi hazirlar. "
        "Ciktilar bilgilendirme amaclidir ve hukuki gorus degildir."
    ),
    host=settings.http_host,
    port=settings.http_port,
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=transport_security_for(settings),
)


@mcp.custom_route(  # type: ignore[untyped-decorator]
    "/healthz", methods=["GET"], include_in_schema=False
)
async def healthz(_request: Request) -> JSONResponse:
    """Azure probe'lari icin dis servisten bagimsiz saglik endpoint'i."""

    return JSONResponse(
        {
            "status": "ok",
            "service": "vergi-mcp",
            "version": __version__,
        }
    )


@mcp.tool(title="Sunucu saglik kontrolu", annotations=READ_ONLY_LOCAL)
async def saglik_kontrolu(canli_gib_kontrolu: bool = False) -> HealthResult:
    """Sunucu surumunu ve istege bagli olarak GIB erisimini kontrol eder."""

    reachable = await GibClient().ping() if canli_gib_kontrolu else None
    status: Literal["ok", "degraded"] = "degraded" if reachable is False else "ok"
    return HealthResult(
        status=status,
        server_version=__version__,
        gib_reachable=reachable,
        checked_at=datetime.now(UTC),
        details={"transport_endpoint": "/mcp", "official_sources_only": True},
    )


@mcp.tool(title="Vergi mevzuatinda ara", annotations=READ_ONLY_EXTERNAL)
async def mevzuat_ara(
    sorgu: str,
    belge_turu: BelgeTuru = "tum",
    tam_ifade: bool = False,
    kanun_no: str | None = None,
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    sayfa: int = 0,
    limit: int = 10,
) -> MevzuatSearchResult:
    """Kanun, madde, teblig, sirkuler, ozelge ve diger GIB belgelerinde arama yapar."""

    try:
        return await search_legislation(
            sorgu,
            belge_turu,
            tam_ifade=tam_ifade,
            kanun_no=kanun_no,
            baslangic_tarihi=baslangic_tarihi,
            bitis_tarihi=bitis_tarihi,
            sayfa=sayfa,
            limit=limit,
        )
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="GIB ozelgelerinde ara", annotations=READ_ONLY_EXTERNAL)
async def ozelge_ara(
    sorgu: str,
    kanun_no: str | None = None,
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    tam_ifade: bool = False,
    limit: int = 10,
) -> MevzuatSearchResult:
    """Ozelgeleri konu, kanun numarasi ve tarih araligiyla arar."""

    try:
        return await search_legislation(
            sorgu,
            "ozelge",
            tam_ifade=tam_ifade,
            kanun_no=kanun_no,
            baslangic_tarihi=baslangic_tarihi,
            bitis_tarihi=bitis_tarihi,
            limit=limit,
        )
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="GIB mevzuat belgesini getir", annotations=READ_ONLY_EXTERNAL)
async def mevzuat_belgesi_getir(
    url: str,
    azami_karakter: int = 30_000,
) -> MevzuatDocumentResult:
    """Arama sonucundaki resmi GIB URL'sini temiz tam metin olarak getirir."""

    try:
        return await fetch_legislation_document(url, azami_karakter=azami_karakter)
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Vergi mevzuati degisikliklerini bul", annotations=READ_ONLY_EXTERNAL)
async def mevzuat_degisikliklerini_bul(
    baslangic_tarihi: date,
    bitis_tarihi: date | None = None,
    belge_turleri: list[str] | None = None,
    limit: int = 100,
) -> ChangesResult:
    """Teblig, sirkuler, karar, yonetmelik ve ozelgeleri tarih araliginda tarar."""

    try:
        return await find_legislation_changes(
            baslangic_tarihi,
            bitis_tarihi,
            belge_turleri=belge_turleri,
            limit=limit,
        )
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="KDV ve KDV tevkifati hesapla", annotations=READ_ONLY_LOCAL)
def kdv_hesapla(
    tutar: str,
    kdv_orani: str = "20",
    tutar_tipi: Literal["haric", "dahil"] = "haric",
    tevkifat_payi: int | None = None,
    tevkifat_paydasi: int | None = None,
) -> KDVCalculationResult:
    """KDV haric/dahil tutari ve verilirse KDV tevkifatini Decimal ile hesaplar."""

    try:
        return calculate_vat(tutar, kdv_orani, tutar_tipi, tevkifat_payi, tevkifat_paydasi)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Stopaj hesapla", annotations=READ_ONLY_LOCAL)
def stopaj_hesapla(
    tutar: str,
    stopaj_orani: str,
    tutar_tipi: Literal["brut", "net"] = "brut",
    kdv_orani: str | None = None,
) -> StopajCalculationResult:
    """Kullanici tarafindan verilen oranla brut/net stopaj ve opsiyonel KDV hesaplar."""

    try:
        return calculate_withholding(tutar, stopaj_orani, tutar_tipi, kdv_orani)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Gecikme zammi oranlarini getir", annotations=READ_ONLY_LOCAL)
def gecikme_zammi_oranlari() -> LateFeeRateTableResult:
    """Paketlenmis, yururluk tarihli resmi gecikme zammi oran tablosunu dondurur."""

    return list_late_fee_rates()


@mcp.tool(title="Gecikme zammi hesapla", annotations=READ_ONLY_LOCAL)
def gecikme_zammi_hesapla(
    ana_para: str,
    vade_tarihi: date,
    odeme_tarihi: date,
) -> LateFeeCalculationResult:
    """6183 kapsamindaki standart gecikme zammini tarihli oranlarla hesaplar."""

    try:
        return calculate_late_fee(ana_para, vade_tarihi, odeme_tarihi)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Canli vergi takvimini getir", annotations=READ_ONLY_EXTERNAL)
async def vergi_takvimi(
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    vergi_turu: str | None = None,
    konu: str | None = None,
    tarih_alani: Literal["son_tarih", "aktif_aralik"] = "son_tarih",
    limit: int = 100,
    ics_olustur: bool = False,
) -> TaxCalendarResult:
    """GIB'in canli beyan/odeme takvimini filtreler; istenirse ICS metni uretir."""

    try:
        return await vergi_takvimi_getir(
            baslangic_tarihi,
            bitis_tarihi,
            vergi_turu=vergi_turu,
            konu=konu,
            tarih_alani=tarih_alani,
            limit=limit,
            ics_olustur=ics_olustur,
        )
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="e-Fatura, CSV veya XLSX denetle", annotations=READ_ONLY_LOCAL)
def fatura_denetle(
    dosya_yolu: str | None = None,
    xml_icerigi: str | None = None,
    base64_xml: str | None = None,
) -> InvoiceValidationResult:
    """Yerel UBL-TR XML veya tabloyu disariya gondermeden yapisal/matematiksel denetler.

    Dosya yolu yalnizca ``VERGI_MCP_ALLOWED_INPUT_DIRS`` altinda olabilir. Bu arac
    tam GIB XSD/Schematron veya kriptografik imza dogrulamasi yaptigini iddia etmez.
    """

    try:
        return validate_invoice(
            raw_xml=xml_icerigi,
            base64_xml=base64_xml,
            file_path=dosya_yolu,
        )
    except (ValueError, InvoiceInputError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Kaynakli vergi sirkuleri taslagi olustur", annotations=READ_ONLY_EXTERNAL)
async def sirkuler_taslagi_olustur(
    konu: str,
    hedef_kitle: str = "Sirket yonetimi ve ilgili is birimleri",
    baslangic_tarihi: date | None = None,
    bitis_tarihi: date | None = None,
    azami_kaynak: int = 12,
) -> CircularDraftResult:
    """GIB kanitlarini ekleyen ve uzman inceleme alanlarini isaretleyen Markdown taslagi kurar."""

    try:
        return await build_circular(
            konu,
            hedef_kitle=hedef_kitle,
            baslangic_tarihi=baslangic_tarihi,
            bitis_tarihi=bitis_tarihi,
            azami_kaynak=azami_kaynak,
        )
    except (ValueError, GibClientError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(title="Resmi kaynak katalogunu getir", annotations=READ_ONLY_LOCAL)
def resmi_kaynaklari_listele() -> dict[str, object]:
    """Sunucunun kullandigi resmi birincil kaynaklari ve kapsam notlarini listeler."""

    return {
        "as_of": date.today().isoformat(),
        "sources": _official_sources(),
        "disclaimer": LEGAL_DISCLAIMER,
    }


@mcp.resource("vergi://resmi-kaynaklar", mime_type="application/json")
def resmi_kaynaklar_resource() -> str:
    """Resmi veri kaynaklari katalogu."""

    return json.dumps(_official_sources(), ensure_ascii=False, indent=2)


@mcp.resource("vergi://oranlar/gecikme-zammi", mime_type="application/json")
def gecikme_oranlari_resource() -> str:
    """Surumlu gecikme zammi oran veri dosyasi."""

    return files("vergi_mcp.data").joinpath("tax_rates.json").read_text(encoding="utf-8")


@mcp.resource("vergi://yasal-uyari", mime_type="text/plain")
def yasal_uyari_resource() -> str:
    """Butun vergi araclari icin ortak kapsam siniri."""

    return LEGAL_DISCLAIMER


@mcp.prompt(title="Kaynakli vergi sirkuleri yaz")
def vergi_sirkuleri_yaz(konu: str, hedef_kitle: str = "Sirket yonetimi") -> str:
    """MCP istemcisinin kanitli ve temkinli sirkuler olusturmasi icin yonerge."""

    return f"""{konu!r} konusunda {hedef_kitle} icin bir vergi sirkuleri hazirla.

Once `sirkuler_taslagi_olustur` aracini cagir. Kritik bir hukmu yorumlamadan once ilgili
URL'yi `mevzuat_belgesi_getir` ile ac. Yalnizca arac sonucundaki resmi GIB kaynaklarina
dayan; kaynakta olmayan yururluk tarihi, oran, istisna veya sonuc uydurma. Kesin bilgi ile
uzman degerlendirmesi gereken hususlari ayir. Her maddede yakin kaynak baglantisi ver ve
metni "{LEGAL_DISCLAIMER}" notuyla bitir.
"""


def _official_sources() -> list[dict[str, str]]:
    return [
        {
            "name": "GIB Mevzuat Arama",
            "url": "https://gib.gov.tr/mevzuat/arama?tur=vergi-mevzuati",
            "usage": "Kanun, madde, teblig, sirkuler, karar ve ozelge arama",
        },
        {
            "name": "GIB Vergi Takvimi",
            "url": "https://gib.gov.tr/vergi-takvimi",
            "usage": "Canli beyan, odeme ve yukleme son tarihleri",
        },
        {
            "name": "GIB Guncel KDV Oranlari",
            "url": (
                "https://cdn.gib.gov.tr/api/gibportal-file/file/getFileResources?"
                "objectKey=arsiv%2Fyardim-kaynaklar%2Fyararli-bilgiler%2Fkdv-oranlari.pdf"
            ),
            "usage": "Genel KDV oranlari ve ekli listeler",
        },
        {
            "name": "GIB Kismi Tevkifat Oranlari",
            "url": (
                "https://cdn.gib.gov.tr/api/gibportal-file/file/getFileResources?"
                "objectKey=arsiv%2Fyardim-kaynaklar%2Fyararli-bilgiler%2F"
                "kdvde-kismi-tevkifat-uygulamasinda-tevkifat-oranlari.pdf"
            ),
            "usage": "KDV kismi tevkifat tablosu",
        },
        {
            "name": "GIB Gecikme Zammi Oranlari",
            "url": (
                "https://cdn.gib.gov.tr/api/gibportal-file/file/getFileResources?"
                "objectKey=arsiv%2Fyardim-kaynaklar%2Fyararli-bilgiler%2F"
                "gecikme-zammi-orani.pdf"
            ),
            "usage": "6183 sayili Kanun kapsamindaki tarihli aylik oranlar",
        },
        {
            "name": "GIB e-Fatura Mevzuati ve UBL-TR Paketleri",
            "url": "https://ebelge.gib.gov.tr/efaturamevzuat.html",
            "usage": "UBL-TR 1.2.1 kilavuz, XSD ve Schematron paketleri",
        },
    ]


def _configure_logging() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def main() -> None:
    """Yerel masaustu istemcileri icin stdio sunucusunu baslatir."""

    _configure_logging()
    mcp.run(transport="stdio")


def main_http() -> None:
    """Yerel veya API anahtariyla korunan Streamable HTTP sunucusunu baslatir."""

    _configure_logging()
    validate_http_settings(settings)
    if not is_loopback_host(settings.http_host) and not settings.allowed_hosts:
        logger.warning(
            "VERGI_MCP_ALLOWED_HOSTS ayarlanmadi; API anahtari etkin ancak Host "
            "allowlist korumasi devre disi"
        )
    app = secure_http_app(mcp.streamable_http_app(), settings)
    uvicorn.run(
        app,
        host=settings.http_host,
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        proxy_headers=True,
        server_header=False,
    )


if __name__ == "__main__":
    main()
