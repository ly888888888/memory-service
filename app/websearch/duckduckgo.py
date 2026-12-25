import re
from urllib.parse import quote

import httpx


async def search(query: str, max_results: int = 5) -> list[dict]:
    url = "https://html.duckduckgo.com/html/?q=" + quote(query)
    headers = {"User-Agent": "memory-service/1.0"}
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        html = resp.text

    results = []
    pattern = re.compile(
        r'<a rel="nofollow" class="result__a" href="([^"]+)">(.*?)</a>.*?'
        r'<a class="result__snippet"[^>]*>(.*?)</a>',
        re.S,
    )
    for href, title, snippet in pattern.findall(html):
        results.append({
            "title": re.sub(r"<.*?>", "", title).strip(),
            "url": href,
            "snippet": re.sub(r"<.*?>", "", snippet).strip(),
        })
        if len(results) >= max_results:
            break
    return results
