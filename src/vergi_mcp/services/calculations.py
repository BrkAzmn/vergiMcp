# ruff: noqa: RUF001, RUF002
"""Vergi MCP için yan etkisiz ve ``Decimal`` tabanlı hesaplama servisi.

Bu modül oran seçiminin hukuki uygunluğuna karar vermez. KDV ve stopaj oranları
çağıran tarafından verilir; gecikme zammı oranları ise paketle birlikte gelen, tarihli
resmî GİB tablosundan okunur. Para sonuçları kuruşa ``ROUND_HALF_UP`` ile yuvarlanır.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from functools import lru_cache
from importlib.resources import files
from typing import Literal, TypeAlias

from pydantic import Field

from vergi_mcp.models import LEGAL_DISCLAIMER, SourceRef, StrictModel, WarningItem

DecimalLike: TypeAlias = Decimal | int | float | str
DateLike: TypeAlias = date | datetime | str

_MONEY = Decimal("0.01")
_PERCENT_DIVISOR = Decimal("100")
_DAYS_IN_LEGAL_MONTH = Decimal("30")
_DAILY_COEFFICIENT_STEP = Decimal("0.000001")


class CalculationResult(StrictModel):
    """Tüm hesaplama sonuçlarındaki ortak denetim alanları."""

    para_birimi: Literal["TRY"] = "TRY"
    varsayimlar: list[str] = Field(default_factory=list)
    kaynaklar: list[SourceRef] = Field(default_factory=list)
    uyarilar: list[WarningItem] = Field(default_factory=list)
    yasal_uyari: str = LEGAL_DISCLAIMER


class KDVCalculationResult(CalculationResult):
    """KDV ve varsa KDV tevkifatı hesaplama sonucu."""

    girilen_tutar: Decimal
    tutar_tipi: Literal["haric", "dahil"]
    kdv_orani_yuzde: Decimal
    matrah: Decimal
    hesaplanan_kdv: Decimal
    kdv_dahil_tutar: Decimal
    tevkifat_orani: str | None = None
    tevkif_edilen_kdv: Decimal
    saticinin_tahsil_edecegi_kdv: Decimal
    saticiya_odenecek_tutar: Decimal


class StopajCalculationResult(CalculationResult):
    """Brüt/net stopaj ve isteğe bağlı KDV hesaplama sonucu."""

    girilen_tutar: Decimal
    tutar_tipi: Literal["brut", "net"]
    stopaj_orani_yuzde: Decimal
    brut_tutar: Decimal
    stopaj_tutari: Decimal
    net_tutar: Decimal
    kdv_orani_yuzde: Decimal | None = None
    kdv_tutari: Decimal
    odeme_tutari: Decimal


class LateFeeRate(StrictModel):
    """Belirli bir tarih aralığında geçerli aylık gecikme zammı oranı."""

    yururluk_baslangici: date
    yururluk_sonu: date | None = None
    aylik_oran_yuzde: Decimal
    dayanak: str


class LateFeeRateTableResult(CalculationResult):
    """Paket içindeki tarihsel gecikme zammı oran tablosu."""

    kapsama_baslangici: date
    gunluk_hesap_baslangici: date
    asgari_gecikme_zammi: Decimal
    oranlar: list[LateFeeRate]


class LateFeePeriod(StrictModel):
    """Gecikme zammı hesabındaki denetlenebilir bir dönem satırı."""

    baslangic_tarihi: date
    bitis_tarihi: date
    hesaplama_tipi: Literal["aylik", "gunluk"]
    gun_sayisi: int
    ay_sayisi: int = 0
    aylik_oran_yuzde: Decimal
    gunluk_katsayi: Decimal | None = None
    tutar: Decimal
    dayanak: str
    aciklama: str


class LateFeeCalculationResult(CalculationResult):
    """6183 sayılı Kanunun 51. maddesine göre gecikme zammı sonucu."""

    ana_para: Decimal
    vade_tarihi: date
    odeme_tarihi: date
    geciken_gun_sayisi: int
    aylik_hesaplanan_donem_sayisi: int
    gunluk_hesaplanan_gun_sayisi: int
    hesaplanan_gecikme_zammi: Decimal
    uygulanacak_gecikme_zammi: Decimal
    asgari_tutar_uygulandi: bool
    toplam_borc: Decimal
    donemler: list[LateFeePeriod] = Field(default_factory=list)


class _RateSource(StrictModel):
    title: str
    url: str
    publisher: str


class _RateRecord(StrictModel):
    effective_from: date
    effective_to: date | None
    monthly_rate_percent: Decimal
    instrument: str


class _RateData(StrictModel):
    schema_version: int
    currency: Literal["TRY"]
    coverage_start: date
    daily_calculation_start: date
    minimum_late_fee: Decimal
    sources: list[_RateSource]
    late_fee_monthly_rates: list[_RateRecord]


_KDV_SOURCES = [
    SourceRef(
        title="3065 sayılı Katma Değer Vergisi Kanunu",
        url="https://www.mevzuat.gov.tr/mevzuatmetin/1.5.3065.pdf",
        publisher="T.C. Cumhurbaşkanlığı Mevzuat Bilgi Sistemi",
    )
]

_STOPAJ_SOURCES = [
    SourceRef(
        title="193 sayılı Gelir Vergisi Kanunu",
        url="https://www.mevzuat.gov.tr/mevzuatmetin/1.4.193.pdf",
        publisher="T.C. Cumhurbaşkanlığı Mevzuat Bilgi Sistemi",
    ),
    SourceRef(
        title="5520 sayılı Kurumlar Vergisi Kanunu",
        url="https://www.mevzuat.gov.tr/mevzuatmetin/1.5.5520.pdf",
        publisher="T.C. Cumhurbaşkanlığı Mevzuat Bilgi Sistemi",
    ),
]


def _copy_sources(sources: Iterable[SourceRef]) -> list[SourceRef]:
    """Sonuçlar arasında değiştirilebilir kaynak nesnesi paylaşılmasını önle."""

    return [source.model_copy(deep=True) for source in sources]


def _to_decimal(value: DecimalLike, field_name: str) -> Decimal:
    """Sayısal girdiyi ikili kayan nokta artığı oluşturmadan Decimal'a dönüştür."""

    if isinstance(value, bool):
        raise ValueError(f"{field_name} sayısal bir değer olmalıdır")
    try:
        converted = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_name} geçerli bir sayı olmalıdır") from exc
    if not converted.is_finite():
        raise ValueError(f"{field_name} sonlu bir sayı olmalıdır")
    return converted


