import asyncio
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from app.config import settings
from app.websearch import duckduckgo


URL_RE = re.compile(r"^https?://", re.I)
REDIRECT_CODES = (301, 302, 303, 307, 308)


async def _assert_public_url(url: str):
    """拦住指向内网的 URL，避免 web_fetch 被当成 SSRF 入口。"""
    if not URL_RE.match(url or ""):
        raise ValueError("invalid URL")
    host = urlsplit(url).hostname
    if not host:
        raise ValueError("invalid URL")
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except socket.gaierror as e:
        raise ValueError(f"cannot resolve host: {e}")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        except ValueError:
            raise ValueError("invalid host address")
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise ValueError("internal network URLs are not allowed")


async def web_search(query: str, max_results: int | None = None) -> list[dict]:
    max_results = max_results or settings.web_search_max_results
    provider = settings.web_search_provider
    if provider == "duckduckgo":
        return await duckduckgo.search(query, max_results)
    if provider in ("", "disabled", "none"):
        return []

    if not settings.web_search_base_url:
        raise ValueError("web search base_url is not configured")

    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.get(
            settings.web_search_base_url,
            params={"q": query, "max_results": max_results},
            headers={"Authorization": f"Bearer {settings.web_search_api_key}"} if settings.web_search_api_key else {},
        )
        resp.raise_for_status()
        data = resp.json()
    return data.get("results", [])[:max_results]


async def web_fetch(url: str, max_chars: int = 12000) -> dict:
    html = None
    # 不交给 httpx 自动跟随：每一跳都要重新校验，否则 302 可以绕进内网
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        for _ in range(3):
            await _assert_public_url(url)
            resp = await client.get(url, headers={"User-Agent": "weknora/1.0"})
            location = resp.headers.get("location")
            if resp.status_code in REDIRECT_CODES and location:
                url = urljoin(url, location)
                continue
            resp.raise_for_status()
            html = resp.text
            break
    if html is None:
        raise ValueError("too many redirects")
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<.*?>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return {"url": url, "content": text[:max_chars]}
