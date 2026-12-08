import asyncio
import hashlib
from pathlib import Path
import json
import logging
import random
import re
from urllib.parse import urljoin
from typing import Any, Optional
from bs4 import BeautifulSoup

from app.models.schemas import (
    CandidateLog,
    CandidatePage,
    CanonicalProduct,
    Category,
    MatchVerdict,
    Platform,
    PlatformResult,
    StockStatus,
)
from app.services.fetcher import FetchResult, HybridFetcher
from app.services.llm import LLMClient
from app.services.normalizer import (
    brands_match,
    colour_families,
    colours_compatible,
    detect_stock_from_page,
    extract_colour_from_text,
    extract_inr_price,
    extract_json_ld_products,
    is_accessory_listing,
    normalize_brand,
    normalize_storage_gb,
    parse_ram_storage,
    parse_screen_size_inches,
    screen_sizes_match,
)
from app.services.search import (
    SearchHit,
    SerperSearchClient,
    build_store_search_url,
    extract_product_links_from_search_html,
)


logger = logging.getLogger("matcher")
_CODE_HASH = hashlib.sha1(
    Path(__file__).read_bytes() + (Path(__file__).parent / "normalizer.py").read_bytes()
).hexdigest()[:10]
RETRY_DELAY_SECONDS = 1.5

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


def _format_inr(val: Any) -> Optional[str]:
    if val is None or val == "":
        return None
    s = str(val).strip()
    if s.startswith("₹"):
        return s
    try:
        num = int(float(s.replace(",", "")))
        return f"₹{num:,}"
    except Exception:
        return f"₹{s}"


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
    collection_name: Optional[str] = None
    colour_variants: list[dict[str, str]] = []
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
            if isinstance(offer, dict):
                raw_p = offer.get("price") or offer.get("lowPrice")
                if not raw_p and isinstance(offer.get("priceSpecification"), dict):
                    raw_p = offer["priceSpecification"].get("price")
                price = _format_inr(raw_p)

    # 2. Platform-specific structured extraction
    if platform == Platform.MYNTRA:
        pdp = _extract_myntra_pdp_json(html)
        if pdp:
            pdp_brand = (pdp.get("brand") or {}).get("name") if isinstance(pdp.get("brand"), dict) else None
            brand = pdp_brand or brand
            analytics_title = (pdp.get("analytics") or {}).get("title") if isinstance(pdp.get("analytics"), dict) else None
            pdp_name = pdp.get("name") or ""
            # Myntra sometimes sets pdp.name to only brand or short label; prefer full name
            best_myntra_title = analytics_title or pdp_name
            if best_myntra_title and brand and best_myntra_title.strip().lower() == brand.strip().lower():
                best_myntra_title = ""
            if best_myntra_title:
                title = best_myntra_title
            colour = pdp.get("baseColour") or colour
            attrs = pdp.get("articleAttributes") if isinstance(pdp.get("articleAttributes"), dict) else {}
            collection_name = attrs.get("Collection Name") or attrs.get("Model Name") or None
            if collection_name:
                collection_name = re.sub(r"<[^>]+>", " ", str(collection_name)).strip() or None
            if collection_name in ("NA", "", None):
                collection_name = None
            for v in pdp.get("colours") or []:
                if isinstance(v, dict) and v.get("url"):
                    colour_variants.append(
                        {"label": str(v.get("label") or ""), "url": urljoin("https://www.myntra.com/", str(v["url"]))}
                    )
            p_price = (pdp.get("price") or {}).get("discounted") or (pdp.get("price") or {}).get("mrp")
            if p_price:
                price = _format_inr(p_price)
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
        if platform == Platform.MYNTRA and (not title or (brand and title.strip().lower() == brand.strip().lower())):
            pdp_t = soup.select_one("h1.pdp-title")
            pdp_n = soup.select_one("h1.pdp-name")
            combined_myntra = " ".join(
                el.get_text(" ", strip=True) for el in (pdp_t, pdp_n) if el and el.get_text(strip=True)
            ).strip()
            if combined_myntra:
                title = combined_myntra

        h1 = soup.find("h1")
        if h1 and not title:
            title = h1.get_text(" ", strip=True)
        if not title and soup.title:
            title = soup.title.get_text(" ", strip=True)

        # Capture spec tables / highlights on Flipkart & Croma (both table and div-based layouts)
        for row in soup.select("table tr, li._7eSDEz, li.J\\+igdf, .cp-specification li, .pdp-product-description-content li"):
            txt = row.get_text(" ", strip=True)
            if txt and len(txt) < 240:
                specs_text_parts.append(txt)

        # Capture Flipkart's modern div-based Specifications section / Model Name & Model ID lines
        full_page_text = soup.get_text("\n", strip=True)
        for line in full_page_text.splitlines():
            clean_ln = line.strip()
            if not clean_ln or len(clean_ln) > 200:
                continue
            if re.search(
                r"\b(Model Name|Model ID|Model Number|Display Size|Display Technology|Resolution|Operating System|RAM|Internal Storage|Color|Colour)\b",
                clean_ln,
                re.I,
            ):
                specs_text_parts.append(clean_ln)

        # Also extract relevant spec lines anywhere in markdown (Specs are often >2000 chars deep!)
        if markdown:
            for mline in markdown.splitlines():
                clean_ml = mline.strip()
                if 3 < len(clean_ml) < 220 and re.search(
                    r"(Model Name|Model ID|Model Number|Display Size|Screen Size|RAM|Internal Storage|Colour|Color|VW\d|QLED|Android)",
                    clean_ml,
                    re.I,
                ):
                    specs_text_parts.append(clean_ml)

        if not image_url:
            og_img = soup.find("meta", property="og:image")
            if og_img and og_img.get("content"):
                image_url = og_img["content"]

        if not price:
            for sel in (
                "div.Nx9bqj.CxhGGd",
                "div.hZ3P6w.bnq822",
                "span.amount",
                "#pdp-product-price",
                ".pdp-price strong",
                "[data-testid='price']",
            ):
                el = soup.select_one(sel)
                if el and "₹" in el.get_text():
                    price = el.get_text(" ", strip=True)
                    break

    if not price:
        price = extract_inr_price(html, markdown)

    title = (title or hit.title).strip()
    if brand and title.lower() == brand.lower() and hit.title and len(hit.title) > len(title):
        title = hit.title.strip()

    # Deduplicate spec parts preserving order so important specs sit near the top of raw_text
    dedup_specs = list(dict.fromkeys(specs_text_parts))
    combined_text = "\n".join(
        [title, hit.snippet, " | ".join(dedup_specs[:50]), markdown[:2000] if markdown else ""]
    )
    full_search_text = f"{combined_text}\n{markdown or ''}"

    ram_gb, storage_gb = parse_ram_storage(combined_text)
    screen_size = parse_screen_size_inches(combined_text)

    if not brand and title:
        brand = title.split()[0]

    # Look for colour in spec lines, then title
    if not colour:
        col_m = re.search(r"(?:Color|Colour)\s*[:|\-]\s*([A-Za-z][A-Za-z\s/&'-]{1,35})", combined_text, re.I)
        if col_m:
            colour = col_m.group(1).strip()
    if not colour:
        colour = extract_colour_from_text(title)

    if not model_code:
        mc_m = re.search(
            r"(?:Model Number|Model Name|Model ID|Style Code)[\s:|*\-]+((?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{3,24})\b",
            full_search_text,
            re.I,
        )
        if mc_m:
            model_code = mc_m.group(1).strip()
    if not model_code and html:
        # Flipkart's page data puts the value before its label:
        # "label_1":{"value":{"text":["USTSH1185"]}},"label_0":{"value":{"text":"Style Code"}}
        mc_m = re.search(
            r'"text":\["((?=[A-Za-z0-9\-/]*\d)[A-Za-z0-9][A-Za-z0-9\-/]{3,24})"\]\}\},"label_0":\{"value":\{"text":"'
            r'(?:Style Code|Model Number|Model Name|Model ID)"',
            html,
        )
        if mc_m:
            model_code = mc_m.group(1).strip()
    if not model_code and soup is not None:
        # Flipkart's spec table: <div>Model Name</div><div>K-55S25M2</div>
        page_text = soup.get_text(" ", strip=True)
        mc_m = re.search(
            r"Model (?:Number|Name)\s+((?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{3,24})\b", page_text
        )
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
        image_url=_usable_image_url(image_url),
        availability=availability,
        availability_signals=signals,
        raw_text=combined_text[:3500],
        page_code_tokens=_page_code_tokens(f"{html or ''} {markdown or ''}"),
        collection_name=collection_name,
        colour_variants=colour_variants,
        fetch_provider=provider,
        fetch_error=error,
    )


