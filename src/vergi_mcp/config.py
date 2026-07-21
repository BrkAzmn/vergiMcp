"""Uygulama ayarlari ve guvenli dosya erisimi sinirlari."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AliasChoices, BeforeValidator, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from vergi_mcp import __version__


def _split_paths(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(";") if part.strip()]
    return value


PathList = Annotated[list[Path], BeforeValidator(_split_paths)]


def _split_strings(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[,;]", value) if part.strip()]
    return value


StringList = Annotated[list[str], BeforeValidator(_split_strings)]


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
        populate_by_name=True,
    )

    gib_api_base_url: str = "https://gib.gov.tr/api"
    gib_site_base_url: str = "https://gib.gov.tr"
    request_timeout_seconds: float = Field(default=25.0, ge=1.0, le=120.0)
    cache_ttl_seconds: int = Field(default=600, ge=0, le=86_400)
    user_agent: str = f"vergi-mcp/{__version__} (+https://gib.gov.tr)"

    http_host: str = "127.0.0.1"
    http_port: int = Field(
        default=8000,
        ge=1,
        le=65_535,
        validation_alias=AliasChoices("VERGI_MCP_HTTP_PORT", "PORT", "SERVER_PORT"),
    )
    remote_enabled: bool = False
    api_key: SecretStr | None = None
    allowed_hosts: StringList = Field(default_factory=list)
    allowed_origins: StringList = Field(default_factory=list)
    log_level: str = "INFO"

    allow_file_input: bool = True
    allowed_input_dirs: PathList = Field(default_factory=lambda: [Path.cwd()])
    max_input_bytes: int = Field(default=10 * 1024 * 1024, ge=1_024, le=100 * 1024 * 1024)
    max_invoice_rows: int = Field(default=10_000, ge=1, le=100_000)

    @field_validator("gib_api_base_url", "gib_site_base_url")
    @classmethod
    def only_official_gib_hosts(cls, value: str) -> str:
        normalized = value.rstrip("/")
        parsed = urlsplit(normalized)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Gecersiz GIB URL portu") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"gib.gov.tr", "www.gib.gov.tr"}
            or parsed.username is not None
            or parsed.password is not None
            or port not in {None, 443}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Yalnizca resmi gib.gov.tr adresleri kullanilabilir")
        return normalized

    @field_validator("api_key", mode="before")
    @classmethod
    def empty_api_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("api_key")
    @classmethod
    def validate_api_key_strength(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("API anahtari en az 32 karakter olmalidir")
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def normalize_allowed_hosts(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for host in value:
            candidate = host.strip().lower()
            if (
                not candidate
                or "://" in candidate
                or "/" in candidate
                or any(character.isspace() for character in candidate)
            ):
                raise ValueError("Izinli host yalnizca host[:port] biciminde olmalidir")
            normalized.append(candidate)
        return list(dict.fromkeys(normalized))

    @field_validator("allowed_origins")
    @classmethod
    def normalize_allowed_origins(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for origin in value:
            candidate = origin.rstrip("/").lower()
            parsed = urlsplit(candidate)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("Izinli origin http(s) URL biciminde olmalidir")
            normalized.append(candidate)
        return list(dict.fromkeys(normalized))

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
