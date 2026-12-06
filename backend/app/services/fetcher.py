from dataclasses import dataclass
from typing import Optional
import asyncio
import re
from urllib.parse import urlparse
import httpx

from app.config import Settings

try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession

    HAS_CURL_CFFI = True
except Exception:
    HAS_CURL_CFFI = False


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Upgrade-Insecure-Requests": "1",
}

BLOCK_MARKERS = (
    "type the characters you see in this image",
    "enter the characters you see below",
    "sorry, we just need to make sure you're not a robot",
    "api-services-support@amazon",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "please verify you are a human",
    "access denied",
    "you have been blocked",
    "recaptcha",
    "are you a human?",
    "something went wrong! please try again",
    "enable javascript and cookies to continue",
)


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int
    html: str = ""
    markdown: str = ""
    provider: str = "none"
    blocked: bool = False
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return bool(self.html or self.markdown) and not self.blocked and self.status_code < 400


def is_blocked_response(status_code: int, html: str) -> bool:
    if status_code in (401, 403, 429, 503):
        return True
    if not html or len(html.strip()) < 500:
        return True
    sample = html[:15000].lower()
    if any(marker in sample for marker in BLOCK_MARKERS):
        return True
    # Myntra / Flipkart JS-only empty shell detection
    if "<title>access denied</title>" in sample or "<title>robot check</title>" in sample:
        return True
    return False


HOMEPAGE_TITLE_MARKERS = (
    "online shopping site for mobiles",   # Flipkart homepage
    "online shopping india | buy mobiles",  # Flipkart landing page served to blocked clients
    "online shopping for women, men, kids",  # Myntra homepage
    "online shopping for women men kids",
)


def is_soft_block(requested_url: str, final_url: str, html: str) -> bool:
    """A product URL that came back as the store's homepage (or redirected to it) is a disguised block."""
    req_path = urlparse(requested_url).path.lower()
    if not ("/p/" in req_path or req_path.endswith("/buy")):
        return False
    if urlparse(final_url).path in ("", "/"):
        return True
    m = re.search(r"<title[^>]*>(.*?)</title>", html[:20000], flags=re.I | re.S)
    title = (m.group(1) if m else "").strip().lower()
    if any(marker in title for marker in HOMEPAGE_TITLE_MARKERS):
        return True
    # Flipkart's landing page for blocked clients; never present on real product pages
    if "online shopping india" in html[:300000].lower():
        return True
    # No product data at all (no JSON-LD Product, no Myntra pdpData) = not a real product page
    has_product_ld = re.search(r'"@type"\s*:\s*\[?\s*"Product"', html, flags=re.I)
    return not has_product_ld and "pdpdata" not in html.lower()