def _to_date(value: DateLike, field_name: str) -> date:
    """ISO-8601 metnini veya tarih nesnesini saat bilgisi olmadan normalize et."""

    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} YYYY-AA-GG biçiminde geçerli bir tarih olmalıdır") from exc


def _money(value: Decimal) -> Decimal:
    """Bir para tutarını ticari yuvarlama ile kuruşa getir."""

    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _validate_non_negative(value: Decimal, field_name: str) -> None:
    if value < 0:
        raise ValueError(f"{field_name} negatif olamaz")


def _validate_percent(
    value: Decimal,
    field_name: str,
    *,
    upper_inclusive: bool = True,
) -> None:
    upper_invalid = value > 100 if upper_inclusive else value >= 100
    if value < 0 or upper_invalid:
        operator = "0 ile 100 arasında" if upper_inclusive else "0 dahil, 100 hariç"
        raise ValueError(f"{field_name} {operator} olmalıdır")


def _normalize_kdv_amount_type(value: str) -> Literal["haric", "dahil"]:
    normalized = value.strip().lower().replace("ü", "u").replace("ı", "i").replace("ç", "c")
    if normalized in {"haric", "kdv_haric"}:
        return "haric"
    if normalized in {"dahil", "kdv_dahil"}:
        return "dahil"
    raise ValueError("tutar_tipi 'haric' veya 'dahil' olmalıdır")


def _normalize_stopaj_amount_type(value: str) -> Literal["brut", "net"]:
    normalized = value.strip().lower().replace("ü", "u")
    if normalized in {"brut", "net"}:
        return normalized  # type: ignore[return-value]
    raise ValueError("tutar_tipi 'brut' veya 'net' olmalıdır")