def _page_code_tokens(text: str) -> list[str]:
    """Every model-code-like token on the page (letters and digits, 5-20 chars, normalised), for TV code checks."""
    toks = set()
    # "/" splits tokens: in ".../television/2/6/2/k-55s25m2-sony-original-imah..." the code starts after it
    for raw in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{3,60}", text or ""):
        # "k-55s25m2-sony-original-imah..." (an image name) holds the code as its first parts
        parts = raw.split("-")
        for i in range(1, min(len(parts), 4) + 1):
            t = _norm_code("-".join(parts[:i]))
            if 5 <= len(t) <= 20 and re.search(r"\d", t) and re.search(r"[a-z]", t):
                toks.add(t)
    return sorted(toks)


GENERIC_MODEL_WORDS = {
    "men", "mens", "women", "womens", "unisex", "boys", "girls", "kids", "adult",
    "shoe", "shoes", "sneaker", "sneakers", "running", "walking", "casual", "sports", "sport", "trainers",
    "jersey", "shirt", "tshirt", "tee", "polo", "cotton", "regular", "fit", "slim", "solid", "round",
    "neck", "crew", "football", "printed", "half", "sleeve", "sleeves", "low", "top", "high",
    "smart", "led", "tv", "television", "series", "ultra", "hd", "4k", "uhd", "android", "google",
    "phone", "mobile", "smartphone", "5g", "4g", "the", "and", "with", "for", "new", "edition", "inch", "inches",
}
SNEAKER_SUBMODEL_WORDS = {
    "lift", "move", "platform", "malden", "street", "tonal", "easyon", "flyease", "mid", "high", "hi",
    "nature", "leather", "suede", "slip", "kids", "easy",
}
MATERIALS = ("leather", "canvas", "suede", "mesh", "knit", "denim", "nubuck", "corduroy")


def _norm_code(code: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]", "", (code or "").lower())


def _network_generation(text: str) -> Optional[str]:
    lower = text.lower()
    has5 = bool(re.search(r"\b5g\b", lower))
    has4 = bool(re.search(r"\b4g\b", lower))
    if has5 and not has4:
        return "5g"
    if has4 and not has5:
        return "4g"
    return None


def _materials(text: str) -> set[str]:
    lower = text.lower()
    return {m for m in MATERIALS if re.search(rf"\b{m}\b", lower)}


