"""Uygulama ayarlari ve guvenli dosya erisimi sinirlari."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import BeforeValidator, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split_paths(value: object) -> object:
    if isinstance(value, str):
        if value.lstrip().startswith("["):
            return json.loads(value)
        return [part.strip() for part in value.split(";") if part.strip()]
    return value


PathList = Annotated[list[Path], NoDecode, BeforeValidator(_split_paths)]


class Settings(BaseSettings):
    """Environment-backed server settings.

    Environment variables use the ``VERGI_MCP_`` prefix.  Input file access is
    intentionally restricted to explicitly allowed roots.
    """

    model_config = SettingsConfigDict(
        env_prefix="VERGI_MCP_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gib_api_base_url: str = "https://gib.gov.tr/api"
    gib_site_base_url: str = "https://gib.gov.tr"
    request_timeout_seconds: float = Field(default=25.0, ge=1.0, le=120.0)
    cache_ttl_seconds: int = Field(default=600, ge=0, le=86_400)
    user_agent: str = "vergi-mcp/1.0 (+https://gib.gov.tr)"

    http_host: str = "127.0.0.1"
    http_port: int = Field(default=8000, ge=1, le=65_535)
    log_level: str = "INFO"

    allowed_input_dirs: PathList = Field(default_factory=lambda: [Path.cwd()])
    max_input_bytes: int = Field(default=10 * 1024 * 1024, ge=1_024, le=100 * 1024 * 1024)
    max_invoice_rows: int = Field(default=10_000, ge=1, le=100_000)

    @field_validator("gib_api_base_url", "gib_site_base_url")
    @classmethod
    def only_official_gib_hosts(cls, value: str) -> str:
        normalized = value.rstrip("/")
        allowed = ("https://gib.gov.tr", "https://www.gib.gov.tr")
        if not normalized.startswith(allowed):
            raise ValueError("Yalnizca resmi gib.gov.tr adresleri kullanilabilir")
        return normalized

    @field_validator("allowed_input_dirs")
    @classmethod
    def resolve_roots(cls, value: list[Path]) -> list[Path]:
        if not value:
            raise ValueError("En az bir izinli girdi klasoru gerekir")
        return [path.expanduser().resolve() for path in value]

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        level = value.upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("Gecersiz log seviyesi")
        return level


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
