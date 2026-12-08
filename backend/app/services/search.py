from dataclasses import dataclass
import asyncio
import logging
import re
from typing import Optional
from urllib.parse import parse_qs, quote_plus, urlencode, urljoin, urlparse, urlunparse
from bs4 import BeautifulSoup
import httpx

from app.config import Settings
from app.models.schemas import Platform


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str = ""
    position: int = 0


logger = logging.getLogger("search")
FLIPKART_KEEP_PARAMS = {"pid"}
ACCESSORY_SLUGS = (
    "back-cover",
    "phone-case",
    "mobile-cover",
    "flip-cover",
    "tempered-glass",
    "screen-guard",
    "screen-protector",
    "wall-mount",
    "remote-control",
)


def canonicalize_platform_url(platform: Platform, raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if platform == Platform.FLIPKART:
        qs = parse_qs(parsed.query)
        # The pid picks the variant; lid is only the seller listing and makes one product look like several
        kept = {k: v[0] for k, v in qs.items() if k == "pid" and v}
        new_query = urlencode(kept)
        # Hindi/Marathi/... copies of a page ("/hi/...", "/mr/...") are the same listing: use the English one
        path = re.sub(r"^/(?:hi|mr|ta|te|kn|bn|gu|ml|pa|or|as)(?=/)", "", parsed.path)
        return urlunparse(("https", "www.flipkart.com", path, "", new_query, ""))
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))


