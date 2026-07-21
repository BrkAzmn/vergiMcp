from __future__ import annotations

import pytest

from vergi_mcp.config import Settings


def test_azure_port_aliases_and_project_prefix_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VERGI_MCP_HTTP_PORT", raising=False)
    monkeypatch.delenv("SERVER_PORT", raising=False)
    monkeypatch.setenv("PORT", "9100")
    assert Settings(_env_file=None).http_port == 9100

    monkeypatch.setenv("VERGI_MCP_HTTP_PORT", "9200")
    assert Settings(_env_file=None).http_port == 9200


def test_api_key_strength_and_empty_value() -> None:
    assert Settings(_env_file=None, api_key="").api_key is None
    with pytest.raises(ValueError, match="en az 32"):
        Settings(_env_file=None, api_key="too-short")
    assert Settings(_env_file=None, api_key="x" * 32).api_key is not None


def test_allowed_host_and_origin_lists_are_normalized() -> None:
    settings = Settings(
        _env_file=None,
        allowed_hosts=" APP.EXAMPLE.COM , localhost:* ",
        allowed_origins="https://PORTAL.EXAMPLE.COM/;http://localhost:3000",
    )
    assert settings.allowed_hosts == ["app.example.com", "localhost:*"]
    assert settings.allowed_origins == [
        "https://portal.example.com",
        "http://localhost:3000",
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://gib.gov.tr.evil.example/api",
        "http://gib.gov.tr/api",
        "https://user@gib.gov.tr/api",
        "https://gib.gov.tr:8443/api",
        "https://gib.gov.tr/api?redirect=evil",
    ],
)
def test_gib_base_urls_require_exact_official_https_host(url: str) -> None:
    with pytest.raises(ValueError, match=r"resmi gib\.gov\.tr"):
        Settings(_env_file=None, gib_api_base_url=url)


def test_official_gib_base_url_is_accepted() -> None:
    settings = Settings(
        _env_file=None,
        gib_api_base_url="https://gib.gov.tr/api/",
        gib_site_base_url="https://www.gib.gov.tr/",
    )
    assert settings.gib_api_base_url == "https://gib.gov.tr/api"
    assert settings.gib_site_base_url == "https://www.gib.gov.tr"
