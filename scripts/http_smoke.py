"""Loopback Streamable HTTP tasimasini gercek alt surecle dogrular."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

PORT = 8765
URL = f"http://127.0.0.1:{PORT}/mcp"
API_KEY = "smoke-test-vergi-mcp-key-0123456789abcdef"


async def call_server() -> None:
    last_error: Exception | None = None
    for _ in range(30):
        try:
            async with (
                httpx.AsyncClient(headers={"X-API-Key": API_KEY}) as http_client,
                streamable_http_client(URL, http_client=http_client) as (
                    read_stream,
                    write_stream,
                    _,
                ),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                result = await session.call_tool(
                    "kdv_hesapla", {"tutar": "100", "kdv_orani": "20"}
                )
                if result.isError or len(tools.tools) < 10:
                    raise RuntimeError("MCP HTTP arac sozlesmesi beklenen sonucu vermedi")
                print(f"HTTP MCP OK: {len(tools.tools)} tools, API key etkin, {URL}")
                return
        except Exception as exc:  # Sunucunun acilmasini kisa sure bekler.
            last_error = exc
            await asyncio.sleep(0.25)
    raise RuntimeError("MCP HTTP sunucusuna baglanilamadi") from last_error


def main() -> None:
    environment = os.environ.copy()
    environment["VERGI_MCP_HTTP_HOST"] = "127.0.0.1"
    environment["VERGI_MCP_HTTP_PORT"] = str(PORT)
    environment["VERGI_MCP_API_KEY"] = API_KEY
    process = subprocess.Popen(
        [sys.executable, "-c", "from vergi_mcp.server import main_http; main_http()"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        asyncio.run(call_server())
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


if __name__ == "__main__":
    main()
