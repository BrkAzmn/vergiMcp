"""Resmi GIB servislerine salt okunur canli baglanti testi."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

from vergi_mcp.services.calendar import vergi_takvimi_getir
from vergi_mcp.services.circular import sirkuler_taslagi_olustur
from vergi_mcp.services.mevzuat import mevzuat_ara, mevzuat_belgesi_getir


async def main() -> None:
    search = await mevzuat_ara("KDV tevkifati", "ozelge", limit=2)
    if not search.sonuclar:
        raise RuntimeError("GIB mevzuat aramasi sonuc dondurmedi")
    document = await mevzuat_belgesi_getir(search.sonuclar[0].url, azami_karakter=1_000)

    today = date.today()
    calendar = await vergi_takvimi_getir(today, today + timedelta(days=45), limit=3)
    circular = await sirkuler_taslagi_olustur("KDV tevkifati", azami_kaynak=3)
    print(
        json.dumps(
            {
                "mevzuat_results": search.donen_sonuc,
                "first_document_url": search.sonuclar[0].url,
                "document_chars": document.karakter_sayisi,
                "calendar_events": calendar.toplam,
                "calendar_source": calendar.kaynak.url,
                "circular_evidence": len(circular.kanitlar),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