def kdv_hesapla(
    tutar: DecimalLike,
    kdv_orani: DecimalLike = Decimal("20"),
    tutar_tipi: str = "haric",
    tevkifat_payi: int | None = None,
    tevkifat_paydasi: int | None = None,
) -> KDVCalculationResult:
    """KDV hariç/dahil tutarı ve isteğe bağlı KDV tevkifatını hesapla.

    ``tevkifat_payi`` ve ``tevkifat_paydasi`` birlikte verilmelidir. Örneğin 5/10
    tevkifat için sırasıyla ``5`` ve ``10`` kullanılır. Tevkifat yalnızca
    hesaplanan KDV'ye uygulanır; matrahı değiştirmez.
    """

    amount = _to_decimal(tutar, "tutar")
    rate = _to_decimal(kdv_orani, "kdv_orani")
    _validate_non_negative(amount, "tutar")
    _validate_percent(rate, "kdv_orani")
    amount_type = _normalize_kdv_amount_type(tutar_tipi)

    if (tevkifat_payi is None) != (tevkifat_paydasi is None):
        raise ValueError("tevkifat_payi ve tevkifat_paydasi birlikte verilmelidir")
    if (
        tevkifat_payi is not None
        and (isinstance(tevkifat_payi, bool) or not isinstance(tevkifat_payi, int))
    ) or (
        tevkifat_paydasi is not None
        and (isinstance(tevkifat_paydasi, bool) or not isinstance(tevkifat_paydasi, int))
    ):
        raise ValueError("tevkifat payı ve paydası tam sayı olmalıdır")

    fraction = Decimal("0")
    fraction_text: str | None = None
    if tevkifat_payi is not None and tevkifat_paydasi is not None:
        if tevkifat_paydasi <= 0:
            raise ValueError("tevkifat_paydasi sıfırdan büyük olmalıdır")
        if tevkifat_payi < 0 or tevkifat_payi > tevkifat_paydasi:
            raise ValueError("tevkifat_payi 0 ile tevkifat_paydasi arasında olmalıdır")
        fraction = Decimal(tevkifat_payi) / Decimal(tevkifat_paydasi)
        fraction_text = f"{tevkifat_payi}/{tevkifat_paydasi}"

    with localcontext() as context:
        context.prec = 40
        entered = _money(amount)
        rate_ratio = rate / _PERCENT_DIVISOR
        if amount_type == "haric":
            base = entered
            vat = _money(base * rate_ratio)
            gross = base + vat
        else:
            gross = entered
            base = _money(gross / (Decimal("1") + rate_ratio))
            vat = gross - base

        withheld_vat = _money(vat * fraction)
        seller_vat = vat - withheld_vat
        seller_payment = base + seller_vat

    warnings = [
        WarningItem(
            code="ORAN_KULLANICI_GIRDISI",
            message=(
                "KDV oranı kullanıcı girdisidir; teslim veya hizmet için doğru oran ve "
                "istisna durumu ayrıca doğrulanmalıdır."
            ),
            severity="info",
        )
    ]
    if fraction_text is not None:
        warnings.append(
            WarningItem(
                code="TEVKIFAT_UYGUNLUGU",
                message=(
                    "Tevkifat kapsamı, sorumlu sıfatı ve oranı işlem türüne göre "
                    "değişir; bu hesaplama hukuki uygunluk kontrolü yapmaz."
                ),
            )
        )

    return KDVCalculationResult(
        girilen_tutar=entered,
        tutar_tipi=amount_type,
        kdv_orani_yuzde=rate,
        matrah=base,
        hesaplanan_kdv=vat,
        kdv_dahil_tutar=gross,
        tevkifat_orani=fraction_text,
        tevkif_edilen_kdv=withheld_vat,
        saticinin_tahsil_edecegi_kdv=seller_vat,
        saticiya_odenecek_tutar=seller_payment,
        varsayimlar=[
            "Para tutarları her hesap kaleminde kuruşa ROUND_HALF_UP ile yuvarlanmıştır.",
            "KDV dahil girdide matrah, toplam tutar / (1 + KDV oranı) ile ayrıştırılmıştır.",
            "Tevkifat varsa yalnızca hesaplanan KDV üzerinden uygulanmıştır.",
        ],
        kaynaklar=_copy_sources(_KDV_SOURCES),
        uyarilar=warnings,
    )


