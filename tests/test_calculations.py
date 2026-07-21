# ruff: noqa: RUF001, RUF002, RUF003
"""Decimal tabanlı vergi hesaplama servisinin regresyon testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vergi_mcp.services.calculations import (
    KDVCalculationResult,
    gecikme_zammi_hesapla,
    gecikme_zammi_oranlari,
    kdv_hesapla,
    stopaj_hesapla,
)


def test_kdv_haric_hesaplama() -> None:
    result = kdv_hesapla("1000", "20")

    assert isinstance(result, KDVCalculationResult)
    assert result.matrah == Decimal("1000.00")
    assert result.hesaplanan_kdv == Decimal("200.00")
    assert result.kdv_dahil_tutar == Decimal("1200.00")
    assert result.saticiya_odenecek_tutar == Decimal("1200.00")
    assert result.para_birimi == "TRY"
    assert result.kaynaklar
    assert result.varsayimlar
    assert result.uyarilar


def test_kdv_dahil_matrahi_ayristirir() -> None:
    result = kdv_hesapla("1200", "20", "dahil")

    assert result.matrah == Decimal("1000.00")
    assert result.hesaplanan_kdv == Decimal("200.00")
    assert result.kdv_dahil_tutar == Decimal("1200.00")


def test_kdv_tevkifati_yalnizca_kdvye_uygulanir() -> None:
    result = kdv_hesapla(
        "1000",
        "20",
        tutar_tipi="hariç",
        tevkifat_payi=5,
        tevkifat_paydasi=10,
    )

    assert result.tevkifat_orani == "5/10"
    assert result.tevkif_edilen_kdv == Decimal("100.00")
    assert result.saticinin_tahsil_edecegi_kdv == Decimal("100.00")
    assert result.saticiya_odenecek_tutar == Decimal("1100.00")
    assert result.kdv_dahil_tutar == Decimal("1200.00")


@pytest.mark.parametrize(
    ("pay", "payda", "message"),
    [
        (5, None, "birlikte"),
        (5, 0, "sıfırdan"),
        (11, 10, "arasında"),
        (5.5, 10, "tam sayı"),
    ],
)
def test_kdv_gecersiz_tevkifati_reddeder(
    pay: object,
    payda: int | None,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        kdv_hesapla(
            "100",
            tevkifat_payi=pay,  # type: ignore[arg-type]
            tevkifat_paydasi=payda,
        )


@pytest.mark.parametrize("value", ["-0.01", "NaN", "Infinity", True])
def test_kdv_gecersiz_tutari_reddeder(value: object) -> None:
    with pytest.raises(ValueError):
        kdv_hesapla(value)  # type: ignore[arg-type]


def test_kdv_modeli_fazladan_alani_reddeder() -> None:
    data = kdv_hesapla("100").model_dump()
    data["bilinmeyen"] = True

    with pytest.raises(ValidationError):
        KDVCalculationResult.model_validate(data)


def test_kdv_sonuclari_kaynak_nesnesi_paylasmaz() -> None:
    first = kdv_hesapla("100")
    first.kaynaklar[0].title = "değiştirildi"

    second = kdv_hesapla("100")
    assert second.kaynaklar[0].title != "değiştirildi"


def test_stopaj_brut_ve_kdv_hesabi() -> None:
    result = stopaj_hesapla("1000", "20", "brüt", kdv_orani="20")

    assert result.brut_tutar == Decimal("1000.00")
    assert result.stopaj_tutari == Decimal("200.00")
    assert result.net_tutar == Decimal("800.00")
    assert result.kdv_tutari == Decimal("200.00")
    assert result.odeme_tutari == Decimal("1000.00")


def test_stopaj_net_tutardan_brutu_bulur() -> None:
    result = stopaj_hesapla("800", "20", "net", kdv_orani="20")

    assert result.brut_tutar == Decimal("1000.00")
    assert result.stopaj_tutari == Decimal("200.00")
    assert result.net_tutar == Decimal("800.00")
    assert result.kdv_tutari == Decimal("200.00")
    assert result.odeme_tutari == Decimal("1000.00")


def test_stopaj_kdvsiz_hesaplama() -> None:
    result = stopaj_hesapla("1250", "20")

    assert result.kdv_orani_yuzde is None
    assert result.kdv_tutari == Decimal("0.00")
    assert result.odeme_tutari == Decimal("1000.00")


@pytest.mark.parametrize("rate", ["-1", "100", "100.01"])
def test_stopaj_gecersiz_orani_reddeder(rate: str) -> None:
    with pytest.raises(ValueError):
        stopaj_hesapla("100", rate, "net")


def test_gecikme_zammi_oran_tablosu_resmi_donemleri_icerir() -> None:
    table = gecikme_zammi_oranlari()

    assert table.kapsama_baslangici == date(1998, 7, 9)
    assert table.gunluk_hesap_baslangici == date(2004, 1, 2)
    assert table.asgari_gecikme_zammi == Decimal("1.00")
    assert len(table.oranlar) == 19
    assert table.oranlar[0].aylik_oran_yuzde == Decimal("12")
    assert table.oranlar[-1].yururluk_baslangici == date(2025, 11, 13)
    assert table.oranlar[-1].yururluk_sonu is None
    assert table.oranlar[-1].aylik_oran_yuzde == Decimal("3.7")
    assert table.kaynaklar


def test_gecikme_zammi_gib_ornek_2_ile_uyumludur() -> None:
    # Tahsilat Genel Tebliği Seri:A Sıra No:1, Örnek 2: 2 ay + 5 gün.
    result = gecikme_zammi_hesapla("10000", "2006-07-31", "2006-10-05")

    assert result.geciken_gun_sayisi == 66
    assert result.aylik_hesaplanan_donem_sayisi == 2
    assert result.gunluk_hesaplanan_gun_sayisi == 5
    assert result.hesaplanan_gecikme_zammi == Decimal("541.70")
    assert result.uygulanacak_gecikme_zammi == Decimal("541.70")
    assert result.toplam_borc == Decimal("10541.70")
    assert [period.tutar for period in result.donemler] == [
        Decimal("250.00"),
        Decimal("250.00"),
        Decimal("41.70"),
    ]
    assert result.donemler[-1].gunluk_katsayi == Decimal("0.000834")


def test_gecikme_zammi_oran_degisiminde_gib_ornek_10_ile_uyumludur() -> None:
    # 02.03.2005'te %4'ten %3'e geçiş; ay kesri iki günlük döneme bölünür.
    result = gecikme_zammi_hesapla("250000", "2004-11-26", "2005-03-05")

    assert result.aylik_hesaplanan_donem_sayisi == 3
    assert result.gunluk_hesaplanan_gun_sayisi == 7
    assert result.hesaplanan_gecikme_zammi == Decimal("32000.50")
    assert [period.gun_sayisi for period in result.donemler[-2:]] == [3, 4]
    assert [period.gunluk_katsayi for period in result.donemler[-2:]] == [
        Decimal("0.001334"),
        Decimal("0.001000"),
    ]


def test_gecikme_zammi_30_gunluk_kesri_tam_ay_sayar() -> None:
    result = gecikme_zammi_hesapla("1000", "2006-12-31", "2007-01-30")

    assert result.geciken_gun_sayisi == 30
    assert result.aylik_hesaplanan_donem_sayisi == 1
    assert result.gunluk_hesaplanan_gun_sayisi == 0
    assert result.hesaplanan_gecikme_zammi == Decimal("25.00")
    assert "30 günlük" in result.donemler[0].aciklama


def test_gecikme_zammi_ay_sonu_donumunu_korur() -> None:
    result = gecikme_zammi_hesapla("5000", "2006-11-30", "2007-01-15")

    assert result.aylik_hesaplanan_donem_sayisi == 1
    assert result.gunluk_hesaplanan_gun_sayisi == 15
    assert result.hesaplanan_gecikme_zammi == Decimal("187.55")
    assert result.donemler[0].bitis_tarihi == date(2006, 12, 31)


def test_gecikme_zammi_asgari_bir_lira_uygular() -> None:
    result = gecikme_zammi_hesapla("10", "2006-12-25", "2007-02-25")

    assert result.hesaplanan_gecikme_zammi == Decimal("0.50")
    assert result.uygulanacak_gecikme_zammi == Decimal("1.00")
    assert result.asgari_tutar_uygulandi is True
    assert result.toplam_borc == Decimal("11.00")
    assert any(item.code == "ASGARI_GECIKME_ZAMMI" for item in result.uyarilar)


def test_gecikme_zammi_aylik_donem_icerisindeki_yeni_orani_sonraki_ayda_uygular() -> None:
    # 13.11.2025'te oran %4,5'ten %3,7'ye inse de 02.11'de başlayan tam ay eski orandadır.
    result = gecikme_zammi_hesapla("10000", "2025-11-01", "2025-12-01")

    assert result.hesaplanan_gecikme_zammi == Decimal("450.00")
    assert result.donemler[0].aylik_oran_yuzde == Decimal("4.5")


def test_gecikme_zammi_gunluk_kesri_oran_yururluk_tarihinde_boler() -> None:
    result = gecikme_zammi_hesapla("1000", "2025-11-10", "2025-11-15")

    assert result.gunluk_hesaplanan_gun_sayisi == 5
    assert [(period.baslangic_tarihi, period.bitis_tarihi) for period in result.donemler] == [
        (date(2025, 11, 11), date(2025, 11, 12)),
        (date(2025, 11, 13), date(2025, 11, 15)),
    ]
    assert [period.gunluk_katsayi for period in result.donemler] == [
        Decimal("0.001500"),
        Decimal("0.001234"),
    ]
    assert result.hesaplanan_gecikme_zammi == Decimal("6.70")


def test_gecikme_zammi_2004_oncesi_ay_kesrini_tarihsel_esasa_gore_hesaplar() -> None:
    result = gecikme_zammi_hesapla("1000", "1998-07-08", "1998-07-09")

    assert result.geciken_gun_sayisi == 1
    assert result.aylik_hesaplanan_donem_sayisi == 1
    assert result.gunluk_hesaplanan_gun_sayisi == 0
    assert result.hesaplanan_gecikme_zammi == Decimal("120.00")
    assert any(item.code == "TARIHSEL_AY_KESRI" for item in result.uyarilar)


def test_gecikme_olmadan_asgari_tutar_uygulanmaz() -> None:
    result = gecikme_zammi_hesapla("1000", "2026-01-31", "2026-01-31")

    assert result.geciken_gun_sayisi == 0
    assert result.uygulanacak_gecikme_zammi == Decimal("0.00")
    assert result.asgari_tutar_uygulandi is False
    assert result.donemler == []


@pytest.mark.parametrize(
    ("principal", "due", "payment"),
    [
        ("0", "2026-01-01", "2026-01-02"),
        ("100", "2026-01-02", "2026-01-01"),
        ("100", "1998-07-07", "1998-07-08"),
        ("100", "geçersiz", "2026-01-01"),
    ],
)
def test_gecikme_zammi_gecersiz_girdileri_reddeder(
    principal: str,
    due: str,
    payment: str,
) -> None:
    with pytest.raises(ValueError):
        gecikme_zammi_hesapla(principal, due, payment)
