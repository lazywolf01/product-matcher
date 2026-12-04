import re
from typing import Any, Optional
from bs4 import BeautifulSoup

from app.models.schemas import CanonicalProduct, Category, CATEGORY_PLATFORMS
from app.services.fetcher import HybridFetcher
from app.services.llm import LLMClient
from app.services.normalizer import (
    extract_json_ld_products,
    normalize_brand,
    normalize_colour,
    parse_ram_storage,
    parse_screen_size_inches,
)
from app.services.search import SerperSearchClient


ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)


def extract_asin(url: str) -> str:
    m = ASIN_RE.search(url)
    return m.group(1).upper() if m else ""


def is_amazon_url(url: str) -> bool:
    return bool(re.search(r"https?://(?:www\.|m\.)?(?:amazon\.[a-z.]+|amzn\.in|amzn\.to|a\.co)/", url, re.I))


def _guess_category_heuristic(text: str) -> Category:
    lower = text.lower()
    if any(k in lower for k in ("smartphone", "5g mobile", "mobile phone", "iphone", "galaxy s", "oneplus", "redmi", "ram", "snapdragon", "dimensity")) and (
        "tv" not in lower or "smartphone" in lower or "iphone" in lower
    ):
        if any(k in lower for k in ("gb ram", "mah", "5g", "smartphone", "iphone", "pixel ", "oneplus ", "redmi ", "realme ", "iqoo ")):
            return Category.SMARTPHONES
    if any(k in lower for k in ("smart tv", "led tv", "oled tv", "qled tv", "4k ultra hd", "television", "bravia", "webos", "tizen")):
        return Category.TELEVISIONS
    if any(k in lower for k in ("sneaker", "running shoe", "walking shoe", "casual shoe", "trainer", "jordan", "air force", "dunk low", "ultraboost", "footwear")):
        return Category.SNEAKERS
    if any(k in lower for k in ("t-shirt", "tshirt", "polo", "jersey", "crew neck", "round neck", "collar tee", "henley")):
        return Category.APPAREL
    return Category.UNSUPPORTED