def is_valid_product_url(platform: Platform, url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()

    if platform == Platform.FLIPKART:
        if "flipkart.com" not in host:
            return False
        if any(bad in path for bad in ("/search", "/reviews/", "/q/", "/pr?", "/product-reviews/")):
            return False
        return "/p/" in path or "pid=" in parsed.query.lower()

    if platform == Platform.CROMA:
        if "croma.com" not in host:
            return False
        if any(bad in path for bad in ("/search", "/c/", "/unboxed/", "/lp-")):
            return False
        return bool(re.search(r"/p/\d+", path))

    if platform == Platform.MYNTRA:
        if "myntra.com" not in host:
            return False
        if any(bad in path for bad in ("/shop/", "/studio/", "/reviews/")):
            return False
        return bool(re.search(r"/\d+/buy/?$", path))

    return False


def extract_product_links_from_search_html(
    platform: Platform,
    html: str,
    *,
    exclude_urls: Optional[set[str]] = None,
    exclude_accessories: bool = False,
    limit: int = 3,
) -> list[SearchHit]:
    """Extract candidate product URLs directly from a store's own search results HTML."""
    if not html:
        return []
    base = f"https://www.{platform.value}.com"
    soup = BeautifulSoup(html, "lxml")
    seen = set(exclude_urls or ())
    hits: list[SearchHit] = []
    for a in soup.find_all("a", href=True):
        full_url = urljoin(base, a["href"])
        if not is_valid_product_url(platform, full_url):
            continue
        if exclude_accessories and any(slug in full_url.lower() for slug in ACCESSORY_SLUGS):
            continue
        canon = canonicalize_platform_url(platform, full_url)
        if canon in seen:
            continue
        seen.add(canon)
        title = a.get_text(" ", strip=True)[:180]
        hits.append(SearchHit(url=canon, title=title, snippet="Direct store search", position=len(hits) + 1))
        if len(hits) >= limit:
            break
    return hits


def build_store_search_url(platform: Platform, query_text: str) -> str:
    encoded = quote_plus(query_text.strip())
    if platform == Platform.FLIPKART:
        return f"https://www.flipkart.com/search?q={encoded}"
    if platform == Platform.CROMA:
        return f"https://www.croma.com/searchB?q={encoded}%3Arelevance&text={encoded}"
    slug = re.sub(r"[^a-z0-9]+", "-", query_text.lower()).strip("-")
    return f"https://www.myntra.com/{slug}"


class SerperSearchClient:
    def __init__(self, settings: Settings, cache=None) -> None:
        self.settings = settings
        # Search results are kept for a day: the same query gives the same listings on a re-run
        self.cache = cache

        # Firecrawl allows few concurrent requests per key; keep searches from flooding it.
        self._firecrawl_sem = asyncio.Semaphore(2)
        # Once Serper says it is out of credits (or the key is bad), stop calling it for this process.
        self._serper_dead = False

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.serper_api_key or self.settings.firecrawl_api_key)

    async def search_raw(self, query: str, num: int = 8) -> list[SearchHit]:
        """Google results via Serper; Firecrawl search when Serper is missing or failing. Cached for a day."""
        key = f"search:v1:{num}:{query}"
        if self.cache:
            try:
                cached = self.cache.get(key)
                if cached:
                    return [SearchHit(**h) for h in cached["hits"]]
            except Exception:
                pass
        hits = await self._search_uncached(query, num)
        if hits and self.cache:
            try:
                self.cache.set(key, {"hits": [h.__dict__ for h in hits]}, ttl_seconds=86400)
            except Exception:
                pass
        return hits

    async def _search_uncached(self, query: str, num: int) -> list[SearchHit]:
        if self.settings.serper_api_key and not self._serper_dead:
            hits, ok = await self._serper_search(query, num)
            if ok:
                # Google now hides many store links behind encrypted "google.com/goto?url=..." redirects
                # that cannot be resolved. Keep the real links, and when too few remain, add Firecrawl's
                # results for the same query.
                real = [h for h in hits if "google.com/goto" not in h.url]
                if len(real) >= 3 or not self.settings.firecrawl_api_key:
                    return real
                more, more_ok = await self._firecrawl_search(query, num)
                seen = {h.url for h in real}
                merged = real + [h for h in (more if more_ok else []) if h.url not in seen]
                for i, h in enumerate(merged, start=1):
                    h.position = i
                return merged
        if self.settings.firecrawl_api_key:
            hits, ok = await self._firecrawl_search(query, num)
            if ok:
                return hits
        if not self.settings.serper_api_key and not self.settings.firecrawl_api_key:
            return await self._duckduckgo_fallback(query, num=num)
        return []

    async def _firecrawl_search(self, query: str, num: int) -> tuple[list[SearchHit], bool]:
        url = "https://api.firecrawl.dev/v1/search"
        headers = {
            "Authorization": f"Bearer {self.settings.firecrawl_api_key}",
            "Content-Type": "application/json",
        }
        payload = {"query": query, "limit": num, "country": "in", "lang": "en"}
        try:
            async with self._firecrawl_sem, httpx.AsyncClient(timeout=30.0) as client:
                resp = None
                for attempt in range(3):
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code == 429 and attempt < 2:
                        wait = min(float(resp.headers.get("retry-after", "5")), 12.0)
                        await asyncio.sleep(wait)
                        continue
                    break
                if resp.status_code >= 400:
                    logger.warning("Firecrawl search HTTP %s for %r: %s", resp.status_code, query, resp.text[:200])
                    return [], False
                data = resp.json().get("data") or []
                if isinstance(data, dict):  # v2 shape: {"web": [...]}
                    data = data.get("web") or []
                hits = [
                    SearchHit(
                        url=item.get("url") or "",
                        title=item.get("title") or "",
                        snippet=item.get("description") or "",
                        position=idx,
                    )
                    for idx, item in enumerate(data, start=1)
                    if item.get("url")
                ]
                logger.info("Firecrawl search %r -> %d hits", query, len(hits))
                return hits, True
        except Exception as exc:
            logger.warning("Firecrawl search error for %r: %r", query, exc)
            return [], False

    async def _serper_search(self, query: str, num: int) -> tuple[list[SearchHit], bool]:
        url = "https://google.serper.dev/search"
        headers = {
            "X-API-KEY": self.settings.serper_api_key,
            "Content-Type": "application/json",
        }
        payload = {"q": query, "gl": "in", "hl": "en", "num": num}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    logger.warning("Serper HTTP %s for %r: %s", resp.status_code, query, resp.text[:200])
                    body = resp.text.lower()
                    if resp.status_code in (401, 403) or "credits" in body:
                        self._serper_dead = True
                    return [], False
                data = resp.json()
                hits: list[SearchHit] = []
                for idx, item in enumerate(data.get("organic") or [], start=1):
                    link = item.get("link") or ""
                    if link:
                        hits.append(
                            SearchHit(
                                url=link,
                                title=item.get("title") or "",
                                snippet=item.get("snippet") or "",
                                position=idx,
                            )
                        )
                return hits, True
        except Exception as exc:
            logger.warning("Serper error for %r: %r", query, exc)
            return [], False

    async def search_platform(
        self,
        platform: Platform,
        queries: list[str],
        max_candidates: int = 4,
        exclude_accessories: bool = False,
        max_queries: int = 4,
    ) -> list[SearchHit]:
        # Run every query (at most max_queries) and interleave their results, so a later, more precise query
        # still contributes even when the first one already returned many listings.
        per_query: list[list[SearchHit]] = []
        for q in queries[:max_queries]:
            raw_hits = await self.search_raw(q, num=10)
            valid = []
            for hit in raw_hits:
                if not is_valid_product_url(platform, hit.url):
                    continue
                if exclude_accessories and any(slug in hit.url.lower() for slug in ACCESSORY_SLUGS):
                    continue
                valid.append(SearchHit(url=canonicalize_platform_url(platform, hit.url), title=hit.title, snippet=hit.snippet))
            per_query.append(valid)

        seen_urls: set[str] = set()
        candidates: list[SearchHit] = []
        for rank in range(max((len(v) for v in per_query), default=0)):
            for valid in per_query:
                if rank < len(valid) and valid[rank].url not in seen_urls:
                    seen_urls.add(valid[rank].url)
                    hit = valid[rank]
                    candidates.append(SearchHit(url=hit.url, title=hit.title, snippet=hit.snippet, position=len(candidates) + 1))
                    if len(candidates) >= max_candidates:
                        return candidates
        return candidates

    async def _duckduckgo_fallback(self, query: str, num: int = 6) -> list[SearchHit]:
        """Zero-key fallback search via DuckDuckGo HTML endpoint for local dev."""
        try:
            async with httpx.AsyncClient(
                timeout=12.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            ) as client:
                resp = await client.post("https://html.duckduckgo.com/html/", data={"q": query})
                if resp.status_code >= 400:
                    return []
                soup = BeautifulSoup(resp.text, "lxml")
                hits: list[SearchHit] = []
                for idx, a in enumerate(soup.select("a.result__a"), start=1):
                    href = a.get("href") or ""
                    if not href.startswith("http"):
                        continue
                    snippet_el = a.find_parent("div", class_="result")
                    snippet = ""
                    if snippet_el:
                        s_el = snippet_el.select_one(".result__snippet")
                        if s_el:
                            snippet = s_el.get_text(" ", strip=True)
                    hits.append(SearchHit(url=href, title=a.get_text(" ", strip=True), snippet=snippet, position=idx))
                    if len(hits) >= num:
                        break
                return hits
        except Exception:
            return []