class HybridFetcher:
    """
    Tiered page fetcher:
      1. Direct TLS-impersonated HTTP (curl_cffi / httpx)
      2. Firecrawl and/or ScraperAPI (ordered by SCRAPER_PRIORITY)
      3. Optional local Playwright headless browser
    """

    # Max simultaneous requests to one store across ALL running matches. Without this, four
    # concurrent lookups fire ~24 parallel requests at Flipkart/Myntra and get rate-blocked.
    PER_HOST_CONCURRENCY = 2

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._host_semaphores: dict[str, asyncio.Semaphore] = {}
        # Firecrawl's free plan allows 2 concurrent scrapes for the whole key; more get HTTP 429.
        self._firecrawl_sem = asyncio.Semaphore(2)

    def _host_semaphore(self, url: str) -> asyncio.Semaphore:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        sem = self._host_semaphores.get(host)
        if sem is None:
            sem = asyncio.Semaphore(self.PER_HOST_CONCURRENCY)
            self._host_semaphores[host] = sem
        return sem

    async def fetch(self, url: str, *, prefer_js: bool = False) -> FetchResult:
        async with self._host_semaphore(url):
            return await self._fetch_tiers(url, prefer_js=prefer_js)

    async def resolve_redirects(self, url: str) -> str:
        """Follow short-link redirects (e.g., amzn.in) to canonical URL."""
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=10.0,
                headers=DEFAULT_HEADERS,
            ) as client:
                resp = await client.head(url)
                if resp.status_code >= 400:
                    resp = await client.get(url)
                return str(resp.url)
        except Exception:
            return url

    async def _fetch_tiers(self, url: str, *, prefer_js: bool = False) -> FetchResult:
        # Tier 1: Direct HTTP unless caller explicitly requires JS rendering and a cloud scraper is available
        has_cloud_scraper = bool(self.settings.firecrawl_api_key or self.settings.scraperapi_key)
        if not (prefer_js and has_cloud_scraper and self.settings.scraper_priority != "direct_only"):
            direct = await self._fetch_direct(url)
            if direct.ok:
                return direct
        else:
            direct = FetchResult(url=url, final_url=url, status_code=0, blocked=True, error="Skipped direct for JS")

        if self.settings.scraper_priority == "direct_only":
            if self.settings.enable_playwright:
                pw = await self._fetch_playwright(url)
                if pw.ok:
                    return pw
            return direct

        # Tier 2: Cloud Anti-Bot Scrapers (supports both Firecrawl and ScraperAPI)
        for provider_fn in self._cloud_provider_order(prefer_js=prefer_js):
            res = await provider_fn(url, prefer_js=prefer_js)
            if res.ok:
                return res
            direct.error = f"{direct.error}; {res.provider}: {res.error}"

        # Tier 3: Local Playwright fallback if enabled
        if self.settings.enable_playwright:
            pw = await self._fetch_playwright(url)
            if pw.ok:
                return pw

        return direct

    def _cloud_provider_order(self, *, prefer_js: bool):
        providers = []
        has_fc = bool(self.settings.firecrawl_api_key)
        has_sa = bool(self.settings.scraperapi_key)

        if self.settings.scraper_priority == "scraperapi_first":
            if has_sa:
                providers.append(self._fetch_scraperapi)
            if has_fc:
                providers.append(self._fetch_firecrawl)
        elif self.settings.scraper_priority == "firecrawl_first":
            if has_fc:
                providers.append(self._fetch_firecrawl)
            if has_sa:
                providers.append(self._fetch_scraperapi)
        else:  # "auto": Firecrawl gives clean markdown+html at 1 credit even with JS; ScraperAPI is strong fallback
            if has_fc:
                providers.append(self._fetch_firecrawl)
            if has_sa:
                providers.append(self._fetch_scraperapi)
        return providers

    async def _fetch_direct(self, url: str) -> FetchResult:
        # Try curl_cffi first for Chrome TLS fingerprint
        if HAS_CURL_CFFI:
            try:
                async with CurlAsyncSession(impersonate="chrome124", timeout=self.settings.request_timeout_seconds) as s:
                    resp = await s.get(url, headers=DEFAULT_HEADERS, allow_redirects=True)
                    html = resp.text or ""
                    blocked = is_blocked_response(resp.status_code, html) or is_soft_block(url, str(resp.url), html)
                    return FetchResult(
                        url=url,
                        final_url=str(resp.url),
                        status_code=resp.status_code,
                        html=html,
                        provider="direct_curl_cffi",
                        blocked=blocked,
                        error=("Blocked or redirected to homepage" if blocked else None),
                    )
            except Exception as exc:
                last_err = str(exc)
        else:
            last_err = ""

        # Plain httpx fallback
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=self.settings.request_timeout_seconds,
                headers=DEFAULT_HEADERS,
            ) as client:
                resp = await client.get(url)
                html = resp.text or ""
                blocked = is_blocked_response(resp.status_code, html) or is_soft_block(url, str(resp.url), html)
                return FetchResult(
                    url=url,
                    final_url=str(resp.url),
                    status_code=resp.status_code,
                    html=html,
                    provider="direct_httpx",
                    blocked=blocked,
                    error=("Blocked or redirected to homepage" if blocked else None),
                )
        except Exception as exc:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=0,
                provider="direct_httpx",
                blocked=True,
                error=last_err or str(exc),
            )

    async def _fetch_firecrawl(self, url: str, *, prefer_js: bool = False) -> FetchResult:
        endpoint = "https://api.firecrawl.dev/v1/scrape"
        headers = {
            "Authorization": f"Bearer {self.settings.firecrawl_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "url": url,
            # rawHtml keeps <script> tags: Myntra pdpData (colour) and JSON-LD Product live there
            "formats": ["rawHtml", "markdown"],
            "onlyMainContent": False,
            "waitFor": 2000 if prefer_js else 800,
            "location": {"country": "IN", "languages": ["en-IN", "en"]},
        }
        try:
            async with self._firecrawl_sem, httpx.AsyncClient(
                timeout=max(self.settings.request_timeout_seconds, 45.0)
            ) as client:
                resp = await client.post(endpoint, headers=headers, json=payload)
                for _ in range(2):  # rate-limited: wait as told (capped) and retry
                    if resp.status_code != 429:
                        break
                    try:
                        wait = min(float(resp.headers.get("retry-after", "5")), 12.0)
                    except ValueError:
                        wait = 5.0
                    await asyncio.sleep(wait)
                    resp = await client.post(endpoint, headers=headers, json=payload)
                if resp.status_code >= 400:
                    return FetchResult(
                        url=url,
                        final_url=url,
                        status_code=resp.status_code,
                        provider="firecrawl",
                        blocked=True,
                        error=f"Firecrawl HTTP {resp.status_code}: {resp.text[:120]}",
                    )
                data = resp.json()
                inner = data.get("data") or {}
                html = inner.get("rawHtml") or inner.get("html") or ""
                markdown = inner.get("markdown") or ""
                meta = inner.get("metadata") or {}
                final_url = meta.get("sourceURL") or meta.get("url") or url
                status_code = int(meta.get("statusCode") or 200)
                blocked = is_blocked_response(status_code, html) and len(markdown.strip()) < 300
                return FetchResult(
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    html=html,
                    markdown=markdown,
                    provider="firecrawl",
                    blocked=blocked,
                    error="Firecrawl returned blocked page" if blocked else None,
                )
        except Exception as exc:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=0,
                provider="firecrawl",
                blocked=True,
                error=str(exc),
            )

    async def _fetch_scraperapi(self, url: str, *, prefer_js: bool = False) -> FetchResult:
        endpoint = "https://api.scraperapi.com/"
        params = {
            "api_key": self.settings.scraperapi_key,
            "url": url,
            "country_code": "in",
        }
        if prefer_js:
            params["render"] = "true"
        try:
            async with httpx.AsyncClient(timeout=max(self.settings.request_timeout_seconds, 45.0)) as client:
                resp = await client.get(endpoint, params=params)
                html = resp.text or ""
                blocked = is_blocked_response(resp.status_code, html)
                # Retry once with render=true if standard scrape returned JS-blocked shell
                if blocked and not prefer_js:
                    params["render"] = "true"
                    resp = await client.get(endpoint, params=params)
                    html = resp.text or ""
                    blocked = is_blocked_response(resp.status_code, html)
                return FetchResult(
                    url=url,
                    final_url=url,
                    status_code=resp.status_code,
                    html=html,
                    provider="scraperapi",
                    blocked=blocked,
                    error="ScraperAPI blocked" if blocked else None,
                )
        except Exception as exc:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=0,
                provider="scraperapi",
                blocked=True,
                error=str(exc),
            )

    async def _fetch_playwright(self, url: str) -> FetchResult:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=0,
                provider="playwright",
                blocked=True,
                error="Playwright not installed",
            )

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    user_agent=USER_AGENT,
                    locale="en-IN",
                    viewport={"width": 1366, "height": 768},
                )
                page = await context.new_page()
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.0)
                html = await page.content()
                final_url = page.url
                status_code = resp.status if resp else 200
                await browser.close()
                blocked = is_blocked_response(status_code, html)
                return FetchResult(
                    url=url,
                    final_url=final_url,
                    status_code=status_code,
                    html=html,
                    provider="playwright",
                    blocked=blocked,
                    error="Playwright blocked" if blocked else None,
                )
        except Exception as exc:
            return FetchResult(
                url=url,
                final_url=url,
                status_code=0,
                provider="playwright",
                blocked=True,
                error=str(exc),
            )
