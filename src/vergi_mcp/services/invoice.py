"""Local-only invoice validation and deterministic VAT calculations.

The functions in this module deliberately do not perform network requests.  Raw
documents are processed in memory and file input is restricted to roots explicitly
configured through :class:`vergi_mcp.config.Settings`.
"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import math
import re
import unicodedata
import zipfile
from collections.abc import Iterable, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as StdElementTree

from defusedxml import ElementTree as DefusedElementTree  # type: ignore[import-untyped]
from defusedxml.common import DefusedXmlException  # type: ignore[import-untyped]
from openpyxl import load_workbook  # type: ignore[import-untyped]
from pydantic import Field

from vergi_mcp.config import Settings, get_settings
from vergi_mcp.models import LEGAL_DISCLAIMER, StrictModel

CBC_NS = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
CAC_NS = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
INVOICE_NS = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"

_CBC = f"{{{CBC_NS}}}"
_CAC = f"{{{CAC_NS}}}"
_INVOICE_TAG = f"{{{INVOICE_NS}}}Invoice"
_CENT = Decimal("0.01")
_HUNDRED = Decimal("100")
_SAFE_TEXT_LIMIT = 120


class InvoiceInputError(ValueError):
    """Raised when an invoice input violates an API or local-security boundary."""


class InvoiceFinding(StrictModel):
    """A machine-readable validation observation."""

    severity: Literal["info", "warning", "error"]
    code: str
    message: str
    location: str | None = None
    expected: str | None = None
    actual: str | None = None


class InvoiceSummary(StrictModel):
    """Non-sensitive facts extracted while validating an invoice."""

    source_format: Literal["ubl-tr-xml", "csv", "xlsx", "unknown"]
    document_type: str | None = None
    profile: str | None = None
    currency: str | None = None
    line_count: int = 0
    line_extension_amount: str | None = None
    tax_exclusive_amount: str | None = None
    tax_amount: str | None = None
    withholding_tax_amount: str | None = None
    payable_amount: str | None = None


class InvoiceValidationResult(StrictModel):
    """Structured result shared by XML and tabular validators."""

    valid: bool
    source: Literal["raw", "base64", "file"]
    processed_locally: Literal[True] = True
    summary: InvoiceSummary
    findings: list[InvoiceFinding] = Field(default_factory=list)
    checks_performed: list[str] = Field(default_factory=list)
    disclaimer: str = LEGAL_DISCLAIMER


class TaxCalculationResult(StrictModel):
    """Deterministic KDV/tevkifat calculation, expressed as decimal strings."""

    currency: str
    tax_base: str
    vat_rate_percent: str
    vat_amount: str
    withholding_ratio: str
    withholding_amount: str
    payable_vat_amount: str
    gross_amount: str
    payable_amount: str
    rounding: str = "ROUND_HALF_UP"
    disclaimer: str = LEGAL_DISCLAIMER


class _Findings:
    def __init__(self) -> None:
        self.items: list[InvoiceFinding] = []

    def add(
        self,
        severity: Literal["info", "warning", "error"],
        code: str,
        message: str,
        *,
        location: str | None = None,
        expected: object | None = None,
        actual: object | None = None,
    ) -> None:
        self.items.append(
            InvoiceFinding(
                severity=severity,
                code=code,
                message=message,
                location=location,
                expected=_safe_display(expected),
                actual=_safe_display(actual),
            )
        )

    @property
    def valid(self) -> bool:
        return not any(item.severity == "error" for item in self.items)


def _safe_display(value: object | None) -> str | None:
    if value is None:
        return None
    text = format(value, "f") if isinstance(value, Decimal) else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return text[:_SAFE_TEXT_LIMIT]


def _money(value: Decimal) -> str:
    return format(value.quantize(_CENT, rounding=ROUND_HALF_UP), ".2f")


def _plain_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral():
        return format(normalized, ".0f")
    return format(normalized, "f")


def _as_decimal(value: object, *, localized: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise InvalidOperation
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise InvalidOperation
        result = Decimal(str(value))
    else:
        text = str(value).strip()
        if not text:
            raise InvalidOperation
        if text.startswith("="):
            # CSV formula strings are never evaluated.
            raise InvalidOperation
        if localized:
            text = _normalize_localized_number(text)
        try:
            result = Decimal(text)
        except (InvalidOperation, ValueError) as exc:
            raise InvalidOperation from exc
    if not result.is_finite():
        raise InvalidOperation
    return result


def _normalize_localized_number(value: str) -> str:
    text = value.strip().replace("\u00a0", "").replace(" ", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    text = (
        text.replace("TRY", "").replace("TL", "").replace("₺", "").replace("%", "").replace("'", "")
    )
    if "," in text and "." in text:
        decimal_separator = "," if text.rfind(",") > text.rfind(".") else "."
        thousands_separator = "." if decimal_separator == "," else ","
        text = text.replace(thousands_separator, "")
        text = text.replace(decimal_separator, ".")
    elif "," in text:
        if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+", text):
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    elif re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "")
    if negative:
        text = f"-{text}"
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text):
        raise InvalidOperation
    return text


def _to_percent(value: object) -> Decimal:
    result = _as_decimal(value, localized=True)
    # Excel percentage cells are read as a fractional numeric value.  Exact 1 is
    # retained because 1% is a valid Turkish KDV rate.
    if Decimal("0") < abs(result) < Decimal("1"):
        result *= _HUNDRED
    if result < 0 or result > 100:
        raise InvalidOperation
    return result


def _to_withholding_ratio(value: object) -> Decimal:
    if isinstance(value, str):
        text = value.strip().replace(" ", "")
        if "/" in text:
            parts = text.split("/")
            if len(parts) != 2:
                raise InvalidOperation
            numerator = _as_decimal(parts[0], localized=True)
            denominator = _as_decimal(parts[1], localized=True)
            if denominator == 0:
                raise InvalidOperation
            ratio = numerator / denominator
        else:
            parsed = _as_decimal(text, localized=True)
            ratio = parsed if 0 <= parsed <= 1 else parsed / _HUNDRED
    else:
        parsed = _as_decimal(value, localized=True)
        ratio = parsed if 0 <= parsed <= 1 else parsed / _HUNDRED
    if ratio < 0 or ratio > 1:
        raise InvalidOperation
    return ratio


def calculate_kdv_tevkifat(
    tax_base: Decimal | str | int | float,
    vat_rate_percent: Decimal | str | int | float,
    *,
    withholding_numerator: int = 0,
    withholding_denominator: int = 10,
    currency: str = "TRY",
) -> TaxCalculationResult:
    """Calculate KDV and KDV withholding with commercial half-up rounding.

    The withholding fraction is applied to the already rounded KDV amount, which
    mirrors invoice practice and makes the result stable across runtimes.
    """

    base = _as_decimal(tax_base, localized=True)
    rate = _to_percent(vat_rate_percent)
    if base < 0:
        raise InvoiceInputError("Matrah negatif olamaz")
    if withholding_denominator <= 0:
        raise InvoiceInputError("Tevkifat paydasi sifirdan buyuk olmalidir")
    if not 0 <= withholding_numerator <= withholding_denominator:
        raise InvoiceInputError("Tevkifat payi 0 ile payda arasinda olmalidir")
    normalized_currency = currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", normalized_currency):
        raise InvoiceInputError("Para birimi uc harfli ISO kodu olmalidir")

    ratio = Decimal(withholding_numerator) / Decimal(withholding_denominator)
    rounded_base = base.quantize(_CENT, rounding=ROUND_HALF_UP)
    vat = (rounded_base * rate / _HUNDRED).quantize(_CENT, rounding=ROUND_HALF_UP)
    withheld = (vat * ratio).quantize(_CENT, rounding=ROUND_HALF_UP)
    payable_vat = vat - withheld
    gross = rounded_base + vat
    payable = rounded_base + payable_vat
    return TaxCalculationResult(
        currency=normalized_currency,
        tax_base=_money(rounded_base),
        vat_rate_percent=_plain_decimal(rate),
        vat_amount=_money(vat),
        withholding_ratio=f"{withholding_numerator}/{withholding_denominator}",
        withholding_amount=_money(withheld),
        payable_vat_amount=_money(payable_vat),
        gross_amount=_money(gross),
        payable_amount=_money(payable),
    )


def validate_vkn(value: str) -> bool:
    """Return whether *value* has a valid Turkish 10-digit VKN checksum."""

    if not re.fullmatch(r"\d{10}", value):
        return False
    total = 0
    for index, character in enumerate(value[:9]):
        adjusted = (int(character) + 9 - index) % 10
        contribution = 9 if adjusted == 9 else (adjusted * (2 ** (9 - index))) % 9
        total += contribution
    check_digit = (10 - total % 10) % 10
    return check_digit == int(value[-1])


def validate_tckn(value: str) -> bool:
    """Return whether *value* has a valid Turkish 11-digit TCKN checksum."""

    if not re.fullmatch(r"[1-9]\d{10}", value):
        return False
    digits = [int(character) for character in value]
    tenth = (7 * sum(digits[0:9:2]) - sum(digits[1:8:2])) % 10
    eleventh = sum(digits[:10]) % 10
    return digits[9] == tenth and digits[10] == eleventh


def _mask_identifier(value: str) -> str:
    if len(value) <= 4:
        return "*" * len(value)
    return f"{'*' * (len(value) - 4)}{value[-4:]}"


def _safe_read_file(file_path: str | Path, settings: Settings) -> bytes:
    if not settings.allow_file_input:
        raise InvoiceInputError(
            "Sunucuda dosya yolu girdisi devre disi; xml_icerigi veya base64_xml kullanin"
        )
    try:
        candidate = Path(file_path).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InvoiceInputError("Girdi dosyasi bulunamadi veya okunamadi") from exc

    if not any(
        candidate == root or candidate.is_relative_to(root) for root in settings.allowed_input_dirs
    ):
        raise InvoiceInputError("Girdi dosyasi izinli klasorlerin disinda")
    if not candidate.is_file():
        raise InvoiceInputError("Girdi yolu normal bir dosya degil")
    try:
        if candidate.stat().st_size > settings.max_input_bytes:
            raise InvoiceInputError("Girdi dosyasi boyut sinirini asiyor")
        with candidate.open("rb") as stream:
            payload = stream.read(settings.max_input_bytes + 1)
    except InvoiceInputError:
        raise
    except OSError as exc:
        raise InvoiceInputError("Girdi dosyasi okunamadi") from exc
    if len(payload) > settings.max_input_bytes:
        raise InvoiceInputError("Girdi dosyasi boyut sinirini asiyor")
    if not payload:
        raise InvoiceInputError("Girdi dosyasi bos")
    return payload


def _load_xml_input(
    raw_xml: str | bytes | None,
    base64_xml: str | None,
    file_path: str | Path | None,
    settings: Settings,
) -> tuple[bytes, Literal["raw", "base64", "file"]]:
    supplied = sum(value is not None for value in (raw_xml, base64_xml, file_path))
    if supplied != 1:
        raise InvoiceInputError(
            "raw_xml, base64_xml veya file_path alanlarindan tam biri verilmeli"
        )
    if raw_xml is not None:
        if isinstance(raw_xml, str):
            # A Python string has already been decoded; force the declaration to
            # match the UTF-8 bytes produced here.
            normalized = re.sub(
                r"(<\?xml[^>]*\bencoding\s*=\s*)['\"][^'\"]+['\"]",
                r'\1"UTF-8"',
                raw_xml,
                count=1,
                flags=re.IGNORECASE,
            )
            payload = normalized.encode("utf-8")
        elif isinstance(raw_xml, bytes):
            payload = raw_xml
        else:
            raise InvoiceInputError("raw_xml metin veya byte olmali")
        source: Literal["raw", "base64", "file"] = "raw"
    elif base64_xml is not None:
        if not isinstance(base64_xml, str):
            raise InvoiceInputError("base64_xml metin olmali")
        compact = "".join(base64_xml.split())
        try:
            payload = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise InvoiceInputError("Gecersiz base64 XML girdisi") from exc
        source = "base64"
    else:
        assert file_path is not None
        payload = _safe_read_file(file_path, settings)
        source = "file"
    if not payload:
        raise InvoiceInputError("XML girdisi bos")
    if len(payload) > settings.max_input_bytes:
        raise InvoiceInputError("XML girdisi boyut sinirini asiyor")
    return payload, source


def _child(parent: StdElementTree.Element, prefix: str, name: str) -> StdElementTree.Element | None:
    namespace = _CBC if prefix == "cbc" else _CAC
    return parent.find(f"{namespace}{name}")


def _children(
    parent: StdElementTree.Element, prefix: str, name: str
) -> list[StdElementTree.Element]:
    namespace = _CBC if prefix == "cbc" else _CAC
    return list(parent.findall(f"{namespace}{name}"))


def _child_text(parent: StdElementTree.Element, prefix: str, name: str) -> str | None:
    element = _child(parent, prefix, name)
    if element is None or element.text is None or not element.text.strip():
        return None
    return element.text.strip()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _required_text(
    parent: StdElementTree.Element,
    prefix: str,
    name: str,
    location: str,
    findings: _Findings,
) -> str | None:
    value = _child_text(parent, prefix, name)
    if value is None:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            "Zorunlu UBL-TR alani eksik.",
            location=location,
            expected="non-empty",
        )
    return value


def _xml_decimal(
    parent: StdElementTree.Element,
    prefix: str,
    name: str,
    location: str,
    findings: _Findings,
    *,
    required: bool = True,
) -> Decimal | None:
    text = _child_text(parent, prefix, name)
    if text is None:
        if required:
            findings.add(
                "error",
                "UBL_REQUIRED_FIELD_MISSING",
                "Zorunlu sayisal UBL-TR alani eksik.",
                location=location,
                expected="decimal",
            )
        return None
    try:
        return _as_decimal(text)
    except InvalidOperation:
        findings.add(
            "error",
            "INVALID_DECIMAL",
            "Alan gecerli bir ondalik sayi degil.",
            location=location,
            expected="decimal",
            actual=text,
        )
        return None


def _compare_money(
    actual: Decimal | None,
    expected: Decimal | None,
    code: str,
    message: str,
    location: str,
    findings: _Findings,
) -> None:
    if actual is None or expected is None:
        return
    if abs(actual - expected) > _CENT:
        findings.add(
            "error",
            code,
            message,
            location=location,
            expected=_money(expected),
            actual=_money(actual),
        )


def _validate_identifier(
    value: str, scheme: str | None, location: str, findings: _Findings
) -> None:
    normalized = re.sub(r"\s+", "", value)
    scheme_upper = (scheme or "").strip().upper()
    kind: Literal["VKN", "TCKN"] | None = None
    if "TCKN" in scheme_upper or scheme_upper == "TCKIMLIKNO":
        kind = "TCKN"
    elif (
        "VKN" in scheme_upper
        or scheme_upper in {"VERGINO", "VERGINUMARASI"}
        or (normalized.isdigit() and len(normalized) == 10)
    ):
        kind = "VKN"
    elif normalized.isdigit() and len(normalized) == 11:
        kind = "TCKN"
    if kind is None:
        return
    valid = validate_vkn(normalized) if kind == "VKN" else validate_tckn(normalized)
    if not valid:
        code = f"{kind}_CHECKSUM_INVALID"
        findings.add(
            "warning",
            code,
            f"{kind} bicim veya kontrol hanesi dogrulanamadi.",
            location=location,
            expected=f"valid {kind}",
            actual=_mask_identifier(normalized),
        )


def _validate_party(
    root: StdElementTree.Element,
    aggregate_name: str,
    label: str,
    findings: _Findings,
) -> None:
    aggregate = _child(root, "cac", aggregate_name)
    location = f"Invoice/{aggregate_name}"
    if aggregate is None:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            f"{label} taraf bilgisi eksik.",
            location=location,
            expected="Party",
        )
        return
    party = _child(aggregate, "cac", "Party")
    if party is None:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            f"{label} Party alani eksik.",
            location=f"{location}/Party",
            expected="Party",
        )
        return
    identifiers: list[StdElementTree.Element] = []
    for party_id in _children(party, "cac", "PartyIdentification"):
        identifier = _child(party_id, "cbc", "ID")
        if identifier is not None and identifier.text and identifier.text.strip():
            identifiers.append(identifier)
    if not identifiers:
        findings.add(
            "error",
            "PARTY_IDENTIFIER_MISSING",
            f"{label} VKN/TCKN kimligi eksik.",
            location=f"{location}/Party/PartyIdentification/ID",
            expected="VKN or TCKN",
        )
    for index, identifier in enumerate(identifiers, start=1):
        assert identifier.text is not None
        _validate_identifier(
            identifier.text.strip(),
            identifier.attrib.get("schemeID"),
            f"{location}/Party/PartyIdentification[{index}]/ID",
            findings,
        )
    party_name = None
    party_name_aggregate = _child(party, "cac", "PartyName")
    if party_name_aggregate is not None:
        party_name = _child_text(party_name_aggregate, "cbc", "Name")
    person = _child(party, "cac", "Person")
    has_person_name = person is not None and bool(
        _child_text(person, "cbc", "FirstName") and _child_text(person, "cbc", "FamilyName")
    )
    if not party_name and not has_person_name:
        findings.add(
            "error",
            "PARTY_NAME_MISSING",
            f"{label} unvan veya kisi adi eksik.",
            location=f"{location}/Party",
            expected="PartyName/Name or Person name",
        )


def _allowance_charge_total(
    parent: StdElementTree.Element,
    location: str,
    findings: _Findings,
) -> tuple[Decimal, Decimal]:
    allowances = Decimal("0")
    charges = Decimal("0")
    for index, item in enumerate(_children(parent, "cac", "AllowanceCharge"), start=1):
        item_location = f"{location}/AllowanceCharge[{index}]"
        indicator = _child_text(item, "cbc", "ChargeIndicator")
        amount = _xml_decimal(
            item, "cbc", "Amount", f"{item_location}/Amount", findings, required=True
        )
        if indicator is None or indicator.lower() not in {"true", "false", "1", "0"}:
            findings.add(
                "error",
                "INVALID_CHARGE_INDICATOR",
                "ChargeIndicator true veya false olmali.",
                location=f"{item_location}/ChargeIndicator",
                expected="true|false",
                actual=indicator,
            )
            continue
        if amount is None:
            continue
        if amount < 0:
            findings.add(
                "error",
                "NEGATIVE_AMOUNT",
                "Iskonto/masraf tutari negatif olamaz.",
                location=f"{item_location}/Amount",
                expected=">= 0",
                actual=amount,
            )
        elif indicator.lower() in {"true", "1"}:
            charges += amount
        else:
            allowances += amount
    return allowances, charges


def _tax_type_code(subtotal: StdElementTree.Element) -> str | None:
    category = _child(subtotal, "cac", "TaxCategory")
    if category is None:
        return None
    scheme = _child(category, "cac", "TaxScheme")
    if scheme is None:
        return None
    return _child_text(scheme, "cbc", "TaxTypeCode")


def _validate_tax_total(
    total: StdElementTree.Element,
    location: str,
    findings: _Findings,
    *,
    withholding: bool,
) -> Decimal | None:
    total_amount = _xml_decimal(
        total, "cbc", "TaxAmount", f"{location}/TaxAmount", findings, required=True
    )
    subtotals = _children(total, "cac", "TaxSubtotal")
    if not subtotals:
        findings.add(
            "warning",
            "TAX_SUBTOTAL_MISSING",
            "Vergi toplami alt kirilim olmadan bildirildi.",
            location=location,
        )
        return total_amount

    subtotal_sum = Decimal("0")
    all_amounts_valid = True
    for index, subtotal in enumerate(subtotals, start=1):
        sub_location = f"{location}/TaxSubtotal[{index}]"
        taxable = _xml_decimal(
            subtotal,
            "cbc",
            "TaxableAmount",
            f"{sub_location}/TaxableAmount",
            findings,
            required=True,
        )
        tax = _xml_decimal(
            subtotal,
            "cbc",
            "TaxAmount",
            f"{sub_location}/TaxAmount",
            findings,
            required=True,
        )
        percent = _xml_decimal(
            subtotal,
            "cbc",
            "Percent",
            f"{sub_location}/Percent",
            findings,
            required=True,
        )
        if tax is None:
            all_amounts_valid = False
        else:
            subtotal_sum += tax
        if percent is not None and not Decimal("0") <= percent <= Decimal("100"):
            findings.add(
                "error",
                "INVALID_TAX_RATE",
                "Vergi orani 0 ile 100 arasinda olmali.",
                location=f"{sub_location}/Percent",
                expected="0..100",
                actual=percent,
            )
            continue
        if taxable is not None and tax is not None and percent is not None:
            expected = (taxable * percent / _HUNDRED).quantize(_CENT, rounding=ROUND_HALF_UP)
            tax_code = (_tax_type_code(subtotal) or "").upper()
            if withholding:
                code = "WITHHOLDING_ARITHMETIC_MISMATCH"
                message = "Tevkifat tutari matrah ve oranla uyusmuyor."
            elif tax_code in {"0015", "KDV"}:
                code = "KDV_ARITHMETIC_MISMATCH"
                message = "KDV tutari matrah ve oranla uyusmuyor."
            else:
                code = "TAX_ARITHMETIC_MISMATCH"
                message = "Vergi tutari matrah ve oranla uyusmuyor."
            _compare_money(tax, expected, code, message, f"{sub_location}/TaxAmount", findings)
    if all_amounts_valid:
        _compare_money(
            total_amount,
            subtotal_sum,
            "TAX_TOTAL_MISMATCH",
            "Vergi toplami alt kirilimlarin toplami ile uyusmuyor.",
            f"{location}/TaxAmount",
            findings,
        )
    return total_amount


def _validate_currency(
    root: StdElementTree.Element, document_currency: str | None, findings: _Findings
) -> None:
    if document_currency is None:
        return
    normalized = document_currency.upper()
    if not re.fullmatch(r"[A-Z]{3}", normalized):
        findings.add(
            "error",
            "INVALID_CURRENCY_CODE",
            "DocumentCurrencyCode uc harfli ISO kodu olmali.",
            location="Invoice/DocumentCurrencyCode",
            expected="AAA",
            actual=document_currency,
        )
    for element in root.iter():
        if not _local_name(element.tag).endswith("Amount") or not (element.text or "").strip():
            continue
        currency = element.attrib.get("currencyID")
        location = f"Invoice//{_local_name(element.tag)}"
        if not currency:
            findings.add(
                "error",
                "CURRENCY_ATTRIBUTE_MISSING",
                "Parasal UBL alaninda currencyID eksik.",
                location=location,
                expected=normalized,
            )
        elif currency.upper() != normalized:
            findings.add(
                "error",
                "CURRENCY_MISMATCH",
                "Parasal alan belge para birimiyle uyusmuyor.",
                location=location,
                expected=normalized,
                actual=currency,
            )


def _parse_error_result(
    source: Literal["raw", "base64", "file"], code: str, message: str
) -> InvoiceValidationResult:
    finding = InvoiceFinding(severity="error", code=code, message=message, location="Invoice")
    return InvoiceValidationResult(
        valid=False,
        source=source,
        summary=InvoiceSummary(source_format="unknown"),
        findings=[finding],
        checks_performed=["safe_xml_parse"],
    )


def validate_invoice_xml(
    *,
    raw_xml: str | bytes | None = None,
    base64_xml: str | None = None,
    file_path: str | Path | None = None,
    settings: Settings | None = None,
) -> InvoiceValidationResult:
    """Validate a UBL-TR/e-Fatura XML document without external transmission."""

    effective_settings = settings or get_settings()
    payload, source = _load_xml_input(raw_xml, base64_xml, file_path, effective_settings)
    try:
        root = DefusedElementTree.fromstring(payload, forbid_dtd=True)
    except DefusedXmlException:
        return _parse_error_result(source, "UNSAFE_XML", "DTD veya entity iceren XML reddedildi.")
    except (StdElementTree.ParseError, ValueError, UnicodeError):
        return _parse_error_result(source, "XML_PARSE_ERROR", "XML belgesi ayristirilamadi.")

    findings = _Findings()
    if root.tag != _INVOICE_TAG:
        findings.add(
            "error",
            "UBL_ROOT_INVALID",
            "Kok eleman UBL 2 Invoice ad alaninda olmali.",
            location="Invoice",
            expected=_INVOICE_TAG,
            actual=root.tag,
        )

    ubl_version = _required_text(root, "cbc", "UBLVersionID", "Invoice/UBLVersionID", findings)
    customization = _required_text(
        root, "cbc", "CustomizationID", "Invoice/CustomizationID", findings
    )
    profile = _required_text(root, "cbc", "ProfileID", "Invoice/ProfileID", findings)
    _required_text(root, "cbc", "ID", "Invoice/ID", findings)
    _required_text(root, "cbc", "CopyIndicator", "Invoice/CopyIndicator", findings)
    _required_text(root, "cbc", "UUID", "Invoice/UUID", findings)
    issue_date = _required_text(root, "cbc", "IssueDate", "Invoice/IssueDate", findings)
    invoice_type = _required_text(
        root, "cbc", "InvoiceTypeCode", "Invoice/InvoiceTypeCode", findings
    )
    currency = _required_text(
        root, "cbc", "DocumentCurrencyCode", "Invoice/DocumentCurrencyCode", findings
    )
    declared_line_count = _xml_decimal(
        root, "cbc", "LineCountNumeric", "Invoice/LineCountNumeric", findings
    )

    if ubl_version is not None and ubl_version != "2.1":
        findings.add(
            "warning",
            "UBL_VERSION_UNEXPECTED",
            "UBL-TR e-Fatura icin beklenen UBL surumu 2.1'dir.",
            location="Invoice/UBLVersionID",
            expected="2.1",
            actual=ubl_version,
        )
    if customization is not None and not customization.upper().startswith("TR"):
        findings.add(
            "warning",
            "UBL_TR_CUSTOMIZATION_UNEXPECTED",
            "CustomizationID UBL-TR profiline benzemiyor.",
            location="Invoice/CustomizationID",
            expected="TR...",
            actual=customization,
        )
    if issue_date is not None:
        try:
            date.fromisoformat(issue_date)
        except ValueError:
            findings.add(
                "error",
                "INVALID_ISSUE_DATE",
                "IssueDate ISO tarih biciminde degil.",
                location="Invoice/IssueDate",
                expected="YYYY-MM-DD",
                actual=issue_date,
            )

    _validate_party(root, "AccountingSupplierParty", "Satici", findings)
    _validate_party(root, "AccountingCustomerParty", "Alici", findings)
    _validate_currency(root, currency, findings)

    invoice_lines = _children(root, "cac", "InvoiceLine")
    if not invoice_lines:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            "Fatura en az bir InvoiceLine icermeli.",
            location="Invoice/InvoiceLine",
            expected=">= 1",
            actual=0,
        )
    if declared_line_count is not None:
        if declared_line_count != declared_line_count.to_integral() or declared_line_count < 0:
            findings.add(
                "error",
                "INVALID_LINE_COUNT",
                "LineCountNumeric negatif olmayan tam sayi olmali.",
                location="Invoice/LineCountNumeric",
                expected="non-negative integer",
                actual=declared_line_count,
            )
        elif int(declared_line_count) != len(invoice_lines):
            findings.add(
                "error",
                "LINE_COUNT_MISMATCH",
                "Bildirilen satir sayisi gercek satir sayisiyla uyusmuyor.",
                location="Invoice/LineCountNumeric",
                expected=len(invoice_lines),
                actual=int(declared_line_count),
            )

    line_extensions: list[Decimal] = []
    line_tax_amounts: list[Decimal] = []
    line_withholding_amounts: list[Decimal] = []
    for line_index, line in enumerate(invoice_lines, start=1):
        line_location = f"Invoice/InvoiceLine[{line_index}]"
        _required_text(line, "cbc", "ID", f"{line_location}/ID", findings)
        quantity = _xml_decimal(
            line,
            "cbc",
            "InvoicedQuantity",
            f"{line_location}/InvoicedQuantity",
            findings,
        )
        extension = _xml_decimal(
            line,
            "cbc",
            "LineExtensionAmount",
            f"{line_location}/LineExtensionAmount",
            findings,
        )
        price = _child(line, "cac", "Price")
        price_amount: Decimal | None = None
        base_quantity = Decimal("1")
        if price is None:
            findings.add(
                "error",
                "UBL_REQUIRED_FIELD_MISSING",
                "Satir fiyat bilgisi eksik.",
                location=f"{line_location}/Price",
                expected="Price",
            )
        else:
            price_amount = _xml_decimal(
                price,
                "cbc",
                "PriceAmount",
                f"{line_location}/Price/PriceAmount",
                findings,
            )
            parsed_base = _xml_decimal(
                price,
                "cbc",
                "BaseQuantity",
                f"{line_location}/Price/BaseQuantity",
                findings,
                required=False,
            )
            if parsed_base is not None:
                if parsed_base <= 0:
                    findings.add(
                        "error",
                        "INVALID_BASE_QUANTITY",
                        "Fiyat BaseQuantity sifirdan buyuk olmali.",
                        location=f"{line_location}/Price/BaseQuantity",
                        expected="> 0",
                        actual=parsed_base,
                    )
                else:
                    base_quantity = parsed_base
        for numeric, name in (
            (quantity, "InvoicedQuantity"),
            (extension, "LineExtensionAmount"),
            (price_amount, "PriceAmount"),
        ):
            if numeric is not None and numeric < 0:
                findings.add(
                    "error",
                    "NEGATIVE_AMOUNT",
                    "Fatura satiri miktar/tutari negatif olamaz.",
                    location=f"{line_location}/{name}",
                    expected=">= 0",
                    actual=numeric,
                )
        allowances, charges = _allowance_charge_total(line, line_location, findings)
        if quantity is not None and price_amount is not None and extension is not None:
            expected_extension = (
                quantity * price_amount / base_quantity - allowances + charges
            ).quantize(_CENT, rounding=ROUND_HALF_UP)
            _compare_money(
                extension,
                expected_extension,
                "LINE_EXTENSION_MISMATCH",
                "Satir tutari miktar, fiyat, iskonto ve masrafla uyusmuyor.",
                f"{line_location}/LineExtensionAmount",
                findings,
            )
        if extension is not None:
            line_extensions.append(extension)

        item = _child(line, "cac", "Item")
        if item is None or not _child_text(item, "cbc", "Name"):
            findings.add(
                "error",
                "UBL_REQUIRED_FIELD_MISSING",
                "Satir mal/hizmet adi eksik.",
                location=f"{line_location}/Item/Name",
                expected="non-empty",
            )
        tax_totals = _children(line, "cac", "TaxTotal")
        if not tax_totals:
            findings.add(
                "error",
                "UBL_REQUIRED_FIELD_MISSING",
                "Satir TaxTotal bilgisi eksik.",
                location=f"{line_location}/TaxTotal",
                expected="TaxTotal",
            )
        for tax_index, tax_total in enumerate(tax_totals, start=1):
            amount = _validate_tax_total(
                tax_total,
                f"{line_location}/TaxTotal[{tax_index}]",
                findings,
                withholding=False,
            )
            if amount is not None:
                line_tax_amounts.append(amount)
        for tax_index, tax_total in enumerate(
            _children(line, "cac", "WithholdingTaxTotal"), start=1
        ):
            amount = _validate_tax_total(
                tax_total,
                f"{line_location}/WithholdingTaxTotal[{tax_index}]",
                findings,
                withholding=True,
            )
            if amount is not None:
                line_withholding_amounts.append(amount)

    header_tax_totals = _children(root, "cac", "TaxTotal")
    if not header_tax_totals:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            "Fatura TaxTotal bilgisi eksik.",
            location="Invoice/TaxTotal",
            expected="TaxTotal",
        )
    header_tax = Decimal("0")
    header_tax_valid = bool(header_tax_totals)
    for index, tax_total in enumerate(header_tax_totals, start=1):
        amount = _validate_tax_total(
            tax_total, f"Invoice/TaxTotal[{index}]", findings, withholding=False
        )
        if amount is None:
            header_tax_valid = False
        else:
            header_tax += amount
    if header_tax_valid and line_tax_amounts:
        _compare_money(
            header_tax,
            sum(line_tax_amounts, Decimal("0")),
            "HEADER_LINE_TAX_MISMATCH",
            "Fatura vergi toplami satir vergi toplamiyla uyusmuyor.",
            "Invoice/TaxTotal/TaxAmount",
            findings,
        )

    header_withholding = Decimal("0")
    for index, tax_total in enumerate(_children(root, "cac", "WithholdingTaxTotal"), start=1):
        amount = _validate_tax_total(
            tax_total,
            f"Invoice/WithholdingTaxTotal[{index}]",
            findings,
            withholding=True,
        )
        if amount is not None:
            header_withholding += amount
    if header_withholding and line_withholding_amounts:
        _compare_money(
            header_withholding,
            sum(line_withholding_amounts, Decimal("0")),
            "HEADER_LINE_WITHHOLDING_MISMATCH",
            "Fatura tevkifat toplami satir tevkifat toplami ile uyusmuyor.",
            "Invoice/WithholdingTaxTotal/TaxAmount",
            findings,
        )

    monetary = _child(root, "cac", "LegalMonetaryTotal")
    line_extension_total: Decimal | None = None
    tax_exclusive: Decimal | None = None
    tax_inclusive: Decimal | None = None
    payable: Decimal | None = None
    if monetary is None:
        findings.add(
            "error",
            "UBL_REQUIRED_FIELD_MISSING",
            "LegalMonetaryTotal bilgisi eksik.",
            location="Invoice/LegalMonetaryTotal",
            expected="LegalMonetaryTotal",
        )
    else:
        location = "Invoice/LegalMonetaryTotal"
        line_extension_total = _xml_decimal(
            monetary, "cbc", "LineExtensionAmount", f"{location}/LineExtensionAmount", findings
        )
        tax_exclusive = _xml_decimal(
            monetary, "cbc", "TaxExclusiveAmount", f"{location}/TaxExclusiveAmount", findings
        )
        tax_inclusive = _xml_decimal(
            monetary, "cbc", "TaxInclusiveAmount", f"{location}/TaxInclusiveAmount", findings
        )
        payable = _xml_decimal(
            monetary, "cbc", "PayableAmount", f"{location}/PayableAmount", findings
        )
        allowance_total = _xml_decimal(
            monetary,
            "cbc",
            "AllowanceTotalAmount",
            f"{location}/AllowanceTotalAmount",
            findings,
            required=False,
        ) or Decimal("0")
        charge_total = _xml_decimal(
            monetary,
            "cbc",
            "ChargeTotalAmount",
            f"{location}/ChargeTotalAmount",
            findings,
            required=False,
        ) or Decimal("0")
        prepaid = _xml_decimal(
            monetary,
            "cbc",
            "PrepaidAmount",
            f"{location}/PrepaidAmount",
            findings,
            required=False,
        ) or Decimal("0")
        rounding = _xml_decimal(
            monetary,
            "cbc",
            "PayableRoundingAmount",
            f"{location}/PayableRoundingAmount",
            findings,
            required=False,
        ) or Decimal("0")
        declared_allowances, declared_charges = _allowance_charge_total(root, "Invoice", findings)
        if _child(monetary, "cbc", "AllowanceTotalAmount") is not None:
            _compare_money(
                allowance_total,
                declared_allowances,
                "ALLOWANCE_TOTAL_MISMATCH",
                "Belge iskonto toplami AllowanceCharge kayitlariyla uyusmuyor.",
                f"{location}/AllowanceTotalAmount",
                findings,
            )
        if _child(monetary, "cbc", "ChargeTotalAmount") is not None:
            _compare_money(
                charge_total,
                declared_charges,
                "CHARGE_TOTAL_MISMATCH",
                "Belge masraf toplami AllowanceCharge kayitlariyla uyusmuyor.",
                f"{location}/ChargeTotalAmount",
                findings,
            )
        _compare_money(
            line_extension_total,
            sum(line_extensions, Decimal("0")) if line_extensions else None,
            "HEADER_LINE_EXTENSION_MISMATCH",
            "Fatura satir toplami InvoiceLine tutarlariyla uyusmuyor.",
            f"{location}/LineExtensionAmount",
            findings,
        )
        if line_extension_total is not None:
            expected_exclusive = line_extension_total - allowance_total + charge_total
            _compare_money(
                tax_exclusive,
                expected_exclusive,
                "TAX_EXCLUSIVE_MISMATCH",
                "Vergi haric toplam satir, iskonto ve masraf toplamlariyla uyusmuyor.",
                f"{location}/TaxExclusiveAmount",
                findings,
            )
        if tax_exclusive is not None and header_tax_valid:
            _compare_money(
                tax_inclusive,
                tax_exclusive + header_tax,
                "TAX_INCLUSIVE_MISMATCH",
                "Vergi dahil toplam vergi haric tutar ve vergi toplami ile uyusmuyor.",
                f"{location}/TaxInclusiveAmount",
                findings,
            )
        if tax_inclusive is not None:
            expected_payable = tax_inclusive - header_withholding - prepaid + rounding
            _compare_money(
                payable,
                expected_payable,
                "PAYABLE_AMOUNT_MISMATCH",
                "Odenecek tutar vergi dahil toplam, tevkifat, on odeme ve yuvarlamayla uyusmuyor.",
                f"{location}/PayableAmount",
                findings,
            )

    summary = InvoiceSummary(
        source_format="ubl-tr-xml",
        document_type=invoice_type,
        profile=profile,
        currency=currency.upper() if currency else None,
        line_count=len(invoice_lines),
        line_extension_amount=_money(line_extension_total)
        if line_extension_total is not None
        else None,
        tax_exclusive_amount=_money(tax_exclusive) if tax_exclusive is not None else None,
        tax_amount=_money(header_tax) if header_tax_valid else None,
        withholding_tax_amount=_money(header_withholding),
        payable_amount=_money(payable) if payable is not None else None,
    )
    return InvoiceValidationResult(
        valid=findings.valid,
        source=source,
        summary=summary,
        findings=findings.items,
        checks_performed=[
            "safe_xml_parse",
            "ubl_tr_required_fields",
            "party_tax_identifiers",
            "currency_consistency",
            "line_arithmetic",
            "tax_arithmetic",
            "header_totals",
        ],
    )


def _normalize_header(value: object) -> str:
    text = str(value or "").strip().lower().replace("\u0131", "i")
    text = "".join(
        character
        for character in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


_HEADER_ALIASES_RAW: dict[str, set[str]] = {
    "invoice_number": {
        "fatura_no",
        "fatura_numarasi",
        "belge_no",
        "invoice_no",
        "invoice_number",
    },
    "invoice_date": {"tarih", "fatura_tarihi", "belge_tarihi", "invoice_date", "date"},
    "seller_tax_id": {
        "satici_vkn",
        "satici_vkn_tckn",
        "tedarikci_vkn",
        "seller_vkn",
        "supplier_tax_id",
        "seller_tax_id",
    },
    "buyer_tax_id": {
        "alici_vkn",
        "alici_vkn_tckn",
        "musteri_vkn",
        "buyer_vkn",
        "customer_tax_id",
        "buyer_tax_id",
    },
    "quantity": {"miktar", "adet", "quantity", "qty"},
    "unit_price": {"birim_fiyat", "fiyat", "unit_price", "price"},
    "line_amount": {
        "satir_tutari",
        "mal_hizmet_tutari",
        "net_tutar",
        "matrah",
        "line_amount",
        "line_total",
        "net_amount",
    },
    "vat_rate": {"kdv_orani", "kdv", "vat_rate", "vat_percent", "tax_rate"},
    "vat_amount": {"kdv_tutari", "hesaplanan_kdv", "vat_amount", "tax_amount"},
    "withholding_rate": {
        "tevkifat_orani",
        "tevkifat",
        "withholding_rate",
        "withholding_ratio",
    },
    "withholding_amount": {
        "tevkifat_tutari",
        "withholding_amount",
        "withheld_vat",
    },
    "payable_amount": {
        "odenecek_tutar",
        "genel_toplam",
        "payable_amount",
        "amount_due",
    },
    "currency": {"para_birimi", "doviz_cinsi", "doviz", "currency", "currency_code"},
}
_HEADER_ALIASES = {
    logical: {_normalize_header(alias) for alias in aliases}
    for logical, aliases in _HEADER_ALIASES_RAW.items()
}
_REQUIRED_TABLE_COLUMNS = ("quantity", "unit_price", "line_amount", "vat_rate", "vat_amount")


def _map_headers(header: Sequence[object], findings: _Findings) -> dict[str, int]:
    mapped: dict[str, int] = {}
    normalized = [_normalize_header(value) for value in header]
    for index, column in enumerate(normalized):
        for logical, aliases in _HEADER_ALIASES.items():
            if column not in aliases:
                continue
            if logical in mapped:
                findings.add(
                    "warning",
                    "DUPLICATE_COLUMN",
                    "Ayni anlama gelen birden fazla sutun bulundu; ilki kullanildi.",
                    location=f"header[{index + 1}]",
                    expected=logical,
                    actual=column,
                )
            else:
                mapped[logical] = index
            break
    for logical in _REQUIRED_TABLE_COLUMNS:
        if logical not in mapped:
            findings.add(
                "error",
                "REQUIRED_COLUMN_MISSING",
                "Fatura tablosunda zorunlu sutun eksik.",
                location="header",
                expected=logical,
            )
    for recommended in ("invoice_number", "invoice_date", "currency"):
        if recommended not in mapped:
            findings.add(
                "warning",
                "RECOMMENDED_COLUMN_MISSING",
                "Fatura tablosunda onerilen sutun eksik.",
                location="header",
                expected=recommended,
            )
    return mapped


def _cell(row: Sequence[object], mapping: dict[str, int], logical: str) -> object | None:
    index = mapping.get(logical)
    if index is None or index >= len(row):
        return None
    return row[index]


def _row_decimal(
    row: Sequence[object],
    mapping: dict[str, int],
    logical: str,
    row_number: int,
    findings: _Findings,
    *,
    required: bool,
) -> Decimal | None:
    value = _cell(row, mapping, logical)
    if value is None or not str(value).strip():
        if required:
            findings.add(
                "error",
                "REQUIRED_VALUE_MISSING",
                "Zorunlu sayisal hucre bos.",
                location=f"row[{row_number}]/{logical}",
                expected="decimal",
            )
        return None
    try:
        return _as_decimal(value, localized=True)
    except InvalidOperation:
        actual: object = "[formula]" if str(value).startswith("=") else value
        findings.add(
            "error",
            "INVALID_DECIMAL",
            "Hucre gecerli bir ondalik sayi degil.",
            location=f"row[{row_number}]/{logical}",
            expected="decimal",
            actual=actual,
        )
        return None


def _load_csv_rows(payload: bytes) -> Iterable[tuple[object, ...]]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = payload.decode("cp1254")
        except UnicodeDecodeError as exc:
            raise InvoiceInputError("CSV UTF-8 veya Windows-1254 olarak okunamadi") from exc
    if "\x00" in text:
        raise InvoiceInputError("CSV ikili veya gecersiz NUL karakteri iceriyor")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
        reader = csv.reader(io.StringIO(text, newline=""), dialect)
    except csv.Error:
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        for row in reader:
            yield tuple(row)
    except csv.Error as exc:
        raise InvoiceInputError("CSV yapisi okunamadi") from exc


def _check_xlsx_archive(payload: bytes, settings: Settings) -> None:
    # Compressed file size is already bounded.  Limit expanded XML as an extra
    # defense against zip bombs before handing bytes to openpyxl.
    expansion_limit = min(
        200 * 1024 * 1024,
        max(20 * 1024 * 1024, settings.max_input_bytes * 20),
    )
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            total = 0
            for info in archive.infolist():
                if info.file_size < 0 or info.compress_size < 0:
                    raise InvoiceInputError("XLSX arsiv bilgisi gecersiz")
                total += info.file_size
                if total > expansion_limit:
                    raise InvoiceInputError("XLSX acilmis boyut guvenlik sinirini asiyor")
    except zipfile.BadZipFile as exc:
        raise InvoiceInputError("Gecersiz XLSX dosyasi") from exc


def _load_xlsx_rows(payload: bytes, settings: Settings) -> Iterable[tuple[object, ...]]:
    _check_xlsx_archive(payload, settings)
    try:
        workbook = load_workbook(
            io.BytesIO(payload), read_only=True, data_only=True, keep_links=False
        )
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        raise InvoiceInputError("XLSX dosyasi okunamadi") from exc
    try:
        worksheet = workbook.active
        for row in worksheet.iter_rows(values_only=True):
            yield tuple(row)
    finally:
        workbook.close()


def _find_header_and_rows(
    rows: Iterable[tuple[object, ...]],
) -> tuple[tuple[object, ...], Iterable[tuple[int, tuple[object, ...]]]]:
    iterator = iter(rows)
    for physical_row, row in enumerate(iterator, start=1):
        if any(value is not None and str(value).strip() for value in row):
            return row, enumerate(iterator, start=physical_row + 1)
        if physical_row >= 25:
            break
    raise InvoiceInputError("Tabloda ilk 25 satir icinde baslik bulunamadi")


def _inspect_table_rows(
    rows: Iterable[tuple[object, ...]],
    source_format: Literal["csv", "xlsx"],
    settings: Settings,
) -> tuple[InvoiceSummary, _Findings]:
    findings = _Findings()
    header, data_rows = _find_header_and_rows(rows)
    mapping = _map_headers(header, findings)
    count = 0
    line_sum = Decimal("0")
    vat_sum = Decimal("0")
    withholding_sum = Decimal("0")
    payable_sum = Decimal("0")
    currencies: set[str] = set()

    for physical_row, row in data_rows:
        if not any(value is not None and str(value).strip() for value in row):
            continue
        count += 1
        if count > settings.max_invoice_rows:
            findings.add(
                "error",
                "ROW_LIMIT_EXCEEDED",
                "Fatura satir sayisi guvenlik sinirini asiyor.",
                location=f"row[{physical_row}]",
                expected=f"<= {settings.max_invoice_rows}",
                actual=count,
            )
            break

        quantity = _row_decimal(
            row, mapping, "quantity", physical_row, findings, required="quantity" in mapping
        )
        unit_price = _row_decimal(
            row, mapping, "unit_price", physical_row, findings, required="unit_price" in mapping
        )
        line_amount = _row_decimal(
            row, mapping, "line_amount", physical_row, findings, required="line_amount" in mapping
        )
        vat_amount = _row_decimal(
            row, mapping, "vat_amount", physical_row, findings, required="vat_amount" in mapping
        )
        for value, logical in (
            (quantity, "quantity"),
            (unit_price, "unit_price"),
            (line_amount, "line_amount"),
            (vat_amount, "vat_amount"),
        ):
            if value is not None and value < 0:
                findings.add(
                    "error",
                    "NEGATIVE_AMOUNT",
                    "Fatura miktar/tutari negatif olamaz.",
                    location=f"row[{physical_row}]/{logical}",
                    expected=">= 0",
                    actual=value,
                )
        if quantity is not None and unit_price is not None and line_amount is not None:
            expected_line = (quantity * unit_price).quantize(_CENT, rounding=ROUND_HALF_UP)
            _compare_money(
                line_amount,
                expected_line,
                "LINE_EXTENSION_MISMATCH",
                "Satir tutari miktar ve birim fiyatla uyusmuyor.",
                f"row[{physical_row}]/line_amount",
                findings,
            )

        vat_rate: Decimal | None = None
        raw_rate = _cell(row, mapping, "vat_rate")
        if "vat_rate" in mapping:
            if raw_rate is None or not str(raw_rate).strip():
                findings.add(
                    "error",
                    "REQUIRED_VALUE_MISSING",
                    "KDV orani bos.",
                    location=f"row[{physical_row}]/vat_rate",
                    expected="0..100",
                )
            else:
                try:
                    vat_rate = _to_percent(raw_rate)
                except InvalidOperation:
                    findings.add(
                        "error",
                        "INVALID_TAX_RATE",
                        "KDV orani 0 ile 100 arasinda olmali.",
                        location=f"row[{physical_row}]/vat_rate",
                        expected="0..100",
                        actual=raw_rate,
                    )
        if line_amount is not None and vat_amount is not None and vat_rate is not None:
            expected_vat = (line_amount * vat_rate / _HUNDRED).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
            _compare_money(
                vat_amount,
                expected_vat,
                "KDV_ARITHMETIC_MISMATCH",
                "KDV tutari satir matrahi ve oranla uyusmuyor.",
                f"row[{physical_row}]/vat_amount",
                findings,
            )

        withholding_amount = _row_decimal(
            row,
            mapping,
            "withholding_amount",
            physical_row,
            findings,
            required=False,
        )
        withholding_ratio: Decimal | None = None
        raw_withholding_rate = _cell(row, mapping, "withholding_rate")
        if raw_withholding_rate is not None and str(raw_withholding_rate).strip():
            try:
                withholding_ratio = _to_withholding_ratio(raw_withholding_rate)
            except InvalidOperation:
                findings.add(
                    "error",
                    "INVALID_WITHHOLDING_RATE",
                    "Tevkifat orani 0..1, yuzde veya pay/payda biciminde olmali.",
                    location=f"row[{physical_row}]/withholding_rate",
                    expected="0..1 or n/d",
                    actual=raw_withholding_rate,
                )
        if withholding_ratio is not None and withholding_amount is None:
            findings.add(
                "warning",
                "WITHHOLDING_AMOUNT_MISSING",
                "Tevkifat orani var ancak tutari yok; aritmetik kontrol yapilamadi.",
                location=f"row[{physical_row}]/withholding_amount",
            )
        if withholding_amount is not None and withholding_ratio is None:
            findings.add(
                "warning",
                "WITHHOLDING_RATE_MISSING",
                "Tevkifat tutari var ancak orani yok; aritmetik kontrol yapilamadi.",
                location=f"row[{physical_row}]/withholding_rate",
            )
        if (
            vat_amount is not None
            and withholding_amount is not None
            and withholding_ratio is not None
        ):
            expected_withholding = (vat_amount * withholding_ratio).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
            _compare_money(
                withholding_amount,
                expected_withholding,
                "WITHHOLDING_ARITHMETIC_MISMATCH",
                "Tevkifat tutari KDV ve tevkifat oraniyla uyusmuyor.",
                f"row[{physical_row}]/withholding_amount",
                findings,
            )

        payable = _row_decimal(
            row, mapping, "payable_amount", physical_row, findings, required=False
        )
        if line_amount is not None and vat_amount is not None and payable is not None:
            expected_payable = line_amount + vat_amount - (withholding_amount or Decimal("0"))
            _compare_money(
                payable,
                expected_payable,
                "PAYABLE_AMOUNT_MISMATCH",
                "Odenecek tutar matrah, KDV ve tevkifatla uyusmuyor.",
                f"row[{physical_row}]/payable_amount",
                findings,
            )

        raw_currency = _cell(row, mapping, "currency")
        if raw_currency is not None and str(raw_currency).strip():
            normalized_currency = str(raw_currency).strip().upper()
            if not re.fullmatch(r"[A-Z]{3}", normalized_currency):
                findings.add(
                    "error",
                    "INVALID_CURRENCY_CODE",
                    "Para birimi uc harfli ISO kodu olmali.",
                    location=f"row[{physical_row}]/currency",
                    expected="AAA",
                    actual=normalized_currency,
                )
            else:
                currencies.add(normalized_currency)

        for logical in ("seller_tax_id", "buyer_tax_id"):
            identifier = _cell(row, mapping, logical)
            if identifier is not None and str(identifier).strip():
                _validate_identifier(
                    str(identifier).strip(),
                    None,
                    f"row[{physical_row}]/{logical}",
                    findings,
                )

        if line_amount is not None:
            line_sum += line_amount
        if vat_amount is not None:
            vat_sum += vat_amount
        if withholding_amount is not None:
            withholding_sum += withholding_amount
        if payable is not None:
            payable_sum += payable

    if len(currencies) > 1:
        findings.add(
            "error",
            "CURRENCY_MISMATCH",
            "Tablo birden fazla para birimi iceriyor.",
            location="currency",
            expected="single currency",
            actual=",".join(sorted(currencies)),
        )
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    summary = InvoiceSummary(
        source_format=source_format,
        currency=currency,
        line_count=min(count, settings.max_invoice_rows),
        line_extension_amount=_money(line_sum),
        tax_exclusive_amount=_money(line_sum),
        tax_amount=_money(vat_sum),
        withholding_tax_amount=_money(withholding_sum),
        payable_amount=_money(payable_sum) if "payable_amount" in mapping else None,
    )
    return summary, findings


def inspect_invoice_table(
    file_path: str | Path,
    *,
    settings: Settings | None = None,
) -> InvoiceValidationResult:
    """Inspect a CSV/XLSX invoice table locally with bounded resource usage."""

    effective_settings = settings or get_settings()
    suffix = Path(file_path).suffix.lower()
    if suffix not in {".csv", ".xlsx"}:
        raise InvoiceInputError("Yalnizca .csv ve .xlsx fatura tablolari destekleniyor")
    payload = _safe_read_file(file_path, effective_settings)
    if suffix == ".csv":
        source_format: Literal["csv", "xlsx"] = "csv"
        rows = _load_csv_rows(payload)
    else:
        source_format = "xlsx"
        rows = _load_xlsx_rows(payload, effective_settings)
    summary, findings = _inspect_table_rows(rows, source_format, effective_settings)
    return InvoiceValidationResult(
        valid=findings.valid,
        source="file",
        summary=summary,
        findings=findings.items,
        checks_performed=[
            "allowed_local_path",
            "input_size_limit",
            "column_mapping",
            "row_limit",
            "party_tax_identifiers",
            "currency_consistency",
            "line_arithmetic",
            "tax_arithmetic",
        ],
    )


def validate_tabular_invoice(
    file_path: str | Path,
    *,
    settings: Settings | None = None,
) -> InvoiceValidationResult:
    """Compatibility alias with an explicit validation-oriented name."""

    return inspect_invoice_table(file_path, settings=settings)


def validate_invoice(
    *,
    raw_xml: str | bytes | None = None,
    base64_xml: str | None = None,
    file_path: str | Path | None = None,
    settings: Settings | None = None,
) -> InvoiceValidationResult:
    """Dispatch XML, CSV, and XLSX inputs to the matching local validator."""

    if file_path is not None and raw_xml is None and base64_xml is None:
        suffix = Path(file_path).suffix.lower()
        if suffix in {".csv", ".xlsx"}:
            return inspect_invoice_table(file_path, settings=settings)
    return validate_invoice_xml(
        raw_xml=raw_xml,
        base64_xml=base64_xml,
        file_path=file_path,
        settings=settings,
    )


__all__ = [
    "InvoiceFinding",
    "InvoiceInputError",
    "InvoiceSummary",
    "InvoiceValidationResult",
    "TaxCalculationResult",
    "calculate_kdv_tevkifat",
    "inspect_invoice_table",
    "validate_invoice",
    "validate_invoice_xml",
    "validate_tabular_invoice",
    "validate_tckn",
    "validate_vkn",
]