def _parse_amazon_html(html: str, markdown: str, final_url: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml") if html else None
    json_ld = extract_json_ld_products(html)

    title = ""
    brand = ""
    price = ""
    image_url = ""
    bullets: list[str] = []
    specs: dict[str, str] = {}

    if soup:
        t_el = soup.select_one("#productTitle, h1#title, h1")
        if t_el:
            title = t_el.get_text(" ", strip=True)

        b_el = soup.select_one("#bylineInfo, a#brand")
        if b_el:
            brand = b_el.get_text(" ", strip=True)

        p_el = soup.select_one(".a-price .a-offscreen, #priceblock_ourprice, #priceblock_dealprice")
        if p_el:
            price = p_el.get_text(" ", strip=True)

        img_el = soup.select_one("#landingImage, #imgBlkFront")
        if img_el:
            image_url = img_el.get("data-old-hires") or img_el.get("src") or ""

        for li in soup.select("#feature-bullets li span.a-list-item"):
            txt = li.get_text(" ", strip=True)
            if txt:
                bullets.append(txt)

        # Spec tables on Amazon
        for row in soup.select(
            "#productDetails_techSpec_section_1 tr, "
            "#productDetails_techSpec_section_2 tr, "
            "#productDetails_detailBullets_sections1 tr, "
            ".prodDetTable tr"
        ):
            th = row.find("th")
            td = row.find("td")
            if th and td:
                k = th.get_text(" ", strip=True)
                v = td.get_text(" ", strip=True).replace("\u200e", "").strip()
                if k and v:
                    specs[k] = v

        # Detail bullets fallback
        for li in soup.select("#detailBullets_feature_div li span.a-list-item"):
            parts = [p.strip() for p in li.get_text(" ", strip=True).replace("\u200e", "").split(":", 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                specs.setdefault(parts[0], parts[1])

        # Selected variation attributes (crucial for colour / size / RAM!)
        for sel in soup.select("#twister [id^='variation_'] .selection, #twister-plus-inline-twister .selection"):
            parent = sel.find_parent(id=re.compile(r"^variation_"))
            key = parent.get("id", "variation").replace("variation_", "").replace("_name", "") if parent else "selected_variant"
            val = sel.get_text(" ", strip=True)
            if val:
                specs[f"selected_{key}"] = val

    # JSON-LD enrichment
    for item in json_ld:
        title = title or str(item.get("name") or "")
        if not brand and isinstance(item.get("brand"), dict):
            brand = str(item["brand"].get("name") or "")
        elif not brand and isinstance(item.get("brand"), str):
            brand = item["brand"]
        if not image_url:
            img = item.get("image")
            if isinstance(img, list) and img:
                image_url = str(img[0])
            elif isinstance(img, str):
                image_url = img
        if not price and isinstance(item.get("offers"), dict):
            p = item["offers"].get("price")
            if p:
                price = f"₹{p}"

    if not title and markdown:
        first_line = next((ln.strip("# ").strip() for ln in markdown.splitlines() if ln.strip()), "")
        title = first_line[:220]

    return {
        "title": title,
        "brand": brand,
        "price": price,
        "image_url": image_url,
        "bullets": bullets[:8],
        "specs": specs,
        "markdown_excerpt": markdown[:3500] if markdown else "",
        "final_url": final_url,
    }


def _build_default_queries(product: CanonicalProduct) -> dict[str, list[str]]:
    platforms = CATEGORY_PLATFORMS.get(product.category, [])
    queries: dict[str, list[str]] = {}
    for p in platforms:
        domain = f"{p.value}.com"
        q_list: list[str] = []
        if product.model_code and len(product.model_code) >= 5:
            q_list.append(f'site:{domain} "{product.model_code}"')

        if product.category == Category.SMARTPHONES:
            attr = f"{product.ram_gb}GB {product.storage_gb}GB" if product.ram_gb and product.storage_gb else ""
            q_list.append(f"site:{domain} {product.brand} {product.model_name} {attr}".strip())
        elif product.category == Category.TELEVISIONS:
            inch = f"{int(product.screen_size_inches)} inch" if product.screen_size_inches else ""
            q_list.append(f"site:{domain} {product.brand} {product.model_name} {inch} TV".strip())
        else:
            col = product.colour or product.colour_family or ""
            q_list.append(f"site:{domain} {product.brand} {product.model_name} {col}".strip())

        q_list.append(f"site:{domain} {product.brand} {product.model_name}".strip())
        # Deduplicate preserving order
        seen: set[str] = set()
        queries[p.value] = [q for q in q_list if not (q in seen or seen.add(q))]
    return queries


class AmazonExtractor:
    def __init__(
        self,
        fetcher: HybridFetcher,
        llm: LLMClient,
        search: SerperSearchClient,
    ) -> None:
        self.fetcher = fetcher
        self.llm = llm
        self.search = search

    async def extract(self, raw_url: str) -> CanonicalProduct:
        resolved_url = await self.fetcher.resolve_redirects(raw_url.strip())
        asin = extract_asin(resolved_url) or extract_asin(raw_url)

        fetch_res = await self.fetcher.fetch(resolved_url)
        parsed = _parse_amazon_html(fetch_res.html, fetch_res.markdown, fetch_res.final_url)
        provider = fetch_res.provider

        # Fallback to Serper snippet by ASIN if Amazon blocked and no scraper succeeded
        if not parsed["title"] and asin and self.search.is_configured:
            serp_hits = await self.search.search_raw(f'site:amazon.in "{asin}"', num=3)
            if serp_hits:
                parsed["title"] = serp_hits[0].title
                parsed["markdown_excerpt"] = serp_hits[0].snippet
                provider = "serper_fallback"

        if not parsed["title"]:
            raise ValueError(
                "Could not read the Amazon product page (blocked or invalid link). "
                "Add a FIRECRAWL_API_KEY or SCRAPERAPI_KEY in .env to bypass Amazon anti-bot checks."
            )

        # Normalize via LLM when available; fall back to deterministic heuristics
        canonical = await self._normalize_with_llm(parsed, resolved_url, asin, provider)
        if canonical is None:
            canonical = self._normalize_heuristic(parsed, resolved_url, asin, provider)

        if not canonical.search_queries:
            canonical.search_queries = _build_default_queries(canonical)
        else:
            # Ensure every required target platform has fallback queries
            defaults = _build_default_queries(canonical)
            for p_key, q_list in defaults.items():
                existing = canonical.search_queries.get(p_key) or []
                merged = existing + [q for q in q_list if q not in existing]
                canonical.search_queries[p_key] = merged[:3]

        return canonical

    async def _normalize_with_llm(
        self,
        parsed: dict[str, Any],
        url: str,
        asin: str,
        provider: str,
    ) -> Optional[CanonicalProduct]:
        if not self.llm.is_configured:
            return None

        spec_lines = "\n".join(f"- {k}: {v}" for k, v in list(parsed["specs"].items())[:25])
        bullet_lines = "\n".join(f"- {b}" for b in parsed["bullets"])
        prompt = f"""Extract canonical product details from this Amazon India listing.

URL: {url}
ASIN: {asin}
Title: {parsed['title']}
Raw Brand: {parsed['brand']}
Specs:
{spec_lines}
Bullets:
{bullet_lines}
Extra text:
{parsed['markdown_excerpt'][:1500]}

Return a JSON object with these exact keys:
- "category": one of "smartphones", "televisions", "sneakers", "apparel", "unsupported"
  (use "apparel" ONLY for T-shirts, polos, or jerseys)
- "brand": clean canonical brand name (e.g., "Apple", "Samsung", "Nike", "U.S. Polo Assn.")
- "brand_aliases": list of alternative names/sub-brands if any (e.g., ["USPA"])
- "model_name": clean product/model name WITHOUT brand, RAM/storage, colour, or marketing filler (e.g., "Galaxy S24 5G", "Air Force 1 '07", "Bravia 2 4K Ultra HD Smart LED Google TV")
- "model_code": exact manufacturer model/part/style code if present (e.g., "SM-S921B", "K-55S25B", "CW2288-111"), else null
- "ram_gb": integer RAM in GB for smartphones (else null)
- "storage_gb": integer storage in GB for smartphones (else null, convert 1TB -> 1024)
- "screen_size_inches": number in inches for televisions (else null; convert cm to nearest standard TV inch size like 43, 55, 65)
- "colour": exact colour / colourway string if relevant (e.g., "Midnight Black", "White/Black", "Navy Blue"), else null
- "colour_family": base colour word (e.g., "black", "white", "blue", "red"), else null
"""
        data = await self.llm.generate_json(
            prompt,
            system_instruction="You are a precise e-commerce product entity extractor. Never invent attributes not supported by the text.",
        )
        if not data:
            return None

        try:
            cat_raw = str(data.get("category", "unsupported")).lower().strip()
            category = Category(cat_raw) if cat_raw in {c.value for c in Category} else Category.UNSUPPORTED
        except Exception:
            category = Category.UNSUPPORTED

        # Cross-verify numeric specs with deterministic parsers if LLM missed them
        full_text = f"{parsed['title']} {spec_lines} {bullet_lines}"
        ram_gb = data.get("ram_gb")
        storage_gb = data.get("storage_gb")
        if category == Category.SMARTPHONES and (ram_gb is None or storage_gb is None):
            d_ram, d_storage = parse_ram_storage(full_text)
            ram_gb = ram_gb or d_ram
            storage_gb = storage_gb or d_storage

        screen_inches = data.get("screen_size_inches")
        if category == Category.TELEVISIONS and screen_inches is None:
            screen_inches = parse_screen_size_inches(full_text)

        colour = data.get("colour") or parsed["specs"].get("selected_color") or parsed["specs"].get("Colour") or parsed["specs"].get("Color")
        _, col_family = normalize_colour(data.get("colour_family") or colour)

        return CanonicalProduct(
            asin=asin,
            source_url=url,
            title=parsed["title"],
            category=category,
            brand=str(data.get("brand") or parsed["brand"] or "Unknown").strip(),
            brand_aliases=[str(a) for a in (data.get("brand_aliases") or []) if a],
            model_name=str(data.get("model_name") or parsed["title"]).strip(),
            model_code=data.get("model_code") or parsed["specs"].get("Item model number") or parsed["specs"].get("Model Number"),
            ram_gb=int(ram_gb) if ram_gb is not None else None,
            storage_gb=int(storage_gb) if storage_gb is not None else None,
            screen_size_inches=float(screen_inches) if screen_inches is not None else None,
            colour=colour,
            colour_family=col_family or None,
            price=parsed["price"] or None,
            image_url=parsed["image_url"] or None,
            raw_specs=parsed["specs"],
            fetch_provider=provider,
        )

    def _normalize_heuristic(
        self,
        parsed: dict[str, Any],
        url: str,
        asin: str,
        provider: str,
    ) -> CanonicalProduct:
        specs = parsed["specs"]
        title = parsed["title"]
        full_text = f"{title} {' '.join(f'{k} {v}' for k, v in specs.items())} {' '.join(parsed['bullets'])}"
        category = _guess_category_heuristic(full_text)

        brand = parsed["brand"] or specs.get("Brand") or specs.get("Manufacturer") or title.split()[0]
        brand = normalize_brand(brand).title() if brand else "Unknown"

        ram_gb, storage_gb = parse_ram_storage(full_text) if category == Category.SMARTPHONES else (None, None)
        screen_size = parse_screen_size_inches(full_text) if category == Category.TELEVISIONS else None
        colour = specs.get("selected_color") or specs.get("Colour") or specs.get("Color")
        _, colour_family = normalize_colour(colour)
        model_code = specs.get("Item model number") or specs.get("Model Number") or specs.get("Part Number")

        # Strip common noise from title for fallback model_name
        clean_model = re.sub(r"\([^)]*\)", " ", title)
        clean_model = re.sub(r"\|.*$", "", clean_model)
        clean_model = re.sub(rf"^{re.escape(brand)}\s+", "", clean_model, flags=re.IGNORECASE).strip()
        clean_model = " ".join(clean_model.split()[:8])

        return CanonicalProduct(
            asin=asin,
            source_url=url,
            title=title,
            category=category,
            brand=brand,
            model_name=clean_model or title,
            model_code=model_code,
            ram_gb=ram_gb,
            storage_gb=storage_gb,
            screen_size_inches=screen_size,
            colour=colour,
            colour_family=colour_family or None,
            price=parsed["price"] or None,
            image_url=parsed["image_url"] or None,
            raw_specs=specs,
            fetch_provider=provider,
        )
