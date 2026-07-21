from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook  # type: ignore[import-untyped]

from vergi_mcp.config import Settings
from vergi_mcp.services import invoice as invoice_module
from vergi_mcp.services.invoice import (
    InvoiceInputError,
    calculate_kdv_tevkifat,
    inspect_invoice_table,
    validate_invoice,
    validate_invoice_xml,
    validate_tckn,
    validate_vkn,
)


def settings_for(path: Path, *, max_bytes: int = 1024 * 1024, max_rows: int = 100) -> Settings:
    return Settings(
        allowed_input_dirs=[path],
        max_input_bytes=max_bytes,
        max_invoice_rows=max_rows,
    )


def valid_invoice_xml(
    *,
    line_amount: str = "100.00",
    line_tax: str = "20.00",
    header_tax: str = "20.00",
    tax_inclusive: str = "120.00",
    payable: str = "120.00",
    currency: str = "TRY",
    amount_currency: str | None = None,
    supplier_vkn: str = "1234567890",
    with_withholding: bool = False,
) -> str:
    amount_currency = amount_currency or currency
    withholding = ""
    if with_withholding:
        withholding = f"""
        <cac:WithholdingTaxTotal>
          <cbc:TaxAmount currencyID="{amount_currency}">10.00</cbc:TaxAmount>
          <cac:TaxSubtotal>
            <cbc:TaxableAmount currencyID="{amount_currency}">20.00</cbc:TaxableAmount>
            <cbc:TaxAmount currencyID="{amount_currency}">10.00</cbc:TaxAmount>
            <cbc:Percent>50</cbc:Percent>
            <cac:TaxCategory><cac:TaxScheme><cbc:TaxTypeCode>601</cbc:TaxTypeCode></cac:TaxScheme></cac:TaxCategory>
          </cac:TaxSubtotal>
        </cac:WithholdingTaxTotal>
        """
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
      xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
      xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
      <cbc:UBLVersionID>2.1</cbc:UBLVersionID>
      <cbc:CustomizationID>TR1.2</cbc:CustomizationID>
      <cbc:ProfileID>TEMELFATURA</cbc:ProfileID>
      <cbc:ID>ABC2026000000001</cbc:ID>
      <cbc:CopyIndicator>false</cbc:CopyIndicator>
      <cbc:UUID>00000000-0000-4000-8000-000000000001</cbc:UUID>
      <cbc:IssueDate>2026-07-21</cbc:IssueDate>
      <cbc:InvoiceTypeCode>{"TEVKIFAT" if with_withholding else "SATIS"}</cbc:InvoiceTypeCode>
      <cbc:DocumentCurrencyCode>{currency}</cbc:DocumentCurrencyCode>
      <cbc:LineCountNumeric>1</cbc:LineCountNumeric>
      <cac:AccountingSupplierParty>
        <cac:Party>
          <cac:PartyIdentification>
            <cbc:ID schemeID="VKN">{supplier_vkn}</cbc:ID>
          </cac:PartyIdentification>
          <cac:PartyName><cbc:Name>Ornek Satici A.S.</cbc:Name></cac:PartyName>
        </cac:Party>
      </cac:AccountingSupplierParty>
      <cac:AccountingCustomerParty>
        <cac:Party>
          <cac:PartyIdentification>
            <cbc:ID schemeID="TCKN">10000000146</cbc:ID>
          </cac:PartyIdentification>
          <cac:Person>
            <cbc:FirstName>Ornek</cbc:FirstName>
            <cbc:FamilyName>Kisi</cbc:FamilyName>
          </cac:Person>
        </cac:Party>
      </cac:AccountingCustomerParty>
      <cac:TaxTotal>
        <cbc:TaxAmount currencyID="{amount_currency}">{header_tax}</cbc:TaxAmount>
        <cac:TaxSubtotal>
          <cbc:TaxableAmount currencyID="{amount_currency}">{line_amount}</cbc:TaxableAmount>
          <cbc:TaxAmount currencyID="{amount_currency}">{header_tax}</cbc:TaxAmount>
          <cbc:Percent>20</cbc:Percent>
          <cac:TaxCategory><cac:TaxScheme><cbc:TaxTypeCode>0015</cbc:TaxTypeCode></cac:TaxScheme></cac:TaxCategory>
        </cac:TaxSubtotal>
      </cac:TaxTotal>
      {withholding}
      <cac:LegalMonetaryTotal>
        <cbc:LineExtensionAmount currencyID="{amount_currency}">
          {line_amount}
        </cbc:LineExtensionAmount>
        <cbc:TaxExclusiveAmount currencyID="{amount_currency}">
          {line_amount}
        </cbc:TaxExclusiveAmount>
        <cbc:TaxInclusiveAmount currencyID="{amount_currency}">
          {tax_inclusive}
        </cbc:TaxInclusiveAmount>
        <cbc:PayableAmount currencyID="{amount_currency}">{payable}</cbc:PayableAmount>
      </cac:LegalMonetaryTotal>
      <cac:InvoiceLine>
        <cbc:ID>1</cbc:ID>
        <cbc:InvoicedQuantity unitCode="C62">2</cbc:InvoicedQuantity>
        <cbc:LineExtensionAmount currencyID="{amount_currency}">
          {line_amount}
        </cbc:LineExtensionAmount>
        <cac:TaxTotal>
          <cbc:TaxAmount currencyID="{amount_currency}">{line_tax}</cbc:TaxAmount>
          <cac:TaxSubtotal>
            <cbc:TaxableAmount currencyID="{amount_currency}">{line_amount}</cbc:TaxableAmount>
            <cbc:TaxAmount currencyID="{amount_currency}">{line_tax}</cbc:TaxAmount>
            <cbc:Percent>20</cbc:Percent>
            <cac:TaxCategory><cac:TaxScheme><cbc:TaxTypeCode>0015</cbc:TaxTypeCode></cac:TaxScheme></cac:TaxCategory>
          </cac:TaxSubtotal>
        </cac:TaxTotal>
        {withholding}
        <cac:Item><cbc:Name>Danismanlik</cbc:Name></cac:Item>
        <cac:Price>
          <cbc:PriceAmount currencyID="{amount_currency}">50.00</cbc:PriceAmount>
        </cac:Price>
      </cac:InvoiceLine>
    </Invoice>"""


def finding_codes(result: object) -> set[str]:
    return {finding.code for finding in result.findings}  # type: ignore[attr-defined]


def write_valid_csv(path: Path, *, second_currency: str | None = None) -> None:
    rows = [
        "Fatura No;Tarih;Satıcı VKN;Alıcı VKN;Miktar;Birim Fiyat;"  # noqa: RUF001
        "Satır Tutarı;KDV Oranı;KDV Tutarı;Tevkifat Oranı;"  # noqa: RUF001
        "Tevkifat Tutarı;Ödenecek Tutar;Para Birimi",  # noqa: RUF001
        "F-1;2026-07-21;1234567890;10000000146;2;500,00;1000,00;20;200,00;5/10;100,00;1100,00;TRY",
    ]
    if second_currency:
        rows.append(
            f"F-2;2026-07-21;1234567890;10000000146;1;10,00;10,00;20;2,00;5/10;1,00;11,00;{second_currency}"
        )
    path.write_text("\n".join(rows), encoding="utf-8-sig")


def test_calculate_kdv_tevkifat_is_deterministic() -> None:
    result = calculate_kdv_tevkifat("1000.005", "20", withholding_numerator=5)

    assert result.tax_base == "1000.01"
    assert result.vat_amount == "200.00"
    assert result.withholding_amount == "100.00"
    assert result.payable_vat_amount == "100.00"
    assert result.gross_amount == "1200.01"
    assert result.payable_amount == "1100.01"
    assert result.withholding_ratio == "5/10"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"tax_base": "-1", "vat_rate_percent": 20}, "Matrah"),
        (
            {
                "tax_base": "1",
                "vat_rate_percent": 20,
                "withholding_numerator": 11,
                "withholding_denominator": 10,
            },
            "Tevkifat",
        ),
        ({"tax_base": "1", "vat_rate_percent": 20, "currency": "TL"}, "Para birimi"),
    ],
)
def test_calculation_rejects_invalid_parameters(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(InvoiceInputError, match=message):
        calculate_kdv_tevkifat(**kwargs)  # type: ignore[arg-type]


def test_turkish_tax_identifier_checksums() -> None:
    assert validate_vkn("1234567890")
    assert not validate_vkn("1234567891")
    assert validate_tckn("10000000146")
    assert not validate_tckn("00000000000")
    assert not validate_tckn("10000000145")


def test_valid_ubl_tr_invoice_returns_structured_summary() -> None:
    result = validate_invoice_xml(raw_xml=valid_invoice_xml())

    assert result.valid
    assert result.source == "raw"
    assert result.processed_locally is True
    assert result.findings == []
    assert result.summary.source_format == "ubl-tr-xml"
    assert result.summary.currency == "TRY"
    assert result.summary.line_count == 1
    assert result.summary.tax_amount == "20.00"
    assert result.summary.payable_amount == "120.00"
    assert "line_arithmetic" in result.checks_performed


def test_base64_xml_and_file_dispatch(tmp_path: Path) -> None:
    xml = valid_invoice_xml()
    encoded = base64.b64encode(xml.encode()).decode()
    from_base64 = validate_invoice_xml(base64_xml=encoded)
    assert from_base64.valid
    assert from_base64.source == "base64"

    xml_path = tmp_path / "invoice.xml"
    xml_path.write_text(xml, encoding="utf-8")
    from_file = validate_invoice(
        file_path=xml_path,
        settings=settings_for(tmp_path),
    )
    assert from_file.valid
    assert from_file.source == "file"


def test_xml_arithmetic_errors_are_precise() -> None:
    result = validate_invoice_xml(
        raw_xml=valid_invoice_xml(
            line_amount="99.00",
            line_tax="21.00",
            header_tax="22.00",
            tax_inclusive="130.00",
            payable="129.00",
        )
    )

    assert not result.valid
    codes = finding_codes(result)
    assert "LINE_EXTENSION_MISMATCH" in codes
    assert "KDV_ARITHMETIC_MISMATCH" in codes
    assert "HEADER_LINE_TAX_MISMATCH" in codes
    assert "TAX_INCLUSIVE_MISMATCH" in codes
    assert "PAYABLE_AMOUNT_MISMATCH" in codes
    assert all(finding.location for finding in result.findings)


def test_valid_ubl_tr_withholding_reconciles_payable_amount() -> None:
    result = validate_invoice_xml(
        raw_xml=valid_invoice_xml(
            with_withholding=True,
            payable="110.00",
        )
    )

    assert result.valid
    assert result.summary.withholding_tax_amount == "10.00"
    assert result.summary.payable_amount == "110.00"


def test_invalid_tax_id_is_only_warning_and_is_masked() -> None:
    result = validate_invoice_xml(raw_xml=valid_invoice_xml(supplier_vkn="1234567891"))

    assert result.valid
    finding = next(item for item in result.findings if item.code == "VKN_CHECKSUM_INVALID")
    assert finding.severity == "warning"
    assert finding.actual == "******7891"
    assert "1234567891" not in result.model_dump_json()


def test_currency_mismatch_is_error() -> None:
    result = validate_invoice_xml(raw_xml=valid_invoice_xml(currency="TRY", amount_currency="USD"))

    assert not result.valid
    assert "CURRENCY_MISMATCH" in finding_codes(result)


def test_malformed_and_entity_xml_return_safe_structured_errors() -> None:
    malformed = validate_invoice_xml(raw_xml="<Invoice>")
    assert not malformed.valid
    assert finding_codes(malformed) == {"XML_PARSE_ERROR"}

    entity = validate_invoice_xml(
        raw_xml='<!DOCTYPE x [<!ENTITY probe SYSTEM "file:///secret">]><x>&probe;</x>'
    )
    assert not entity.valid
    assert finding_codes(entity) == {"UNSAFE_XML"}
    assert "secret" not in entity.model_dump_json()


def test_empty_ubl_invoice_reports_all_core_required_sections() -> None:
    result = validate_invoice_xml(
        raw_xml=(
            '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
            'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:'
            'CommonAggregateComponents-2" '
            'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:'
            'CommonBasicComponents-2"/>'
        )
    )

    assert not result.valid
    codes = finding_codes(result)
    assert "UBL_REQUIRED_FIELD_MISSING" in codes
    assert result.summary.line_count == 0
    locations = {item.location for item in result.findings}
    assert "Invoice/AccountingSupplierParty" in locations
    assert "Invoice/AccountingCustomerParty" in locations
    assert "Invoice/InvoiceLine" in locations
    assert "Invoice/TaxTotal" in locations
    assert "Invoice/LegalMonetaryTotal" in locations


def test_xml_input_contract_base64_and_size_limits(tmp_path: Path) -> None:
    with pytest.raises(InvoiceInputError, match="tam biri"):
        validate_invoice_xml()
    with pytest.raises(InvoiceInputError, match="tam biri"):
        validate_invoice_xml(raw_xml="<x/>", base64_xml="PHgvPg==")
    with pytest.raises(InvoiceInputError, match="base64"):
        validate_invoice_xml(base64_xml="not/base64!")
    with pytest.raises(InvoiceInputError, match="boyut"):
        validate_invoice_xml(
            raw_xml="x" * 1025,
            settings=settings_for(tmp_path, max_bytes=1024),
        )


def test_local_file_must_be_inside_allowed_directory(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    target = outside / "invoice.xml"
    target.write_text(valid_invoice_xml(), encoding="utf-8")

    with pytest.raises(InvoiceInputError, match="izinli"):
        validate_invoice_xml(file_path=target, settings=settings_for(allowed))


def test_local_file_input_can_be_disabled_for_remote_deployment(tmp_path: Path) -> None:
    target = tmp_path / "invoice.xml"
    target.write_text(valid_invoice_xml(), encoding="utf-8")
    settings = Settings(
        _env_file=None,
        allow_file_input=False,
        allowed_input_dirs=[tmp_path],
    )

    with pytest.raises(InvoiceInputError, match="devre disi"):
        validate_invoice_xml(file_path=target, settings=settings)


def test_valid_turkish_csv_with_localized_numbers(tmp_path: Path) -> None:
    csv_path = tmp_path / "invoices.csv"
    write_valid_csv(csv_path)

    result = inspect_invoice_table(csv_path, settings=settings_for(tmp_path))

    assert result.valid
    assert result.summary.source_format == "csv"
    assert result.summary.line_count == 1
    assert result.summary.currency == "TRY"
    assert result.summary.line_extension_amount == "1000.00"
    assert result.summary.tax_amount == "200.00"
    assert result.summary.withholding_tax_amount == "100.00"
    assert result.summary.payable_amount == "1100.00"
    assert result.findings == []


def test_csv_reports_math_checksum_and_currency_findings(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text(
        "Fatura No;Tarih;Satici VKN;Miktar;Birim Fiyat;Satir Tutari;"
        "KDV Orani;KDV Tutari;Para Birimi\n"
        "F-1;2026-07-21;1234567891;2;10;25;20;4;TRY\n"
        "F-2;2026-07-21;1234567890;1;10;10;20;2;USD",
        encoding="utf-8",
    )

    result = inspect_invoice_table(csv_path, settings=settings_for(tmp_path))

    assert not result.valid
    codes = finding_codes(result)
    assert "LINE_EXTENSION_MISMATCH" in codes
    assert "KDV_ARITHMETIC_MISMATCH" in codes
    assert "VKN_CHECKSUM_INVALID" in codes
    assert "CURRENCY_MISMATCH" in codes
    masked = next(item.actual for item in result.findings if item.code == "VKN_CHECKSUM_INVALID")
    assert masked == "******7891"


def test_csv_row_limit_is_enforced(tmp_path: Path) -> None:
    csv_path = tmp_path / "many.csv"
    write_valid_csv(csv_path, second_currency="TRY")

    result = inspect_invoice_table(
        csv_path,
        settings=settings_for(tmp_path, max_rows=1),
    )

    assert not result.valid
    finding = next(item for item in result.findings if item.code == "ROW_LIMIT_EXCEEDED")
    assert finding.expected == "<= 1"
    assert result.summary.line_count == 1


def test_csv_missing_required_columns_is_structured_error(tmp_path: Path) -> None:
    csv_path = tmp_path / "missing.csv"
    csv_path.write_text("Fatura No;Tarih\nF-1;2026-07-21", encoding="utf-8")

    result = inspect_invoice_table(csv_path, settings=settings_for(tmp_path))

    assert not result.valid
    missing = [item for item in result.findings if item.code == "REQUIRED_COLUMN_MISSING"]
    assert {item.expected for item in missing} == {
        "quantity",
        "unit_price",
        "line_amount",
        "vat_rate",
        "vat_amount",
    }


def test_xlsx_uses_read_only_data_only_and_validates_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xlsx_path = tmp_path / "invoice.xlsx"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(
        [
            "Invoice Number",
            "Invoice Date",
            "Quantity",
            "Unit Price",
            "Line Amount",
            "VAT Rate",
            "VAT Amount",
            "Currency",
        ]
    )
    worksheet.append(["F-1", "2026-07-21", 2, 50, 100, 20, 20, "TRY"])
    workbook.save(xlsx_path)
    workbook.close()

    actual_loader: Any = invoice_module.__dict__["load_workbook"]
    captured: dict[str, object] = {}

    def spy_loader(*args: object, **kwargs: object) -> object:
        captured.update(kwargs)
        return actual_loader(*args, **kwargs)

    monkeypatch.setattr(invoice_module, "load_workbook", spy_loader)
    result = inspect_invoice_table(xlsx_path, settings=settings_for(tmp_path))

    assert result.valid
    assert result.summary.source_format == "xlsx"
    assert captured["read_only"] is True
    assert captured["data_only"] is True
    assert captured["keep_links"] is False


def test_xlsx_formula_is_not_evaluated(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "formula.xlsx"
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(
        [
            "Invoice Number",
            "Invoice Date",
            "Quantity",
            "Unit Price",
            "Line Amount",
            "VAT Rate",
            "VAT Amount",
            "Currency",
        ]
    )
    worksheet.append(["F-1", "2026-07-21", 2, 50, "=C2*D2", 20, 20, "TRY"])
    workbook.save(xlsx_path)
    workbook.close()

    result = inspect_invoice_table(xlsx_path, settings=settings_for(tmp_path))

    assert not result.valid
    assert "REQUIRED_VALUE_MISSING" in finding_codes(result)


def test_table_dispatch_and_extension_restriction(tmp_path: Path) -> None:
    csv_path = tmp_path / "invoice.csv"
    write_valid_csv(csv_path)
    assert validate_invoice(file_path=csv_path, settings=settings_for(tmp_path)).valid

    unsupported = tmp_path / "invoice.xls"
    unsupported.write_bytes(b"not excel")
    with pytest.raises(InvoiceInputError, match=r"\.csv"):
        inspect_invoice_table(unsupported, settings=settings_for(tmp_path))