def stopaj_hesapla(
    tutar: DecimalLike,
    stopaj_orani: DecimalLike,
    tutar_tipi: str = "brut",
    kdv_orani: DecimalLike | None = None,
) -> StopajCalculationResult:
    """Brüt veya stopaj sonrası net tutardan genel stopaj hesabı yap.

    KDV oranı verilirse KDV, stopaj matrahı kabul edilen brüt tutar üzerinden
    hesaplanır ve alıcının satıcıya yapacağı ödeme ``net + KDV`` olur.
    """

    amount = _to_decimal(tutar, "tutar")
    withholding_rate = _to_decimal(stopaj_orani, "stopaj_orani")
    _validate_non_negative(amount, "tutar")
    _validate_percent(withholding_rate, "stopaj_orani", upper_inclusive=False)
    amount_type = _normalize_stopaj_amount_type(tutar_tipi)

    vat_rate: Decimal | None = None
    if kdv_orani is not None:
        vat_rate = _to_decimal(kdv_orani, "kdv_orani")
        _validate_percent(vat_rate, "kdv_orani")

    with localcontext() as context:
        context.prec = 40
        entered = _money(amount)
        withholding_ratio = withholding_rate / _PERCENT_DIVISOR
        if amount_type == "brut":
            gross = entered
            withholding = _money(gross * withholding_ratio)
            net = gross - withholding
        else:
            net = entered
            gross = _money(net / (Decimal("1") - withholding_ratio))
            withholding = gross - net

        vat = (
            _money(gross * vat_rate / _PERCENT_DIVISOR) if vat_rate is not None else Decimal("0.00")
        )
        payment = net + vat

    sources = _copy_sources(_STOPAJ_SOURCES)
    if vat_rate is not None:
        sources.extend(_copy_sources(_KDV_SOURCES))

    warnings = [
        WarningItem(
            code="ORAN_VE_MATRAH_KULLANICI_GIRDISI",
            message=(
                "Stopaj oranı ve matrahı kullanıcı girdisidir; gelir/kurumlar vergisi "
                "statüsü, işlem türü, istisna ve anlaşma hükümleri ayrıca kontrol edilmelidir."
            ),
        )
    ]
    if vat_rate is not None:
        warnings.append(
            WarningItem(
                code="KDV_MATRAHI_VARSAYIMI",
                message=(
                    "KDV'nin brüt stopaj matrahı üzerinden hesaplandığı varsayılmıştır; "
                    "işleme özgü farklı matrah veya KDV tevkifatı değerlendirilmemiştir."
                ),
            )
        )

    return StopajCalculationResult(
        girilen_tutar=entered,
        tutar_tipi=amount_type,
        stopaj_orani_yuzde=withholding_rate,
        brut_tutar=gross,
        stopaj_tutari=withholding,
        net_tutar=net,
        kdv_orani_yuzde=vat_rate,
        kdv_tutari=vat,
        odeme_tutari=payment,
        varsayimlar=[
            "Net tutar, brüt matrahtan stopajın indirilmesiyle bulunmuştur.",
            "KDV verilmişse satıcıya ödeme net tutar + KDV olarak hesaplanmıştır.",
            "Para tutarları her hesap kaleminde kuruşa ROUND_HALF_UP ile yuvarlanmıştır.",
        ],
        kaynaklar=sources,
        uyarilar=warnings,
    )


