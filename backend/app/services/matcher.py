import asyncio
import json
import re
from typing import Any, Optional
from bs4 import BeautifulSoup

from app.models.schemas import (
    CandidatePage,
    CanonicalProduct,
    Category,
    MatchVerdict,
    Platform,
    PlatformResult,
    StockStatus,
)
from app.services.fetcher import HybridFetcher
from app.services.llm import LLMClient
from app.services.normalizer import (
    brands_match,
    colours_compatible,
    detect_stock_from_page,
    extract_json_ld_products,
    normalize_brand,
    parse_ram_storage,
    parse_screen_size_inches,
    screen_sizes_match,
)
from app.services.search import SearchHit, SerperSearchClient


PLATFORM_DISPLAY_NAMES = {
    Platform.FLIPKART: "Flipkart",
    Platform.CROMA: "Croma",
    Platform.MYNTRA: "Myntra",
}


def _extract_myntra_pdp_json(html: str) -> Optional[dict[str, Any]]:
    """Myntra embeds full product metadata and variant stock inside window.__myx."""
    if not html or "pdpData" not in html:
        return None
    m = re.search(r"window\.__myx\s*=\s*(\{.*?\})\s*</script>", html, flags=re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
        return data.get("pdpData") if isinstance(data, dict) else None
    except Exception:
        return None


def _extract_croma_next_json(html: str) -> Optional[dict[str, Any]]:
    if not html or "__NEXT_DATA__" not in html:
        return None
    soup = BeautifulSoup(html, "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None
    try:
        return json.loads(script.string)
    except Exception:
        return None


def parse_candidate_page(
    platform: Platform,
    hit: SearchHit,
    html: str,
    markdown: str,
    provider: str,
    error: Optional[str] = None,
) -> CandidatePage:
    json_ld = extract_json_ld_products(html)
    soup = BeautifulSoup(html, "lxml") if html else None

    title = ""
    brand = None
    price = None
    image_url = None
    colour = None
    model_code = None
    specs_text_parts: list[str] = []
    availability, signals = detect_stock_from_page(html, markdown, json_ld)

    # 1. JSON-LD extraction (common across Flipkart, Croma, Myntra)
    for item in json_ld:
        title = title or str(item.get("name") or "")
        if not brand:
            b = item.get("brand")
            if isinstance(b, dict):
                brand = b.get("name")
            elif isinstance(b, str):
                brand = b
        colour = colour or item.get("color")
        model_code = model_code or item.get("mpn") or item.get("model")
        if not image_url:
            img = item.get("image")
            if isinstance(img, list) and img:
                image_url = str(img[0])
            elif isinstance(img, str):
                image_url = img
        if not price:
            offers = item.get("offers")
            offer = offers[0] if isinstance(offers, list) and offers else offers
            if isinstance(offer, dict) and offer.get("price"):
                price = f"₹{offer['price']}"

    # 2. Platform-specific structured extraction
    if platform == Platform.MYNTRA:
        pdp = _extract_myntra_pdp_json(html)
        if pdp:
            title = pdp.get("name") or title
            if isinstance(pdp.get("brand"), dict):
                brand = pdp["brand"].get("name") or brand
            colour = pdp.get("baseColour") or colour
            p_price = (pdp.get("price") or {}).get("discounted") or (pdp.get("price") or {}).get("mrp")
            if p_price:
                price = f"₹{p_price}"
            media = ((pdp.get("media") or {}).get("albums") or [{}])[0].get("images") or []
            if media and not image_url:
                image_url = media[0].get("src")
            sizes = pdp.get("sizes") or []
            if sizes:
                any_avail = any(bool(s.get("available")) for s in sizes if isinstance(s, dict))
                availability = StockStatus.IN_STOCK if any_avail else StockStatus.OUT_OF_STOCK
                signals.append(f"myntra_sizes_available:{any_avail}")
            style_id = pdp.get("id")
            if style_id:
                specs_text_parts.append(f"Style ID: {style_id}")
            flags = pdp.get("productDetails") or []
            for d in flags:
                if isinstance(d, dict) and d.get("description"):
                    specs_text_parts.append(str(d["description"]))

    if soup:
        h1 = soup.find("h1")
        if h1 and not title:
            title = h1.get_text(" ", strip=True)
        if not title and soup.title:
            title = soup.title.get_text(" ", strip=True)

        # Capture spec tables / highlights on Flipkart & Croma
        for row in soup.select("table tr, li._7eSDEz, li.J\\+igdf, .cp-specification li, .pdp-product-description-content li"):
            txt = row.get_text(" ", strip=True)
            if txt and len(txt) < 240:
                specs_text_parts.append(txt)

        if not image_url:
            og_img = soup.find("meta", property="og:image")
            if og_img and og_img.get("content"):
                image_url = og_img["content"]

        if not price:
            for sel in ("div.Nx9bqj.CxhGGd", "span.amount", ".pdp-price strong", "[data-testid='price']"):
                el = soup.select_one(sel)
                if el:
                    price = el.get_text(" ", strip=True)
                    break

    title = (title or hit.title).strip()
    combined_text = "\n".join(
        [title, hit.snippet, " | ".join(specs_text_parts[:30]), markdown[:2000] if markdown else ""]
    )

    ram_gb, storage_gb = parse_ram_storage(combined_text)
    screen_size = parse_screen_size_inches(combined_text)

    if not brand and title:
        brand = title.split()[0]

    # Look for colour in spec lines if missing
    if not colour:
        col_m = re.search(r"(?:Color|Colour)\s*[:|\-]\s*([A-Za-z][A-Za-z\s/&'-]{1,35})", combined_text, re.I)
        if col_m:
            colour = col_m.group(1).strip()

    if not model_code:
        mc_m = re.search(r"(?:Model Number|Model Name|Style Code)\s*[:|\-]\s*([A-Z0-9][A-Z0-9\-/]{3,24})", combined_text, re.I)
        if mc_m:
            model_code = mc_m.group(1).strip()

    return CandidatePage(
        platform=platform,
        url=hit.url,
        title=title,
        snippet=hit.snippet,
        brand=brand,
        model_code=model_code,
        ram_gb=ram_gb,
        storage_gb=storage_gb,
        screen_size_inches=screen_size,
        colour=colour,
        price=price,
        image_url=image_url,
        availability=availability,
        availability_signals=signals,
        raw_text=combined_text[:3000],
        fetch_provider=provider,
        fetch_error=error,
    )


def apply_hard_guardrails(source: CanonicalProduct, cand: CandidatePage) -> Optional[MatchVerdict]:
    """
    Returns a rejecting MatchVerdict immediately when a mandatory deterministic rule
    is clearly violated; returns None if candidate passes to semantic/AI verification.
    """
    if cand.brand and source.brand and not brands_match(source.brand, cand.brand, source.brand_aliases):
        # Double-check if source brand appears in candidate title before rejecting
        norm_src = normalize_brand(source.brand)
        if norm_src and norm_src not in cand.title.lower():
            return MatchVerdict(
                verdict="different_product",
                confidence=0.95,
                reason=f"Brand mismatch ({cand.brand} vs {source.brand}).",
                brand_match=False,
            )

    if source.category == Category.SMARTPHONES:
        if source.ram_gb and cand.ram_gb and source.ram_gb != cand.ram_gb:
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.95,
                reason=f"Found {cand.ram_gb}GB RAM variant instead of {source.ram_gb}GB.",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )
        if source.storage_gb and cand.storage_gb and source.storage_gb != cand.storage_gb:
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.95,
                reason=f"Found {cand.storage_gb}GB storage variant instead of {source.storage_gb}GB.",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )

    elif source.category == Category.TELEVISIONS:
        if source.screen_size_inches and cand.screen_size_inches:
            if not screen_sizes_match(source.screen_size_inches, cand.screen_size_inches):
                return MatchVerdict(
                    verdict="wrong_variant",
                    confidence=0.95,
                    reason=f"Found {cand.screen_size_inches}\" TV instead of {source.screen_size_inches}\".",
                    brand_match=True,
                    model_match=True,
                    attribute_match=False,
                )

    elif source.category in (Category.SNEAKERS, Category.APPAREL):
        compat = colours_compatible(source.colour, cand.colour)
        if compat is False:
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.9,
                reason=f"Colour mismatch ({cand.colour} vs {source.colour}).",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )

    return None