def _distinctive_model_tokens(model_name: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", model_name.lower())
    return [t for t in tokens if t not in GENERIC_MODEL_WORDS and len(t) >= 2 and re.search(r"[a-z]", t)]


TITLE_FILLER_WORDS = {"self", "design", "pack", "lounge", "casuals", "relaxed", "graphic", "print", "plain",
                      "pure", "soft", "collar", "full", "short", "basic", "style"}


QUERY_WORD_FIXES = {"jsy": "jersey", "tee": "t-shirt", "m": "", "w": ""}
GARMENT_WORDS = ("jersey", "polo", "t-shirt", "tshirt", "shirt", "sneakers", "shoes")


def _simple_queries(source: CanonicalProduct) -> list[str]:
    """Plain store-style queries, most specific first:
    "Nike Revolution 8 men grey blue", then "Nike Revolution 8 men" (TVs/phones: with size/storage)."""
    filler = {"4k", "ultra", "hd", "uhd", "smart", "led", "tv", "google", "android", "regular", "fit"}
    words = [
        QUERY_WORD_FIXES.get(w.lower(), w)
        for w in re.findall(r"[A-Za-z0-9.]+", source.model_name)
        if w.lower() not in filler
    ][:5]
    model = " ".join(w for w in words if w)
    brand = source.brand or ""
    if source.category == Category.TELEVISIONS:
        size = f"{int(source.screen_size_inches)} inch" if source.screen_size_inches else ""
        return [f"{brand} {model} {size}".strip(), f"{brand} {model}".strip()]
    if source.category == Category.SMARTPHONES:
        st = normalize_storage_gb(source.storage_gb) if source.storage_gb else None
        storage = ("1 TB" if st >= 1000 else f"{st} GB") if st else ""
        return [f"{brand} {model} {storage}".strip(), f"{brand} {model}".strip()]
    title_l = source.title.lower()
    garment = next((g for g in GARMENT_WORDS if re.search(rf"\b{g}\b", title_l) and g not in model.lower()), "")
    gender = _gender(source.title) or ""
    gender = "" if gender == "unisex" else gender
    colours = " ".join(sorted(colour_families(source.colour)))
    base = " ".join(p for p in (brand, model, garment, gender) if p)
    return [f"{base} {colours}".strip(), base] if colours else [base]


def _gender(text: str) -> Optional[str]:
    lower = text.lower()
    if re.search(r"\bunisex\b", lower):
        return "unisex"
    women = bool(re.search(r"\b(women|womens|women's|ladies|girls)\b", lower))
    men = bool(re.search(r"\b(men|mens|men's|boys)\b", lower))
    if women and not men:
        return "women"
    if men and not women:
        return "men"
    return None


def _phone_colour_names_match(src: str, cand: str) -> bool:
    """Phone colours are marketing names: all words of one name must appear in the other
    ("Black" ~ "Stealth Black" ok; "Blush Red" vs "Rose Red" not ok)."""
    a = set(re.findall(r"[a-z]+", src.lower()))
    b = set(re.findall(r"[a-z]+", cand.lower()))
    return bool(a and b) and (a <= b or b <= a)


def _is_generic_title(source: CanonicalProduct, cand: CandidatePage) -> bool:
    """Clothing listings on Flipkart are titled "LEVI'S Solid Men Round Neck Black T-Shirt": no model name at all.
    The model-name rule can't judge those, so they go to the AI/colour checks instead of being rejected."""
    if source.category not in (Category.SNEAKERS, Category.APPAREL):
        return False
    brand_tokens = set(re.findall(r"[a-z0-9]+", (source.brand or "").lower())) | set(
        re.findall(r"[a-z0-9]+", (cand.brand or "").lower())
    )
    for tok in re.findall(r"[a-z]+", cand.title.lower()):
        if len(tok) < 3 or tok in GENERIC_MODEL_WORDS or tok in TITLE_FILLER_WORDS or tok in brand_tokens:
            continue
        if colour_families(tok):
            continue
        return False
    return True


def _conflicting_model_codes(source: CanonicalProduct, cand: CandidatePage) -> Optional[str]:
    """Return the candidate's model code when it is a *different* code from the same family (K-55S25M2 vs K-55S25BM2)."""
    src_code = _norm_code(source.model_code)
    if len(src_code) < 5:
        return None
    codes = []
    if cand.model_code:
        codes.append(cand.model_code)
    # Also read the page text: store titles often omit the code (Flipkart "SONY BRAVIA 2M2 139 cm ...")
    codes += re.findall(
        r"\b[A-Za-z0-9][A-Za-z0-9\-/]{4,}[A-Za-z0-9]\b", f"{cand.title} {cand.url} {(cand.raw_text or '')[:60000]}"
    )
    family = []
    for raw in codes:
        c = _norm_code(raw)
        # Same family = same first 4 characters, contains letters and digits
        if len(c) >= 5 and c[:4] == src_code[:4] and re.search(r"\d", c) and re.search(r"[a-z]", c):
            family.append((raw, c))
    if not family:
        return None
    if any(c in src_code or src_code in c for _, c in family):
        return None
    return family[0][0]


def apply_hard_guardrails(source: CanonicalProduct, cand: CandidatePage) -> Optional[MatchVerdict]:
    """
    Returns a rejecting MatchVerdict immediately when a mandatory deterministic rule
    is clearly violated; returns None if candidate passes to semantic/AI verification.
    """
    cand_text = f"{cand.title} {cand.url.replace('-', ' ')}"

    # Model name: the distinctive words of the model (TIRO, Revolution, Chuck Taylor, A7...) must appear.
    # Stops "Fortore 23" being accepted for "TIRO 23" because both say "23 Jersey".
    distinct = _distinctive_model_tokens(source.model_name)
    # The exact model code on the listing beats any naming difference ("Smartchoice F Series" vs "Fire TV")
    src_code_n = _norm_code(source.model_code)
    code_confirmed = len(src_code_n) >= 5 and (
        _norm_code(cand.model_code) == src_code_n
        or src_code_n in _norm_code(f"{cand.title} {cand.url} {(cand.raw_text or '')[:60000]}")
    )
    # TVs with a known model code are judged by the code rules and the AI instead: store names differ
    # too much ("Xiaomi Smartchoice F Series" is "XIAOMI Fire Tv ... L32MB-FIN" on Flipkart).
    tv_with_code = source.category == Category.TELEVISIONS and len(src_code_n) >= 5
    if distinct and not code_confirmed and not tv_with_code and not _is_generic_title(source, cand):
        hay = " ".join(
            re.findall(r"[a-z0-9]+", f"{cand_text} {cand.model_code or ''} {cand.collection_name or ''}".lower())
        )
        # Prefix match: "NU87" is in "NU870B", "2M2" in "2M2 Series"
        # "NU87" may continue with digits ("NU870B"), but "Y31" must not match "Y31t" (a different phone)
        found = sum(
            1
            for t in distinct
            if re.search(rf"\b{re.escape(t)}\b", hay) or (t[-1].isdigit() and re.search(rf"\b{re.escape(t)}\d", hay))
        )
        if found * 2 < len(distinct):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.9,
                reason=f"Different model ({cand.title[:70]}).",
                brand_match=True,
            )

    # The listing's own spec table ("Model Name  K-55S25M2") is the truth; the rest of the page
    # also lists related models, so read this field first and compare strictly.
    if source.category == Category.TELEVISIONS and len(_norm_code(source.model_code)) >= 5:
        src_code = _norm_code(source.model_code)
        spec_raw = cand.model_code
        if not spec_raw:
            m_spec = re.search(r"Model (?:Name|Number)[\s:|*]*((?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{4,})", cand.raw_text or "")
            spec_raw = m_spec.group(1) if m_spec else None
        if spec_raw:
            spec_code = _norm_code(spec_raw)
            if spec_code[:4] == src_code[:4] and spec_code != src_code and not (
                src_code.startswith(spec_code) and len(spec_code) < len(src_code) - 1
            ):
                return MatchVerdict(
                    verdict="different_product",
                    confidence=0.95,
                    reason=f"Different model code on the listing ({spec_raw} vs {source.model_code}).",
                    brand_match=True,
                )
        elif cand.page_code_tokens and not any(src_code in t for t in cand.page_code_tokens):
            # The listing's own spec table didn't load (Flipkart via a scraper), but the page names
            # related models of the same family (K-55S25M2, K-55S25EM2) and never ours (K-55S25BM2):
            # the series name alone ("BRAVIA 2 II 55") can't tell them apart, so this isn't confirmed.
            family = [
                t for t in cand.page_code_tokens
                if t[:6] == src_code[:6] and t != src_code and not src_code.startswith(t)
            ]
            if family:
                return MatchVerdict(
                    verdict="different_product",
                    confidence=0.85,
                    reason=(
                        f"Model code {source.model_code} is nowhere on the listing; the page names related "
                        f"models instead ({', '.join(family[:3])})."
                    ),
                    brand_match=True,
                )

    # Clothing and shoes: the listing's own style-code field (Flipkart "Style Code USTSH1185") names the
    # exact design. A different code of the same family (USTSHS1533 vs USTSH1185) is a different product.
    if source.category in (Category.APPAREL, Category.SNEAKERS) and cand.model_code:
        src_code = _norm_code(source.model_code)
        own_code = _norm_code(cand.model_code)
        # Same family ("USTSHS1533" vs "USTSH1185") or same code format ("IU1397" vs "IT1973", adidas'
        # two letters + four digits): a different code is a different product.
        def _shape(c: str) -> str:
            return re.sub(r"\d", "9", re.sub(r"[a-z]", "a", c))
        # Only letter+digit codes compare by format: plain numbers of equal length (Puma "68709349" vs
        # Myntra's own listing number "30850261") say nothing about each other.
        same_shape = bool(re.search(r"[a-z]", src_code)) and _shape(src_code) == _shape(own_code)
        same_family = src_code[:3] == own_code[:3] or same_shape
        # The store's own listing number (Myntra ".../30850258/buy") is not a style code
        store_id = own_code in {_norm_code(k.split(":", 1)[-1]) for k in _listing_keys(cand.url)}
        if not store_id and len(src_code) >= 5 and len(own_code) >= 5 and same_family and src_code != own_code:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.95,
                reason=f"Different style code on the listing ({cand.model_code} vs {source.model_code}).",
                brand_match=True,
            )

    # Model code: a different code from the same family is a different product
    if source.category in (Category.SMARTPHONES, Category.TELEVISIONS):
        other_code = _conflicting_model_codes(source, cand)
        if other_code:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.95,
                reason=f"Different model code ({other_code} vs {source.model_code}).",
                brand_match=True,
            )

    if source.category in (Category.SMARTPHONES, Category.TELEVISIONS):
        if is_accessory_listing(cand.title, cand.url) and not is_accessory_listing(source.title, source.source_url):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.98,
                reason=f"Rejected accessory listing ({cand.title[:60]}).",
                brand_match=False,
            )

    if cand.brand and source.brand and not brands_match(source.brand, cand.brand, source.brand_aliases):
        norm_src = normalize_brand(source.brand)
        norm_cand = normalize_brand(cand.brand)
        # Also check if candidate brand appears in source title (e.g. "Visio World VW ...")
        cand_in_source_title = bool(norm_cand and re.search(rf"\b{re.escape(norm_cand)}\b", source.title.lower()))
        if not cand_in_source_title and not (norm_src and norm_src in cand.title.lower()):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.95,
                reason=f"Brand mismatch ({cand.brand} vs {source.brand}).",
                brand_match=False,
            )

    if source.category == Category.SMARTPHONES:
        # Model number must match exactly for phones (iPhone 17 Pro is not iPhone 18 Pro)
        src_nums = set(re.findall(r"\b\d+\b", source.model_name))
        cand_nums = set(re.findall(r"\b\d+\b", cand_text))
        if src_nums and not src_nums <= cand_nums:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.9,
                reason=f"Different model number ({cand.title[:70]}).",
                brand_match=True,
            )
        # 4G and 5G versions are different phones (REDMI A7 Pro 4G vs 5G)
        src_gen = _network_generation(f"{source.title} {source.model_name}")
        cand_gen = _network_generation(cand.title)
        if src_gen and cand_gen and src_gen != cand_gen:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.95,
                reason=f"Found the {cand_gen.upper()} model instead of the {src_gen.upper()} model.",
                brand_match=True,
            )
        # A 5G phone's listing says "5G"; "Redmi A7 Pro" with no 5G on Croma is the 4G model.
        if src_gen == "5g" and not re.search(r"\b5g\b", f"{cand.title} {cand.url.replace('-', ' ')}".lower()):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.85,
                reason=f"Listing is not the 5G model ({cand.title[:60]}).",
                brand_match=True,
            )
        # Model identifiers ("M17", "G96", "Y31", "A7") must appear as whole words: Galaxy A17 or F17
        # is not the M17, vivo Y31t is not the Y31.
        ident = [
            t for t in re.findall(r"[a-z0-9]+", source.model_name.lower())
            if re.search(r"[a-z]", t) and re.search(r"\d", t) and t not in ("5g", "4g", "3g")
            and not re.fullmatch(r"\d+(gb|tb)", t)
        ]
        cand_words = set(re.findall(r"[a-z0-9]+", f"{cand.title} {cand.url.replace('-', ' ')}".lower()))
        missing_ident = [t for t in ident if t not in cand_words]
        if missing_ident:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.9,
                reason=f"Different model (no {', '.join(missing_ident).upper()} in {cand.title[:60]}).",
                brand_match=True,
            )
        # Assignment: phones must match brand, model, RAM and storage. Colour may differ
        # (a same-colour listing is still preferred when ranking accepted listings).
        src_storage = normalize_storage_gb(source.storage_gb)
        cand_storage = normalize_storage_gb(cand.storage_gb)
        if source.ram_gb and cand.ram_gb and source.ram_gb != cand.ram_gb:
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.95,
                reason=f"Found {cand.ram_gb}GB RAM variant instead of {source.ram_gb}GB.",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )
        if src_storage and cand_storage and src_storage != cand_storage:
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.95,
                reason=f"Found {cand_storage}GB storage variant instead of {src_storage}GB.",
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
        # Check the page's colour field AND the colours named in the listing title:
        # Myntra's baseColour is often just one colour of a two-colour jersey.
        for cand_colour in (cand.colour, cand.title):
            compat = colours_compatible(
                source.colour, cand_colour, main_colour=source.category == Category.SNEAKERS
            )
            if compat is False:
                return MatchVerdict(
                    verdict="wrong_variant",
                    confidence=0.9,
                    reason=f"Colour mismatch ({cand_colour[:50]} vs {source.colour}).",
                    brand_match=True,
                    model_match=True,
                    attribute_match=False,
                )
        # Cut: a sleeveless/tank top or a long-sleeve top is a different garment from a regular tee
        if source.category == Category.APPAREL:
            def _cut(text: str) -> str:
                t = text.lower().replace("-", " ")
                if re.search(r"\b(sleeveless|tank|vest|singlet)\b", t):
                    return "sleeveless"
                if re.search(r"\b(long sleeves?|full sleeves?|long sleeved|full sleeved)\b", t):
                    return "long sleeve"
                return "regular"
            src_cut = _cut(f"{source.title} {source.model_name}")
            cand_cut = _cut(f"{cand.title} {cand.url.split('?')[0]}")
            if src_cut != cand_cut:
                return MatchVerdict(
                    verdict="different_product",
                    confidence=0.9,
                    reason=f"Listing is a {cand_cut} top, source is a {src_cut} one ({cand.title[:50]}).",
                    brand_match=True,
                )
        # Gender: a women's listing is not the men's product (and vice versa); unisex matches both
        # Amazon often states it only in the spec table ("Department: Men"), not the title
        dept = next((v for k, v in source.raw_specs.items() if k.strip().lower().startswith("department")), "")
        src_g = _gender(f"{source.title} {source.model_name}") or _gender(str(dept))
        cand_g = _gender(f"{cand.title} {cand.url.replace('-', ' ')}")
        if src_g and cand_g and src_g != cand_g and "unisex" not in (src_g, cand_g):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.85,
                reason=f"Listing is for {cand_g}, source is for {src_g} ({cand.title[:50]}).",
                brand_match=True,
            )
        # Model numbers ("24/25", "TIRO 23", "Revolution 8", "3.0") must match when the listing names a model.
        # The listing's own style code equal to ours (Flipkart "Style Code HR4608") already proves the product,
        # whatever its title says ("ADIDAS Striped Men Crew Neck Blue T-Shirt").
        same_style_code = len(_norm_code(source.model_code)) >= 5 and _norm_code(cand.model_code) == _norm_code(source.model_code)
        if not same_style_code and not _is_generic_title(source, cand):
            src_nums = set(re.findall(r"\d+(?:\.\d+)?", source.model_name))
            cand_nums = set(re.findall(r"\d+(?:\.\d+)?", f"{cand.title} {cand.url.replace('-', ' ')}"))
            if src_nums and not src_nums <= cand_nums:
                return MatchVerdict(
                    verdict="different_product",
                    confidence=0.85,
                    reason=f"Different model number ({cand.title[:60]}).",
                    brand_match=True,
                )
        # Sub-models: "Chuck Taylor All Star Lift / Malden Street / Move" are not the plain shoe.
        # Exception: the store confirms the exact model in its own data (Myntra "Collection Name") and its
        # title is a generic "Nike Women Leather Sneakers": there "leather" describes the model, not a sub-model.
        collection_confirms = bool(
            cand.collection_name
            and _norm_code(cand.collection_name) == _norm_code(source.model_name)
            and _norm_code(source.model_name) not in _norm_code(cand.title)
        )
        if source.category == Category.SNEAKERS and not collection_confirms:
            src_words = set(re.findall(r"[a-z]+", f"{source.title} {source.model_name}".lower()))
            cand_words = set(re.findall(r"[a-z]+", f"{cand.title} {cand.url.replace('-', ' ')}".lower()))
            extra = sorted((cand_words & SNEAKER_SUBMODEL_WORDS) - src_words)
            if extra:
                return MatchVerdict(
                    verdict="different_product",
                    confidence=0.85,
                    reason=f"Different sub-model ({', '.join(extra)}): {cand.title[:60]}.",
                    brand_match=True,
                )
        # Material is part of the product: a leather Chuck Taylor is not the canvas one
        src_mat = _materials(source.title)
        cand_mat = _materials(f"{cand.title} {cand.url.replace('-', ' ')}")
        if src_mat and cand_mat and not (src_mat & cand_mat):
            return MatchVerdict(
                verdict="different_product",
                confidence=0.9,
                reason=f"Different material ({', '.join(sorted(cand_mat))} vs {', '.join(sorted(src_mat))}).",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )

    return None