@lru_cache(maxsize=1)
def _load_rate_data() -> _RateData:
    """Paketlenmiş oran tablosunu oku ve tarih sürekliliğini doğrula."""

    resource = files("vergi_mcp.data").joinpath("tax_rates.json")
    data = _RateData.model_validate_json(resource.read_text(encoding="utf-8"))
    if data.schema_version != 1:
        raise RuntimeError("Desteklenmeyen vergi oranı veri şeması")
    if not data.late_fee_monthly_rates:
        raise RuntimeError("Gecikme zammı oran tablosu boş")
    if data.minimum_late_fee < 0:
        raise RuntimeError("Asgari gecikme zammı negatif olamaz")

    previous_end: date | None = None
    for index, record in enumerate(data.late_fee_monthly_rates):
        if record.monthly_rate_percent <= 0:
            raise RuntimeError("Gecikme zammı oranı sıfırdan büyük olmalıdır")
        if record.effective_to is not None and record.effective_to < record.effective_from:
            raise RuntimeError("Gecikme zammı oranında geçersiz tarih aralığı")
        if index == 0 and record.effective_from != data.coverage_start:
            raise RuntimeError("Oran tablosu kapsama başlangıcıyla uyumlu değil")
        if previous_end is not None and record.effective_from != previous_end + timedelta(days=1):
            raise RuntimeError("Gecikme zammı oran tablosunda boşluk veya çakışma var")
        if index < len(data.late_fee_monthly_rates) - 1 and record.effective_to is None:
            raise RuntimeError("Yalnızca son gecikme zammı oranı açık uçlu olabilir")
        previous_end = record.effective_to
    if data.late_fee_monthly_rates[-1].effective_to is not None:
        raise RuntimeError("Son gecikme zammı oranı açık uçlu olmalıdır")
    return data


def _rate_sources(data: _RateData) -> list[SourceRef]:
    return [
        SourceRef(title=source.title, url=source.url, publisher=source.publisher)
        for source in data.sources
    ]


def gecikme_zammi_oranlari() -> LateFeeRateTableResult:
    """09.07.1998'den itibaren paket içindeki resmî aylık oranları döndür."""

    data = _load_rate_data()
    return LateFeeRateTableResult(
        kapsama_baslangici=data.coverage_start,
        gunluk_hesap_baslangici=data.daily_calculation_start,
        asgari_gecikme_zammi=_money(data.minimum_late_fee),
        oranlar=[
            LateFeeRate(
                yururluk_baslangici=record.effective_from,
                yururluk_sonu=record.effective_to,
                aylik_oran_yuzde=record.monthly_rate_percent,
                dayanak=record.instrument,
            )
            for record in data.late_fee_monthly_rates
        ],
        varsayimlar=[
            "Bitiş tarihi boş olan son oran yeni bir resmî oran yürürlüğe girene kadar geçerlidir."
        ],
        kaynaklar=_rate_sources(data),
        uyarilar=[
            WarningItem(
                code="GUNCELLIK_KONTROLU",
                message="Hesap tarihindeki en son oranı resmî GİB kaynağından doğrulayın.",
                severity="info",
            )
        ],
    )


def _rate_on(target: date, data: _RateData) -> _RateRecord:
    for record in data.late_fee_monthly_rates:
        if target < record.effective_from:
            break
        if record.effective_to is None or target <= record.effective_to:
            return record
    raise ValueError(f"{target.isoformat()} tarihi oran tablosunun desteklediği dönemin dışındadır")


def _is_month_end(value: date) -> bool:
    return value.day == calendar.monthrange(value.year, value.month)[1]


def _month_anniversary(origin: date, months: int) -> date:
    """VUK 18'e uygun ay dönümünü, ay sonu kuralını koruyarak bul."""

    zero_based_month = origin.month - 1 + months
    year = origin.year + zero_based_month // 12
    month = zero_based_month % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    day = last_day if _is_month_end(origin) else min(origin.day, last_day)
    return date(year, month, day)


def _daily_coefficient(monthly_rate_percent: Decimal) -> Decimal:
    """Aylık oranı 30'a böl ve resmî kurala göre 6 haneye yukarı tamamla."""

    raw = monthly_rate_percent / _PERCENT_DIVISOR / _DAYS_IN_LEGAL_MONTH
    return raw.quantize(_DAILY_COEFFICIENT_STEP, rounding=ROUND_CEILING)


def _monthly_period(
    principal: Decimal,
    start: date,
    end: date,
    data: _RateData,
    description: str,
) -> LateFeePeriod:
    record = _rate_on(start, data)
    amount = _money(principal * record.monthly_rate_percent / _PERCENT_DIVISOR)
    return LateFeePeriod(
        baslangic_tarihi=start,
        bitis_tarihi=end,
        hesaplama_tipi="aylik",
        gun_sayisi=(end - start).days + 1,
        ay_sayisi=1,
        aylik_oran_yuzde=record.monthly_rate_percent,
        tutar=amount,
        dayanak=record.instrument,
        aciklama=description,
    )