def _heuristic_verdict(source: CanonicalProduct, cand: CandidatePage) -> MatchVerdict:
    """Deterministic fallback when no LLM API key is configured."""
    brand_ok = brands_match(source.brand, cand.brand or "", source.brand_aliases) or (
        normalize_brand(source.brand) in cand.title.lower()
    )
    if not brand_ok:
        return MatchVerdict(verdict="different_product", confidence=0.8, reason="Brand does not match.")

    # Model code exact match is strongest signal
    if source.model_code and len(source.model_code) >= 5:
        if source.model_code.lower() in cand.raw_text.lower():
            return MatchVerdict(
                verdict="exact_match",
                confidence=0.9,
                reason=f"Exact model code {source.model_code} and specs match.",
                brand_match=True,
                model_match=True,
                attribute_match=True,
            )

    # Token overlap on model_name
    stop = {"5g", "4g", "with", "for", "men", "women", "smart", "led", "tv", "the", "and"}
    model_tokens = [t for t in re.findall(r"[a-z0-9]+", source.model_name.lower()) if t not in stop and len(t) > 1]
    cand_lower = cand.raw_text.lower()
    if not model_tokens:
        return MatchVerdict(verdict="different_product", confidence=0.5, reason="Insufficient model tokens.")

    hits = sum(1 for t in model_tokens if t in cand_lower)
    ratio = hits / len(model_tokens)

    # Check mandatory category attribute presence
    attr_ok = True
    if source.category == Category.SMARTPHONES:
        attr_ok = (source.ram_gb == cand.ram_gb or source.ram_gb is None) and (
            source.storage_gb == cand.storage_gb or source.storage_gb is None
        )
    elif source.category == Category.TELEVISIONS:
        attr_ok = screen_sizes_match(source.screen_size_inches, cand.screen_size_inches) if source.screen_size_inches else True
    elif source.category in (Category.SNEAKERS, Category.APPAREL):
        compat = colours_compatible(source.colour, cand.colour or cand.title)
        attr_ok = compat is not False

    if ratio >= 0.65 and attr_ok:
        return MatchVerdict(
            verdict="exact_match",
            confidence=round(min(0.88, 0.55 + ratio * 0.35), 2),
            reason="Brand, model tokens, and required category attributes align.",
            brand_match=True,
            model_match=True,
            attribute_match=True,
        )
    if ratio >= 0.65 and not attr_ok:
        return MatchVerdict(
            verdict="wrong_variant",
            confidence=0.75,
            reason="Same product model, but required variant attribute did not match.",
            brand_match=True,
            model_match=True,
            attribute_match=False,
        )
    return MatchVerdict(verdict="different_product", confidence=0.7, reason="Model name did not sufficiently match.")