def _check_required_attributes(source: CanonicalProduct, cand: CandidatePage) -> bool:
    if source.category == Category.SMARTPHONES:
        return (source.ram_gb == cand.ram_gb or source.ram_gb is None) and (
            source.storage_gb is None or normalize_storage_gb(source.storage_gb) == normalize_storage_gb(cand.storage_gb)
        )
    if source.category == Category.TELEVISIONS:
        return screen_sizes_match(source.screen_size_inches, cand.screen_size_inches) if source.screen_size_inches else True
    if source.category in (Category.SNEAKERS, Category.APPAREL):
        if not source.colour:
            return True
        # The fallback must SEE the colour; "unknown colour" is not a match.
        results = [
            colours_compatible(source.colour, text)
            for text in (cand.colour, cand.title, cand.url.replace("-", " "))
            if text
        ]
        return True in results and False not in results
    return True


def _heuristic_verdict(source: CanonicalProduct, cand: CandidatePage) -> MatchVerdict:
    """Deterministic fallback when no LLM API key is configured."""
    brand_ok = brands_match(source.brand, cand.brand or "", source.brand_aliases) or (
        normalize_brand(source.brand) in cand.title.lower()
    )
    if not brand_ok:
        return MatchVerdict(verdict="different_product", confidence=0.8, reason="Brand does not match.")

    attr_ok = _check_required_attributes(source, cand)

    # Model code exact match is strong ONLY when brand & required category attributes also align
    if source.model_code and len(source.model_code) >= 5:
        # The code must be the listing's OWN (title, URL or spec field), not a "similar products" mention
        own_text = _norm_code(f"{cand.title} {cand.url} {cand.model_code or ''}")
        if _norm_code(source.model_code) in own_text:
            if attr_ok:
                return MatchVerdict(
                    verdict="exact_match",
                    confidence=0.9,
                    reason=f"Exact model code {source.model_code} and specs match.",
                    brand_match=True,
                    model_match=True,
                    attribute_match=True,
                )
            return MatchVerdict(
                verdict="wrong_variant",
                confidence=0.85,
                reason=f"Model code {source.model_code} matched, but variant attribute differs.",
                brand_match=True,
                model_match=True,
                attribute_match=False,
            )

    # A TV with a known model code is only confirmed by that code; similar names span model years.
    if source.category == Category.TELEVISIONS and source.model_code and len(_norm_code(source.model_code)) >= 5:
        return MatchVerdict(
            verdict="wrong_variant",
            confidence=0.6,
            reason=f"Could not confirm model code {source.model_code} on the listing.",
            brand_match=True,
        )

    stop = {"5g", "4g", "with", "for", "men", "women", "smart", "led", "tv", "the", "and"}
    model_tokens = [t for t in re.findall(r"[a-z0-9]+", source.model_name.lower()) if t not in stop and len(t) > 1]
    cand_lower = cand.raw_text.lower()
    if not model_tokens:
        return MatchVerdict(verdict="different_product", confidence=0.5, reason="Insufficient model tokens.")

    if source.category in (Category.SNEAKERS, Category.APPAREL):
        # Only the listing's own name counts here; page text also mentions other products
        cand_lower = f"{cand.title} {cand.url.replace('-', ' ')} {cand.collection_name or ''}".lower()
    if source.category == Category.SNEAKERS:
        # A sneaker's line name ("Smashic", "Grand Court") must be there in full: Puma Punch is not Puma Smashic
        brand_words = set(re.findall(r"[a-z0-9]+", source.brand.lower()))
        cand_words = set(re.findall(r"[a-z0-9]+", cand_lower))
        filler = {"comfort", "everyday", "lifestyle", "fashion", "training", "outdoor", "daily", "trendy", "stylish", "lace", "up"}
        missing = [
            t for t in _distinctive_model_tokens(source.model_name)
            if t not in brand_words and t not in cand_words and t not in filler
        ]
        if missing:
            return MatchVerdict(
                verdict="different_product",
                confidence=0.75,
                reason=f"Model name {', '.join(missing)} not on the listing.",
                brand_match=True,
            )
    hits = sum(1 for t in model_tokens if t in cand_lower)
    ratio = hits / len(model_tokens)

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