def _daily_periods(
    principal: Decimal,
    start: date,
    end: date,
    data: _RateData,
) -> list[LateFeePeriod]:
    periods: list[LateFeePeriod] = []
    cursor = start
    while cursor <= end:
        record = _rate_on(cursor, data)
        segment_end = min(end, record.effective_to or end)
        days = (segment_end - cursor).days + 1
        coefficient = _daily_coefficient(record.monthly_rate_percent)
        amount = _money(principal * coefficient * days)
        periods.append(
            LateFeePeriod(
                baslangic_tarihi=cursor,
                bitis_tarihi=segment_end,
                hesaplama_tipi="gunluk",
                gun_sayisi=days,
                aylik_oran_yuzde=record.monthly_rate_percent,
                gunluk_katsayi=coefficient,
                tutar=amount,
                dayanak=record.instrument,
                aciklama=(
                    "Ay kesri; aylık oran / 100 / 30 katsayısı altı ondalık haneye "
                    "yukarı tamamlanarak günlük hesaplandı."
                ),
            )
        )
        cursor = segment_end + timedelta(days=1)
    return periods


def gecikme_zammi_hesapla(
    ana_para: DecimalLike,
    vade_tarihi: DateLike,
    odeme_tarihi: DateLike,
) -> LateFeeCalculationResult:
    """6183/51 kapsamında tarihsel oranlarla basit usulde gecikme zammı hesapla.

    Vade günü hesaba katılmaz, ödeme günü katılır. Tam aylar vade tarihinin
    aylık dönümlerine göre; kalan ay kesri 02.01.2004'ten itibaren günlük olarak
    ve oran değişikliği tarihlerinde bölünerek hesaplanır. 30 günlük ay kesri tam
    ay kabul edilir.
    """

    principal = _to_decimal(ana_para, "ana_para")
    if principal <= 0:
        raise ValueError("ana_para sıfırdan büyük olmalıdır")
    due = _to_date(vade_tarihi, "vade_tarihi")
    payment = _to_date(odeme_tarihi, "odeme_tarihi")
    if payment < due:
        raise ValueError("odeme_tarihi vade_tarihi öncesinde olamaz")

    data = _load_rate_data()
    first_charge_date = due + timedelta(days=1) if payment > due else due
    if payment > due and first_charge_date < data.coverage_start:
        raise ValueError("Hesaplanan gecikme dönemi 09.07.1998 tarihinden önce başlayamaz")

    principal = _money(principal)
    if principal <= 0:
        raise ValueError("ana_para kuruşa yuvarlandığında sıfırdan büyük olmalıdır")
    sources = _rate_sources(data)
    common_assumptions = [
        "Vade tarihi süreye dahil edilmemiş, ödeme tarihi süreye dahil edilmiştir.",
        "Tam aylar vade gününün izleyen aylardaki dönümüne göre belirlenmiştir.",
        (
            "Tam aylık dönem içinde oran değişirse dönemin başlangıcındaki oran; "
            "günlük ay kesrinde ise her yürürlük aralığının kendi oranı kullanılmıştır."
        ),
        "30 günlük ay kesri, Tahsilat Genel Tebliği uyarınca bir tam ay sayılmıştır.",
        "Her dönem tutarı kuruşa ROUND_HALF_UP ile yuvarlanmış ve sonra toplanmıştır.",
    ]
    warnings = [
        WarningItem(
            code="VADE_TARIHI_VARSAYIMI",
            message=(
                "Girilen vade tarihi nihai vade kabul edilmiştir; resmî tatil, mücbir sebep, "
                "tecil, dava, uzatma veya kısmi ödeme etkileri otomatik değerlendirilmez."
            ),
        ),
        WarningItem(
            code="GUNCELLIK_KONTROLU",
            message="Ödeme tarihindeki en son oranı resmî GİB kaynağından doğrulayın.",
            severity="info",
        ),
    ]

    if payment == due:
        warnings.append(
            WarningItem(
                code="GECIKME_YOK",
                message="Ödeme tarihi vade tarihiyle aynı olduğundan gecikme zammı yoktur.",
                severity="info",
            )
        )
        return LateFeeCalculationResult(
            ana_para=principal,
            vade_tarihi=due,
            odeme_tarihi=payment,
            geciken_gun_sayisi=0,
            aylik_hesaplanan_donem_sayisi=0,
            gunluk_hesaplanan_gun_sayisi=0,
            hesaplanan_gecikme_zammi=Decimal("0.00"),
            uygulanacak_gecikme_zammi=Decimal("0.00"),
            asgari_tutar_uygulandi=False,
            toplam_borc=principal,
            donemler=[],
            varsayimlar=common_assumptions,
            kaynaklar=sources,
            uyarilar=warnings,
        )

    periods: list[LateFeePeriod] = []
    anniversary = due
    month_index = 1
    next_anniversary = _month_anniversary(due, month_index)
    while next_anniversary <= payment:
        periods.append(
            _monthly_period(
                principal,
                anniversary + timedelta(days=1),
                next_anniversary,
                data,
                "Vade tarihinin aylık dönümüne ulaşan tam ay.",
            )
        )
        anniversary = next_anniversary
        month_index += 1
        next_anniversary = _month_anniversary(due, month_index)

    remainder_days = (payment - anniversary).days
    if remainder_days == 30:
        periods.append(
            _monthly_period(
                principal,
                anniversary + timedelta(days=1),
                payment,
                data,
                "30 günlük ay kesri mevzuat gereği bir tam ay kabul edildi.",
            )
        )
    elif remainder_days > 0:
        remainder_start = anniversary + timedelta(days=1)
        if remainder_start < data.daily_calculation_start:
            historical_end = min(payment, data.daily_calculation_start - timedelta(days=1))
            periods.append(
                _monthly_period(
                    principal,
                    remainder_start,
                    historical_end,
                    data,
                    (
                        "02.01.2004 öncesindeki ay kesri, o tarihteki 'her ay ve kesri' "
                        "esası uyarınca bir aylık hesaplandı."
                    ),
                )
            )
            warnings.append(
                WarningItem(
                    code="TARIHSEL_AY_KESRI",
                    message=(
                        "02.01.2004 öncesine ait ay kesri tarihsel tam-ay esasıyla "
                        "hesaplanmıştır. Arşiv tahakkuku için vergi dairesi kaydını doğrulayın."
                    ),
                )
            )
            remainder_start = data.daily_calculation_start
        if remainder_start <= payment:
            periods.extend(_daily_periods(principal, remainder_start, payment, data))

    calculated = _money(sum((period.tutar for period in periods), start=Decimal("0")))
    minimum = _money(data.minimum_late_fee)
    minimum_applied = calculated < minimum
    applied = minimum if minimum_applied else calculated
    if minimum_applied:
        warnings.append(
            WarningItem(
                code="ASGARI_GECIKME_ZAMMI",
                message=(
                    f"Hesaplanan tutar {minimum} TRY altında olduğundan 6183/51 uyarınca "
                    f"asgari {minimum} TRY uygulanmıştır."
                ),
                severity="info",
            )
        )

    return LateFeeCalculationResult(
        ana_para=principal,
        vade_tarihi=due,
        odeme_tarihi=payment,
        geciken_gun_sayisi=(payment - due).days,
        aylik_hesaplanan_donem_sayisi=sum(period.ay_sayisi for period in periods),
        gunluk_hesaplanan_gun_sayisi=sum(
            period.gun_sayisi for period in periods if period.hesaplama_tipi == "gunluk"
        ),
        hesaplanan_gecikme_zammi=calculated,
        uygulanacak_gecikme_zammi=applied,
        asgari_tutar_uygulandi=minimum_applied,
        toplam_borc=_money(principal + applied),
        donemler=periods,
        varsayimlar=common_assumptions,
        kaynaklar=sources,
        uyarilar=warnings,
    )


__all__ = [
    "KDVCalculationResult",
    "LateFeeCalculationResult",
    "LateFeePeriod",
    "LateFeeRate",
    "LateFeeRateTableResult",
    "StopajCalculationResult",
    "gecikme_zammi_hesapla",
    "gecikme_zammi_oranlari",
    "kdv_hesapla",
    "stopaj_hesapla",
]
