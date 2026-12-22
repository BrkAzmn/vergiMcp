"""Local invoice checks for terminals and automation."""

from __future__ import annotations

# Turkish interface strings use dotless i.
# ruff: noqa: RUF001
import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from vergi_mcp.services.invoice import InvoiceInputError, validate_invoice


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Faturayı yerel olarak denetle.")
    parser.add_argument("dosya", type=Path, help="UBL-TR XML, CSV veya XLSX dosyası")
    parser.add_argument("--json", action="store_true", help="JSON raporu yaz")
    args = parser.parse_args(argv)

    try:
        if args.dosya.suffix.lower() not in {".xml", ".csv", ".xlsx"}:
            raise InvoiceInputError("Desteklenen uzantılar .xml, .csv ve .xlsx")
        result = validate_invoice(file_path=args.dosya)
    except (InvoiceInputError, ValidationError) as exc:
        message = (
            str(exc) if isinstance(exc, InvoiceInputError) else "Sunucu ayarlarını kontrol edin."
        )
        print(json.dumps({"error": message}) if args.json else message, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result.model_dump(mode="json")))
    else:
        summary = result.summary
        status = "Hata bulunmadı" if result.valid else "Hata bulundu"
        print(f"{status} | {summary.source_format} | {summary.line_count} satır")
        for item in result.findings:
            print(f"[{item.severity}] {item.location or '-'} {item.code} - {item.message}")
        print(result.disclaimer)
    return 0 if result.valid else 1


if __name__ == "__main__":
    sys.exit(main())