def _usable_image_url(url: Optional[str]) -> Optional[str]:
    """Myntra serves image URLs as templates ("h_($height),q_($qualityPercentage),w_($width)"): fill them in."""
    if not url:
        return url
    url = str(url)
    url = url.replace("($height)", "720").replace("($qualityPercentage)", "90").replace("($width)", "540")
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _listing_keys(url: str) -> set[str]:
    """Ids that identify one store listing whatever the URL around them: Flipkart pid / itm id, Croma and Myntra number."""
    keys = {f"pid:{m}" for m in re.findall(r"[?&]pid=([A-Z0-9]+)", url)}
    path = url.split("?")[0].rstrip("/")
    m = re.search(r"/p/(itm[a-z0-9]{6,})", path)
    if m:
        keys.add(f"itm:{m.group(1)}")
    m = re.search(r"/p/(\d+)$|/(\d+)/buy$", path)
    if m:
        keys.add(f"id:{m.group(1) or m.group(2)}")
    return keys or {path}


def _record(cand: CandidatePage, judged_by: str, verdict: MatchVerdict) -> None:
    cand.judged_by = judged_by
    cand.verdict = verdict.verdict
    cand.verdict_reason = verdict.reason


class ProductMatcherService:
    def __init__(
        self,
        fetcher: HybridFetcher,
        search: SerperSearchClient,
        llm: LLMClient,
        cache: Optional[Any] = None,
    ) -> None:
        self.fetcher = fetcher
        self.search = search
        self.llm = llm
        # Remembers each Gemini verdict (Amazon product x store listing) so re-runs give the same answer
        # and spend no quota; the key includes a hash of this file, so any rule/prompt change starts fresh.
        self.cache = cache

    def _verdict_key(self, source: CanonicalProduct, cand: CandidatePage) -> str:
        return f"verdict:{_CODE_HASH}:{source.asin or source.source_url}:{cand.url.split('&lid')[0]}"

    def _cached_verdict(self, source: CanonicalProduct, cand: CandidatePage) -> Optional[MatchVerdict]:
        if not self.cache:
            return None
        try:
            data = self.cache.get(self._verdict_key(source, cand))
            return MatchVerdict(**data) if data else None
        except Exception:
            return None

    def _store_verdict(self, source: CanonicalProduct, cand: CandidatePage, verdict: MatchVerdict) -> None:
        if self.cache:
            try:
                self.cache.set(self._verdict_key(source, cand), verdict.model_dump(), ttl_seconds=86400)
            except Exception:
                pass

    async def match_platform(self, source: CanonicalProduct, platform: Platform) -> PlatformResult:
        """Match one store, and attach how every candidate listing was judged (for debugging misses)."""
        log: list[CandidatePage] = []
        result = await self._match_platform(source, platform, log)
        result.checked = [
            CandidateLog(
                url=c.url,
                title=c.title[:160],
                judged_by=c.judged_by or "none",
                verdict=c.verdict or "none",
                reason=c.verdict_reason or "",
                fetch_provider=c.fetch_provider,
            )
            for c in log
        ]
        for entry in result.checked:
            logger.info("[%s] %s %s by %s: %s | %s", platform.value, source.asin, entry.verdict,
                        entry.judged_by, entry.reason[:150], entry.url)
        return result

    async def _match_platform(
        self, source: CanonicalProduct, platform: Platform, log: list[CandidatePage]
    ) -> PlatformResult:
        p_name = PLATFORM_DISPLAY_NAMES[platform]
        queries = source.search_queries.get(platform.value) or [
            f"site:{platform.value}.com {source.brand} {source.model_name}"
        ]

        # Short, deterministic queries as well: Amazon's long titles ("Xiaomi Smartchoice F Series ...",
        # "TIRO 23 JSY", colour "SHIMMER/LT COGNAC-SAIL") often miss listings a plain query finds.
        simple = [f"site:{platform.value}.com {q}" for q in _simple_queries(source)]
        queries = [queries[0], *[q for q in simple if q not in queries], *queries[1:]]
        max_queries = 4
        if source.category in (Category.APPAREL, Category.SNEAKERS) and len(_norm_code(source.model_code)) >= 5:
            # Stores print the style code on the listing ("Style Code HR4608") even when the title is plain
            # ("ADIDAS Striped Men Crew Neck Blue T-Shirt"); Google finds those listings by the code.
            code_q = f"site:{platform.value}.com {source.brand} {source.model_code}"
            queries = [queries[0], code_q, *[q for q in queries[1:] if q != code_q]]
            max_queries = 5

        exclude_acc = source.category in (Category.SMARTPHONES, Category.TELEVISIONS)
        hits = await self.search.search_platform(
            platform,
            queries,
            max_candidates=12,
            exclude_accessories=exclude_acc,
            max_queries=max_queries,
        )
        # Always also search the store itself and merge its top results with the web search results:
        # web search misses new listings, the store's own search finds them.
        store_hits, store_search_blocked = await self._direct_store_search(
            source, platform, exclude_urls={h.url for h in hits}, exclude_accessories=exclude_acc
        )
        hits = hits + store_hits

        if not hits:
            if store_search_blocked:
                return PlatformResult(
                    platform=platform,
                    platform_name=p_name,
                    status=StockStatus.UNKNOWN,
                    reason=f"Couldn't check {p_name}: Google found no listing and {p_name} blocked its own search page.",
                    confidence=0.0,
                    candidates_checked=0,
                    warning=f"{p_name} blocked the search. Try again later.",
                )
            warning = None
            if not self.search.is_configured:
                warning = "No search key (SERPER_API_KEY or FIRECRAWL_API_KEY) configured; fallback search returned 0 results."
            return PlatformResult(
                platform=platform,
                platform_name=p_name,
                status=StockStatus.NOT_LISTED,
                reason=f"No matching {source.brand} {source.model_name} listing found on {p_name}.",
                confidence=0.85,
                candidates_checked=0,
                warning=warning,
            )

        candidates, providers_used, exact_matches, rejected_notes, unverified = await self._evaluate_hits(
            source, platform, hits, log
        )

        # Right model, wrong colour: the store page links its other colours (Myntra "colours").
        # Open the siblings whose colour matches the source and judge those too.
        if not exact_matches and source.colour and source.category in (Category.SNEAKERS, Category.APPAREL):
            seen_urls = {c.url.split("?")[0] for c in candidates}
            sibling_hits: list[SearchHit] = []
            for cand in candidates:
                if cand.verdict != "wrong_variant":
                    continue
                for variant in cand.colour_variants:
                    url = variant.get("url", "")
                    if url and url.split("?")[0] not in seen_urls and colours_compatible(source.colour, variant.get("label")):
                        seen_urls.add(url.split("?")[0])
                        sibling_hits.append(SearchHit(url=url, title=f"{cand.title} ({variant.get('label')})", snippet="Colour variant"))
            if sibling_hits:
                c2, p2, m2, r2, u2 = await self._evaluate_hits(source, platform, sibling_hits[:4], log)
                candidates.extend(c2)
                providers_used = sorted(set(providers_used) | set(p2))
                exact_matches.extend(m2)
                rejected_notes.extend(r2)
                unverified.extend(u2)

        if not exact_matches and unverified:
            # Some listings that might be the product could not be opened, or could not be judged because
            # the AI was unavailable. Saying "Not listed" here would be a guess; say we could not check
            # instead (and do not cache it).
            ai_down = [c for c in unverified if c.judged_by == "heuristic"]
            if ai_down:
                ai_err = (self.llm.last_error or "no answer")[:160]
                return PlatformResult(
                    platform=platform,
                    platform_name=p_name,
                    status=StockStatus.UNKNOWN,
                    reason=(
                        f"Couldn't verify {p_name}: {len(ai_down)} possible listing(s) need the AI picture check, "
                        f"and the AI was unavailable. Try again in a few minutes."
                    ),
                    confidence=0.0,
                    closest_rejected_note=rejected_notes[0] if rejected_notes else None,
                    candidates_checked=len(candidates),
                    providers_used=providers_used,
                    warning=f"AI unavailable: {ai_err}",
                )
            return PlatformResult(
                platform=platform,
                platform_name=p_name,
                status=StockStatus.UNKNOWN,
                reason=(
                    f"Couldn't check {p_name}: it blocked {len(unverified)} of {len(candidates)} "
                    f"possible listings, so we can't say whether it is listed."
                ),
                confidence=0.0,
                closest_rejected_note=rejected_notes[0] if rejected_notes else None,
                candidates_checked=len(candidates),
                providers_used=providers_used,
                warning=f"{p_name} blocked {len(unverified)} listing(s): {(unverified[0].fetch_error or '')[:160]}",
            )

        if not exact_matches:
            warning = None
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

        src_words = set(re.findall(r"[a-z0-9]+", source.title.lower()))
        base_counts: dict[str, int] = {}
        for c, _ in exact_matches:
            base = c.url.split("?")[0]
            base_counts[base] = base_counts.get(base, 0) + 1

        def _rank(pair: tuple[CandidatePage, MatchVerdict]) -> tuple:
            cand, v = pair
            stock_score = 2 if cand.availability == StockStatus.IN_STOCK else (1 if cand.availability is None else 0)
            same_colour = 1 if colours_compatible(source.colour, cand.colour or cand.title) else 0
            # Closest title to Amazon's wins ("teamLIGA Men's Regular Fit Football Jersey" over a "Striped" one)
            cand_words = set(re.findall(r"[a-z0-9]+", f"{cand.title} {cand.url.split('?')[0].replace('-', ' ')}".lower()))
            similarity = round(len(src_words & cand_words) / max(1, len(src_words | cand_words)), 2)
            # A listing that shows up several times (several variants accepted) is the main listing
            seen = base_counts.get(cand.url.split("?")[0], 1)
            # The listing that carries the exact model/style code is the surest match of all
            src_code = _norm_code(source.model_code)
            code_hit = 1 if len(src_code) >= 5 and src_code in _norm_code(
                f"{cand.model_code or ''} {cand.title} {cand.url}"
            ) else 0
            return (code_hit, same_colour, similarity, seen, stock_score, v.confidence)

        best_cand, best_verdict = max(exact_matches, key=_rank)
        # Stores often list one product several times (Flipkart had 3 identical Converse listings):
        # show the others too, in rank order, so no valid listing is hidden.
        also_listed: list[str] = []
        shown_keys = _listing_keys(best_cand.url)
        for c, _ in sorted(exact_matches, key=_rank, reverse=True):
            keys = _listing_keys(c.url)
            if keys & shown_keys:
                continue  # same listing under another URL (other language, slug or query)
            shown_keys |= keys
            also_listed.append(c.url.split("&lid")[0])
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
            also_listed=also_listed[:3],
        )

    async def _direct_store_search(
        self,
        source: CanonicalProduct,
        platform: Platform,
        *,
        exclude_urls: Optional[set[str]] = None,
        exclude_accessories: bool = False,
    ) -> tuple[list[SearchHit], bool]:
        """Returns (hits, blocked). blocked=True means the store refused its search page."""
        # The store's own search, with short queries (top results of each, merged).
        query_strs = _simple_queries(source)
        if source.model_code and len(source.model_code) >= 5 and source.category == Category.TELEVISIONS:
            query_strs = [source.model_code, *query_strs]
        query_strs = query_strs[:2]

        seen = set(exclude_urls or ())
        hits: list[SearchHit] = []
        blocked_count = 0
        for query_str in query_strs:
            search_url = build_store_search_url(platform, query_str)
            res = await self._fetch_with_retry(search_url, prefer_js=(platform != Platform.FLIPKART))
            if not res.ok:
                blocked_count += 1
                continue
            new = extract_product_links_from_search_html(
                platform,
                res.html,
                exclude_urls=seen,
                exclude_accessories=exclude_accessories,
                limit=5,
            )
            seen.update(h.url for h in new)
            hits.extend(new)
        return hits, blocked_count == len(query_strs)

    async def _fetch_with_retry(self, url: str, *, prefer_js: bool) -> FetchResult:
        """Stores block bursts of requests; one paced retry recovers many of those blocks."""
        res = await self.fetcher.fetch(url, prefer_js=prefer_js)
        if not res.ok:
            await asyncio.sleep(RETRY_DELAY_SECONDS * (1 + random.random()))
            res = await self.fetcher.fetch(url, prefer_js=prefer_js)
        return res

    async def _evaluate_hits(
        self,
        source: CanonicalProduct,
        platform: Platform,
        hits: list[SearchHit],
        log: Optional[list[CandidatePage]] = None,
    ) -> tuple[
        list[CandidatePage], list[str], list[tuple[CandidatePage, MatchVerdict]], list[str], list[CandidatePage]
    ]:
        """Returns (candidates, providers, exact_matches, rejected_notes, unverified).

        unverified = listings we could not open that the title alone does not rule out.
        They are never accepted as matches (we can't see the product or its stock),
        and they stop us from claiming "Not listed".
        """
        sem = asyncio.Semaphore(3)
        prefer_js = platform == Platform.MYNTRA

        async def _load(hit: SearchHit) -> CandidatePage:
            async with sem:
                res = await self._fetch_with_retry(hit.url, prefer_js=prefer_js)
                cand = parse_candidate_page(
                    platform=platform,
                    hit=hit,
                    html=res.html,
                    markdown=res.markdown,
                    provider=res.provider,
                    error=res.error if not res.ok else None,
                )
                # Backstop: a store's generic landing page parsed as a "listing" is a block, not a product
                if not cand.fetch_error and re.match(r"\s*online shopping", cand.title, flags=re.I):
                    cand.fetch_error = f"Store served its landing page instead of the listing ({cand.title[:50]})"
                return cand

        candidates = list(await asyncio.gather(*[_load(h) for h in hits]))
        if log is not None:
            log.extend(candidates)
        providers_used = sorted({c.fetch_provider for c in candidates if c.fetch_provider != "none"})

        surviving: list[tuple[int, CandidatePage]] = []
        rejected_notes: list[str] = []
        unverified: list[CandidatePage] = []
        for idx, cand in enumerate(candidates):
            if cand.fetch_error:
                # Page not opened: what we "parsed" may be a block/landing page, so judge nothing
                cand.judged_by, cand.verdict = "blocked", "unverified"
                cand.verdict_reason = (cand.fetch_error or "")[:200]
                unverified.append(cand)
                continue
            hard_reject = apply_hard_guardrails(source, cand)
            if hard_reject is not None:
                _record(cand, "rule", hard_reject)
                if hard_reject.verdict == "wrong_variant" and hard_reject.reason:
                    rejected_notes.append(hard_reject.reason)
            else:
                surviving.append((idx, cand))

        verdicts: dict[int, MatchVerdict] = {}
        if surviving:
            verdicts = {}
            to_ask = []
            for idx, cand in surviving:
                cached = self._cached_verdict(source, cand)
                if cached is not None:
                    verdicts[idx] = cached
                else:
                    to_ask.append((idx, cand))
            if to_ask:
                fresh = await self._verify_batch_with_llm(source, to_ask)
                missing = [(i, c) for i, c in to_ask if i not in fresh]
                if missing and fresh and self.llm.is_configured:
                    # Gemini sometimes drops candidates from a big batch; ask again for just those.
                    fresh.update(await self._verify_batch_with_llm(source, missing))
                await self._check_designs(source, to_ask, fresh)
                for idx, cand in to_ask:
                    if idx in fresh:
                        self._store_verdict(source, cand, fresh[idx])
                verdicts.update(fresh)
            src_code = _norm_code(source.model_code)
            for idx, cand in surviving:
                if idx in verdicts:
                    _record(cand, "ai", verdicts[idx])
                    continue
                v = _heuristic_verdict(source, cand)
                code_hit = len(src_code) >= 5 and src_code in _norm_code(
                    f"{cand.model_code or ''} {cand.title} {cand.url}"
                )
                if (
                    self.llm.is_configured
                    and source.category in (Category.APPAREL, Category.SNEAKERS)
                    and not code_hit
                ):
                    # Clothing and shoes need the AI's picture check (design, tipping, stripes): word rules
                    # alone pick the wrong polo. With the AI unavailable, don't guess either way.
                    cand.judged_by, cand.verdict = "heuristic", "unverified"
                    cand.verdict_reason = f"AI check unavailable; word rules alone said: {v.verdict} ({v.reason[:120]})"
                    unverified.append(cand)
                    continue
                verdicts[idx] = v
                _record(cand, "heuristic", v)

        exact_matches: list[tuple[CandidatePage, MatchVerdict]] = []
        for idx, cand in surviving:
            v = verdicts.get(idx)
            if not v:
                continue
            if v.verdict == "exact_match":
                exact_matches.append((cand, v))
            elif v.verdict == "wrong_variant" and v.reason:
                rejected_notes.append(v.reason)

        return candidates, providers_used, exact_matches, rejected_notes, unverified

    async def _check_designs(
        self,
        source: CanonicalProduct,
        asked: list[tuple[int, CandidatePage]],
        verdicts: dict[int, MatchVerdict],
    ) -> None:
        """
        Clothing and shoes accepted by the batch check without the exact style code get a second, one-to-one
        look: source picture vs listing picture. A batch of nine images lets a navy polo with red tipping
        pass for one with yellow tipping; a side-by-side pair does not.
        """
        if source.category not in (Category.APPAREL, Category.SNEAKERS) or not source.image_url:
            return
        src_code = _norm_code(source.model_code)
        todo = []
        for idx, cand in asked:
            v = verdicts.get(idx)
            if not v or v.verdict != "exact_match" or not cand.image_url:
                continue
            if len(src_code) >= 5 and src_code in _norm_code(f"{cand.model_code or ''} {cand.title} {cand.url}"):
                continue  # the style code already proves it
            todo.append((idx, cand))
        if not todo:
            return

        async def one(idx: int, cand: CandidatePage) -> None:
            prompt = f"""Image #1 is the Amazon product: {source.brand} {source.model_name}, colour "{source.colour}".
Image #2 is a store listing: "{cand.title}", colour "{cand.colour}".
Is image #2 the same design in the same colourway as image #1? Compare the main colour AND every contrast detail:
collar/sleeve tipping colours, logo colour, stripes, print, sole and trim colours, sleeve length, neck type.
Ignore the model, pose, background, angle and photo lighting. Small shade differences from lighting are fine;
a different tipping, logo or stripe colour, or a different print, is NOT the same design.
Return JSON: {{"same_design": true/false, "reason": "one short sentence"}}"""
            resp = await self.llm.generate_json(
                prompt,
                system_instruction="You compare two product photos for an exact design match. Be strict.",
                image_urls=[source.image_url, cand.image_url],
            )
            if isinstance(resp, dict) and resp.get("same_design") is False:
                verdicts[idx] = MatchVerdict(
                    verdict="wrong_variant",
                    confidence=0.85,
                    reason=f"Different design in the photos: {str(resp.get('reason', ''))[:150]}",
                    brand_match=True,
                    model_match=False,
                    attribute_match=False,
                )

        await asyncio.gather(*(one(i, c) for i, c in todo[:6]))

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
            image_note = "none"
            if use_images and cand.image_url and len(image_urls) < 9:
                image_urls.append(cand.image_url)
                image_note = f"image #{len(image_urls)} (image #1 is the Amazon source)"
            cand_blocks.append(
                f"""Candidate #{idx}:
URL: {cand.url}
Title: {cand.title}
Detected Brand: {cand.brand}
Store's model/collection name: {cand.collection_name}
Image: {image_note}
Model Code: {cand.model_code}
RAM/Storage: {cand.ram_gb}GB / {cand.storage_gb}GB
Screen Size: {cand.screen_size_inches}"
Colour: {cand.colour}
Excerpt: {cand.raw_text[:1800]}"""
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
Be strict. The brand and model must match, plus ONLY these attributes for the category:
  Smartphones: RAM and storage. Colour may differ: the same phone in another colour IS "exact_match". A 5G phone's listing must say 5G.
  Televisions: screen size.  Sneakers: colour.  T-shirts, polos and jerseys: colour.
- Reject accessories (phone cases, covers, tempered glass, remotes, wall mounts) as "different_product".
- If the model matches but a required attribute above is different, mark "wrong_variant", NEVER "exact_match".
- Model codes must be identical apart from punctuation (K-55S25M2 is NOT K-55S25BM2).
- 4G and 5G versions of a phone are different products.
- Every colour of a multi-colour product must match (navy/white is NOT black/white).
- A different material (leather vs canvas) or a different named model (Fortore 23 vs TIRO 23) is "different_product".
- 1 TB = 1024 GB = 1000 GB; treat these as the same storage.
- Stores name generations differently: "BRAVIA 2 II" (2025 model) IS the BRAVIA 2M2; plain "BRAVIA 2" (2024 model) is a different product. When model codes are shown, judge by the code.
- A shortened code that is the start of the source code (page shows "K-55S25", source is K-55S25BM2) is NOT a conflict; judge by the name/year then. Only a different full code (K-55S25M2 vs K-55S25BM2) is a conflict.
- For sneakers and clothing, the colour must be confirmed by the listing (title, URL, colour field or page text). If the listing does not show the source colour, it is "wrong_variant", not "exact_match".
- Stores often give a simpler colour name. If the listing's colour is one of the source colours ("Grey" for "GREY MIST/RACER BLUE-BLACK"), and nothing on the listing contradicts the source colourway, treat the colour as confirmed.
- When images are given, compare each candidate's image with image #1 (the Amazon source): the colourway must look the same. A plain white shoe is NOT a cognac/brown-accented one even if both are "white" in text.
- "Store's model/collection name" is the store's own model field: if it equals the source model, the model is confirmed even when the title is generic.
- Store titles for clothing are often generic ("Solid Men Round Neck Black T-Shirt"). Judge those by brand, colour, fit and page details rather than rejecting them for lacking the model name.
- For clothing and sneakers, the design is part of the model: the contrast colours of tipping, stripes, logo and print must match the source image too. A navy polo with yellow collar tipping and a yellow logo is NOT a navy polo with red/white tipping and a red logo ("different_product"), even if both are "Navy". When the source shows a style code and the listing shows a different one, it is a different product."""

        resp = await self.llm.generate_json(
            prompt,
            system_instruction="You are a strict e-commerce product matching judge. Never accept accessories or wrong variants.",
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
        # Assignment: a phone in another colour is still a match. The guardrails already confirmed model,
        # RAM and storage on these listings, so when the AI only objected to the colour, accept it.
        if source.category == Category.SMARTPHONES:
            by_idx = dict(surviving)
            for idx, verdict in out.items():
                cand = by_idx.get(idx)
                if (
                    cand is not None
                    and verdict.verdict == "wrong_variant"
                    and re.search(r"colou?r", verdict.reason, re.I)
                    and source.ram_gb and cand.ram_gb == source.ram_gb
                    and normalize_storage_gb(source.storage_gb)
                    and normalize_storage_gb(cand.storage_gb) == normalize_storage_gb(source.storage_gb)
                ):
                    verdict.verdict = "exact_match"
                    verdict.attribute_match = True
                    verdict.reason = f"Same model, RAM and storage; colour differs ({cand.colour or 'other colour'}), which the rules allow."
        return out
