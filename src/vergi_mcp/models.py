"""MCP araclari arasinda paylasilan veri modelleri."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

LEGAL_DISCLAIMER = (
    "Bu cikti genel bilgilendirme amaclidir; hukuki veya mali musavirlik gorusu degildir. "
    "Isleme ozgu kosullar icin guncel resmi metni ve yetkili uzmani kontrol edin."
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class SourceRef(StrictModel):
    title: str
    url: str
    publisher: str = "T.C. Gelir Idaresi Baskanligi"
    accessed_at: datetime | None = None
    effective_date: date | None = None


class WarningItem(StrictModel):
    code: str
    message: str
    severity: Literal["info", "warning", "error"] = "warning"


class MoneyBreakdown(StrictModel):
    label: str
    amount: str
    currency: str = "TRY"


class HealthResult(StrictModel):
    status: Literal["ok", "degraded"]
    server_version: str
    gib_reachable: bool | None = None
    checked_at: datetime
    details: dict[str, Any] = Field(default_factory=dict)
