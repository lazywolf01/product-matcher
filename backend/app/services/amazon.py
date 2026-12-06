import asyncio
import re
from typing import Any, Optional
from bs4 import BeautifulSoup

from app.models.schemas import CanonicalProduct, Category, CATEGORY_PLATFORMS
from app.services.fetcher import HybridFetcher
from app.services.llm import LLMClient
from app.services.normalizer import (
    extract_colour_from_text,
    extract_json_ld_products,
    normalize_brand,
    normalize_colour,
    normalize_storage_gb,
    parse_ram_storage,
    parse_screen_size_inches,
)
from app.services.search import SerperSearchClient


ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)
INVALID_AMAZON_TITLES = {
    "add to your order",
    "robot check",
    "amazon.in",
    "sign in",
    "sorry! something went wrong!",
}


def extract_asin(url: str) -> str:
    m = ASIN_RE.search(url)
    return m.group(1).upper() if m else ""


def is_amazon_url(url: str) -> bool:
    return bool(re.search(r"https?://(?:www\.|m\.)?(?:amazon\.[a-z.]+|amzn\.in|amzn\.to|a\.co)/", url, re.I))


def _clean_amazon_title(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw or "").strip()
    cleaned = re.sub(r"^Amazon\.in\s*:\s*Buy\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^Buy\s+", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*[:|\-]\s*Amazon\.in.*$", "", cleaned, flags=re.IGNORECASE).strip()
    if cleaned.lower() in INVALID_AMAZON_TITLES or len(cleaned) < 4:
        return ""
    return cleaned


def _guess_category_heuristic(text: str) -> Category:
    lower = text.lower()
    # Check TVs first so "5GHz Wi-Fi" in TV specs does not falsely match "5g" for smartphones
    if any(k in lower for k in ("smart tv", "led tv", "oled tv", "qled tv", "4k ultra hd", "television", "bravia", "webos", "tizen")):
        return Category.TELEVISIONS
    if re.search(r"\b(smartphone|mobile phone|iphone|galaxy s\d|oneplus \d|redmi note|gb ram|5g)\b", lower):
        return Category.SMARTPHONES
    if any(k in lower for k in ("sneaker", "running shoe", "walking shoe", "casual shoe", "basketball shoe", "trainer", "jordan", "air force", "dunk low", "court vision", "ultraboost", "footwear")):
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
        # Strict priority order! Never use comma-joined CSS selectors with generic "h1",
        # because Amazon drawers have <h1>Add to your order</h1> earlier in the DOM.
        for sel in ("#productTitle", "span#productTitle", "#titleSection h1", "h1#title span", "h1#title"):
            el = soup.select_one(sel)
            if el:
                cand_title = _clean_amazon_title(el.get_text(" ", strip=True))
                if cand_title:
                    title = cand_title
                    break

        if not title:
            for meta_sel in ("meta[name='title']", "meta[property='og:title']"):
                m_el = soup.select_one(meta_sel)
                if m_el and m_el.get("content"):
                    cand_title = _clean_amazon_title(m_el["content"])
                    if cand_title:
                        title = cand_title
                        break

        if not title and soup.title:
            title = _clean_amazon_title(soup.title.get_text(" ", strip=True))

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

        # Amazon Product Overview table (key specs right under price on modern pages)
        for row in soup.select("#productOverview_feature_div tr"):
            cells = row.find_all("td")
            if len(cells) >= 2:
                k = cells[0].get_text(" ", strip=True)
                v = cells[1].get_text(" ", strip=True).replace("\u200e", "").strip()
                if k and v:
                    specs[k] = v

        # Technical Details & Detail Bullets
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

        for li in soup.select("#detailBullets_feature_div li span.a-list-item"):
            parts = [p.strip() for p in li.get_text(" ", strip=True).replace("\u200e", "").split(":", 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                specs.setdefault(parts[0], parts[1])

        # Selected variation attributes (classic twister + modern inline-twister)
        for sel in soup.select("#twister [id^='variation_'] .selection, #twister-plus-inline-twister .selection"):
            parent = sel.find_parent(id=re.compile(r"^variation_"))
            key = parent.get("id", "variation").replace("variation_", "").replace("_name", "") if parent else "selected_variant"
            val = sel.get_text(" ", strip=True)
            if val:
                specs[f"selected_{key}"] = val

        for dim in ("color_name", "size_name", "style_name"):
            el = soup.select_one(f"#inline-twister-expanded-dimension-text-{dim}")
            if el:
                val = el.get_text(" ", strip=True)
                if val:
                    specs[f"selected_{dim.replace('_name', '')}"] = val

    # JSON-LD enrichment
    for item in json_ld:
        if not title:
            title = _clean_amazon_title(str(item.get("name") or ""))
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

    # Clothing/shoe pages with variations often leave the colour out of the visible title and specs, but
    # the page's <title> still names it: "Nike Mens Regular Dri-FIT Legend T-Shirt Black/Matte Silver : Amazon.in".
    if soup and title and not any(k in specs for k in ("selected_color", "Colour", "Color")):
        page_title = (soup.title.get_text(" ", strip=True) if soup.title else "").split(" : ")[0]
        title_words = set(re.findall(r"[a-z0-9]+", title.lower()))
        fit_words = {"regular", "slim", "relaxed", "oversized", "loose", "fit", "mens", "men's", "womens", "women's"}
        extra = [
            w for w in page_title.split()
            if w.lower() not in fit_words and not set(re.findall(r"[a-z0-9]+", w.lower())) <= title_words
        ]
        tail = " ".join(extra).strip(" ,-|")
        if tail and len(tail) <= 40 and extract_colour_from_text(tail):
            specs["page_title_colour"] = tail

    if not title and markdown:
        for ln in markdown.splitlines():
            cand_title = _clean_amazon_title(ln.strip("# ").strip())
            if cand_title and len(cand_title) > 10:
                title = cand_title[:220]
                break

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

        if product.category == Category.SMARTPHONES:
            # Handle storage-only phones (e.g. Apple iPhones don't publish RAM on Amazon)
            storage_str = f"{product.storage_gb}GB" if product.storage_gb else ""
            if product.ram_gb and product.storage_gb:
                attr = f"{product.ram_gb}GB {product.storage_gb}GB"
            elif product.storage_gb:
                attr = f"{product.storage_gb} GB"
            elif product.ram_gb:
                attr = f"{product.ram_gb}GB"
            else:
                attr = ""

            if attr and product.colour:
                q_list.append(f"site:{domain} {product.brand} {product.model_name} {attr} {product.colour}".strip())
            if attr:
                q_list.append(f"site:{domain} {product.brand} {product.model_name} {attr}".strip())
            if storage_str and attr != storage_str:
                q_list.append(f"site:{domain} {product.brand} {product.model_name} {storage_str}".strip())
            if product.model_code and len(product.model_code) >= 5:
                q_list.append(f'site:{domain} {product.brand} "{product.model_code}"')
        elif product.category == Category.TELEVISIONS:
            inch = f"{int(product.screen_size_inches)} inch" if product.screen_size_inches else ""
            if product.model_code and len(product.model_code) >= 5:
                # Query clean model code first (without noisy storefront brand names like "Visio World")
                q_list.append(f'site:{domain} "{product.model_code}"')
                q_list.append(f'site:{domain} {product.brand} "{product.model_code}" TV')
            q_list.append(f"site:{domain} {product.brand} {product.model_name} {inch} TV".strip())
        else:
            col = product.colour or product.colour_family or ""
            q_list.append(f"site:{domain} {product.brand} {product.model_name} {col}".strip())
            if product.model_code and len(product.model_code) >= 5:
                q_list.append(f'site:{domain} {product.brand} "{product.model_code}"')

        q_list.append(f"site:{domain} {product.brand} {product.model_name}".strip())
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
        for wait in (3.0, 8.0):
            if parsed["title"]:
                break
            # Amazon / the scraper sometimes refuses a burst; retry before giving up
            await asyncio.sleep(wait)
            fetch_res = await self.fetcher.fetch(resolved_url, prefer_js=True)
            parsed = _parse_amazon_html(fetch_res.html, fetch_res.markdown, fetch_res.final_url)
        provider = fetch_res.provider

        # Fallback to Serper snippet by ASIN if Amazon blocked or title wasn't found
        if not parsed["title"] and asin and self.search.is_configured:
            serp_hits = await self.search.search_raw(f'site:amazon.in "{asin}"', num=3)
            if serp_hits:
                parsed["title"] = _clean_amazon_title(serp_hits[0].title) or serp_hits[0].title
                parsed["markdown_excerpt"] = serp_hits[0].snippet
                provider = "serper_fallback"

        if not parsed["title"]:
            raise ValueError(
                "Could not read the Amazon product page (blocked or invalid link). "
                "Add a FIRECRAWL_API_KEY or SCRAPERAPI_KEY in .env to bypass Amazon anti-bot checks."
            )

        canonical = await self._normalize_with_llm(parsed, resolved_url, asin, provider)
        if canonical is None:
            canonical = self._normalize_heuristic(parsed, resolved_url, asin, provider)

        defaults = _build_default_queries(canonical)
        for p_key, q_list in defaults.items():
            existing = canonical.search_queries.get(p_key) or []
            merged = existing + [q for q in q_list if q not in existing]
            canonical.search_queries[p_key] = merged[:4]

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

        spec_lines = "\n".join(f"- {k}: {v}" for k, v in list(parsed["specs"].items())[:30])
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
- "brand": clean canonical brand name (e.g., "Apple", "Samsung", "Nike", "U.S. Polo Assn.", "VW")
- "brand_aliases": list of alternative names/abbreviations seen on the listing (e.g., ["USPA"] or ["Visio World", "VW"])
- "model_name": clean product/model name WITHOUT brand, RAM/storage, colour, or marketing filler
- "model_code": exact manufacturer model/part/style code if present (e.g., "SM-S921B", "55NU870BPLA", "CW2288-111"), else null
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

        colour = (
            data.get("colour")
            or parsed["specs"].get("selected_color")
            or parsed["specs"].get("Colour")
            or parsed["specs"].get("Color")
            or parsed["specs"].get("page_title_colour")
            or extract_colour_from_text(parsed["title"])
        )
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
            storage_gb=normalize_storage_gb(storage_gb),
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

        raw_brand = parsed["brand"] or specs.get("Brand") or specs.get("Manufacturer") or title.split()[0]
        brand = normalize_brand(raw_brand).title() if raw_brand else "Unknown"

        ram_gb, storage_gb = parse_ram_storage(full_text) if category == Category.SMARTPHONES else (None, None)
        screen_size = parse_screen_size_inches(full_text) if category == Category.TELEVISIONS else None
        colour = (
            specs.get("selected_color")
            or specs.get("Colour")
            or specs.get("Color")
            or specs.get("page_title_colour")
            or extract_colour_from_text(full_text)
        )
        _, colour_family = normalize_colour(colour)
        model_code = specs.get("Item model number") or specs.get("Model Number") or specs.get("Part Number")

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
