from __future__ import annotations

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from vergi_mcp.server import mcp


@pytest.mark.anyio
async def test_server_lists_expected_tools_and_resources() -> None:
    async with create_connected_server_and_client_session(mcp, raise_exceptions=True) as session:
        tools = await session.list_tools()
        names = {tool.name for tool in tools.tools}
        assert {
            "mevzuat_ara",
            "ozelge_ara",
            "kdv_hesapla",
            "stopaj_hesapla",
            "gecikme_zammi_hesapla",
            "vergi_takvimi",
            "fatura_denetle",
            "sirkuler_taslagi_olustur",
        } <= names

        resources = await session.list_resources()
        uris = {str(resource.uri) for resource in resources.resources}
        assert "vergi://resmi-kaynaklar" in uris
        assert "vergi://oranlar/gecikme-zammi" in uris


@pytest.mark.anyio
async def test_kdv_tool_returns_structured_decimal_result() -> None:
    async with create_connected_server_and_client_session(mcp, raise_exceptions=True) as session:
        result = await session.call_tool(
            "kdv_hesapla",
            {
                "tutar": "100.00",
                "kdv_orani": "20",
                "tutar_tipi": "haric",
                "tevkifat_payi": 7,
                "tevkifat_paydasi": 10,
            },
        )

        assert result.isError is False
        assert result.structuredContent is not None
        assert result.structuredContent["hesaplanan_kdv"] == "20.00"
        assert result.structuredContent["tevkif_edilen_kdv"] == "14.00"


@pytest.mark.anyio
async def test_invalid_calculation_is_a_sanitized_tool_error() -> None:
    async with create_connected_server_and_client_session(mcp, raise_exceptions=False) as session:
        result = await session.call_tool(
            "kdv_hesapla",
            {"tutar": "not-money", "kdv_orani": "20"},
        )

        assert result.isError is True
        assert "Traceback" not in str(result.content)