class ProductMatcherService:
    def __init__(
        self,
        fetcher: HybridFetcher,
        search: SerperSearchClient,
        llm: LLMClient,
    ) -> None:
        self.fetcher = fetcher
        self.search = search
        self.llm = llm

    async def match_platform(self, source: CanonicalProduct, platform: Platform) -> PlatformResult:
        p_name = PLATFORM_DISPLAY_NAMES[platform]
        queries = source.search_queries.get(platform.value) or [
            f"site:{platform.value}.com {source.brand} {source.model_name}"
        ]

        hits = await self.search.search_platform(platform, queries, max_candidates=4)
        if not hits:
            warning = None
            if not self.search.is_configured:
                warning = "SERPER_API_KEY not configured; fallback search returned 0 results."
            return PlatformResult(
                platform=platform,
                platform_name=p_name,
                status=StockStatus.NOT_LISTED,
                reason=f"No matching {source.brand} {source.model_name} listing found on {p_name}.",
                confidence=0.85,
                candidates_checked=0,
                warning=warning,
            )

        # Fetch candidate pages concurrently with bounded concurrency
        sem = asyncio.Semaphore(3)
        prefer_js = platform == Platform.MYNTRA

        async def _load(hit: SearchHit) -> CandidatePage:
            async with sem:
                res = await self.fetcher.fetch(hit.url, prefer_js=prefer_js)
                return parse_candidate_page(
                    platform=platform,
                    hit=hit,
                    html=res.html,
                    markdown=res.markdown,
                    provider=res.provider,
                    error=res.error if not res.ok else None,
                )

        candidates = await asyncio.gather(*[_load(h) for h in hits])
        providers_used = sorted({c.fetch_provider for c in candidates if c.fetch_provider != "none"})

        # Apply deterministic guardrails first
        surviving: list[tuple[int, CandidatePage]] = []
        rejected_notes: list[str] = []
        for idx, cand in enumerate(candidates):
            hard_reject = apply_hard_guardrails(source, cand)
            if hard_reject is not None:
                if hard_reject.verdict == "wrong_variant" and hard_reject.reason:
                    rejected_notes.append(hard_reject.reason)
            else:
                surviving.append((idx, cand))

        verdicts: dict[int, MatchVerdict] = {}
        if surviving:
            verdicts = await self._verify_batch_with_llm(source, surviving)
            for idx, cand in surviving:
                if idx not in verdicts:
                    verdicts[idx] = _heuristic_verdict(source, cand)

        # Collect exact matches (prefer IN_STOCK over OUT_OF_STOCK)
        exact_matches: list[tuple[CandidatePage, MatchVerdict]] = []
        for idx, cand in surviving:
            v = verdicts.get(idx)
            if not v:
                continue
            if v.verdict == "exact_match":
                exact_matches.append((cand, v))
            elif v.verdict == "wrong_variant" and v.reason:
                rejected_notes.append(v.reason)

        if not exact_matches:
            blocked_count = sum(1 for c in candidates if c.fetch_error)
            warning = None
            if blocked_count == len(candidates) and candidates:
                warning = (
                    f"{p_name} blocked direct scraping for all {blocked_count} candidates. "
                    "Add FIRECRAWL_API_KEY or SCRAPERAPI_KEY for reliable verification."
                )
            closest_note = rejected_notes[0] if rejected_notes else None
            reason = f"Exact product/variant is not listed on {p_name}."
            if closest_note:
                reason = f"Exact match not listed on {p_name} ({closest_note})."
            return PlatformResult(
                platform=platform,
                platform_name=p_name,
                status=StockStatus.NOT_LISTED,
                reason=reason,
                confidence=0.8,
                closest_rejected_note=closest_note,
                candidates_checked=len(candidates),
                providers_used=providers_used,
                warning=warning,
            )

        # Rank exact matches: IN_STOCK first, then highest confidence
        def _rank(pair: tuple[CandidatePage, MatchVerdict]) -> tuple[int, float]:
            cand, v = pair
            stock_score = 2 if cand.availability == StockStatus.IN_STOCK else (1 if cand.availability is None else 0)
            return (stock_score, v.confidence)

        best_cand, best_verdict = max(exact_matches, key=_rank)
        final_status = best_cand.availability or StockStatus.IN_STOCK
        warning = None
        if best_cand.availability is None:
            warning = f"Matched listing on {p_name}, but live stock badge was ambiguous (page provider: {best_cand.fetch_provider})."

        return PlatformResult(
            platform=platform,
            platform_name=p_name,
            status=final_status,
            product_url=best_cand.url,
            matched_title=best_cand.title,
            price=best_cand.price,
            image_url=best_cand.image_url,
            reason=best_verdict.reason or f"Exact match verified on {p_name}.",
            confidence=best_verdict.confidence,
            closest_rejected_note=rejected_notes[0] if rejected_notes else None,
            candidates_checked=len(candidates),
            providers_used=providers_used,
            warning=warning,
        )

    async def _verify_batch_with_llm(
        self,
        source: CanonicalProduct,
        surviving: list[tuple[int, CandidatePage]],
    ) -> dict[int, MatchVerdict]:
        if not self.llm.is_configured:
            return {}

        rule_desc = {
            Category.SMARTPHONES: f"Brand + Model + exact RAM ({source.ram_gb}GB) and Storage ({source.storage_gb}GB) MUST match.",
            Category.TELEVISIONS: f"Brand + Model + exact Screen Size ({source.screen_size_inches} inches; note 139cm=55\", 108cm=43\", 164cm=65\") MUST match.",
            Category.SNEAKERS: f"Brand + Model/Silhouette + Colour ({source.colour}) MUST match.",
            Category.APPAREL: f"Brand + Garment Style/Model + Colour ({source.colour}) MUST match.",
        }.get(source.category, "Brand + Model MUST match.")

        cand_blocks = []
        image_urls: list[str] = []
        use_images = source.category in (Category.SNEAKERS, Category.APPAREL)
        if use_images and source.image_url:
            image_urls.append(source.image_url)

        for idx, cand in surviving:
            if use_images and cand.image_url and len(image_urls) < 3:
                image_urls.append(cand.image_url)
            cand_blocks.append(
                f"""Candidate #{idx}:
URL: {cand.url}
Title: {cand.title}
Detected Brand: {cand.brand}
Model Code: {cand.model_code}
RAM/Storage: {cand.ram_gb}GB / {cand.storage_gb}GB
Screen Size: {cand.screen_size_inches}"
Colour: {cand.colour}
Excerpt: {cand.raw_text[:700]}"""
            )

        prompt = f"""Compare the Amazon source product against each candidate listing.

MATCHING RULE FOR THIS CATEGORY ({source.category.value}):
{rule_desc}

AMAZON SOURCE PRODUCT:
Title: {source.title}
Brand: {source.brand} (aliases: {source.brand_aliases})
Model Name: {source.model_name}
Model Code: {source.model_code}
RAM: {source.ram_gb} GB | Storage: {source.storage_gb} GB
Screen Size: {source.screen_size_inches} inches
Colour: {source.colour} (family: {source.colour_family})

CANDIDATES:
{chr(10).join(cand_blocks)}

Return JSON with key "verdicts" mapping string candidate index (e.g. "0") to:
{{
  "verdict": "exact_match" | "wrong_variant" | "different_product",
  "confidence": 0.0 to 1.0,
  "reason": "1 concise sentence explaining why",
  "brand_match": true/false,
  "model_match": true/false,
  "attribute_match": true/false
}}
Be strict: if the model matches but RAM, storage, screen size, or colour is different, mark "wrong_variant", NEVER "exact_match"."""

        resp = await self.llm.generate_json(
            prompt,
            system_instruction="You are a strict e-commerce product matching judge. Never accept a wrong variant.",
            image_urls=image_urls if use_images else None,
        )
        if not resp or not isinstance(resp.get("verdicts"), dict):
            return {}

        out: dict[int, MatchVerdict] = {}
        for k, v in resp["verdicts"].items():
            try:
                idx = int(k)
                out[idx] = MatchVerdict(
                    verdict=str(v.get("verdict", "different_product")),
                    confidence=float(v.get("confidence", 0.5)),
                    reason=str(v.get("reason", "")),
                    brand_match=bool(v.get("brand_match", False)),
                    model_match=bool(v.get("model_match", False)),
                    attribute_match=bool(v.get("attribute_match", False)),
                )
            except Exception:
                continue
        return out
