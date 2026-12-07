import json
import re
from typing import Any, Optional
from bs4 import BeautifulSoup

from app.models.schemas import StockStatus


BRAND_ALIASES: dict[str, str] = {
    "u.s. polo assn.": "us polo assn",
    "u.s. polo assn": "us polo assn",
    "us polo association": "us polo assn",
    "uspa": "us polo assn",
    "u s polo assn": "us polo assn",
    "xiaomi": "xiaomi",
    "redmi": "redmi",
    "mi": "xiaomi",
    "lg electronics": "lg",
    "samsung electronics": "samsung",
    "sony india": "sony",
    "oneplus": "oneplus",
    "one plus": "oneplus",
    "adidas originals": "adidas",
    "adidas sportswear": "adidas",
    "nike": "nike",
    "puma": "puma",
    "new balance": "new balance",
    "skechers": "skechers",
    "asics": "asics",
    "converse": "converse",
    "reebok": "reebok",
    "allen solly": "allen solly",
    "peter england": "peter england",
    "van heusen": "van heusen",
    "louis philippe": "louis philippe",
    "jack & jones": "jack and jones",
    "jack and jones": "jack and jones",
    "h&m": "hm",
    "levis": "levis",
    "levi's": "levis",
    "tommy hilfiger": "tommy hilfiger",
    "calvin klein": "calvin klein",
    "realme": "realme",
    "iqoo": "iqoo",
    "vivo": "vivo",
    "oppo": "oppo",
    "motorola": "motorola",
    "moto": "motorola",
    "google": "google",
    "apple": "apple",
    "nothing": "nothing",
    "cmf by nothing": "cmf by nothing",
    "tcl": "tcl",
    "hisense": "hisense",
    "vu": "vu",
    "toshiba": "toshiba",
    "haier": "haier",
    "panasonic": "panasonic",
    "visio world": "vw",
    "vw": "vw",
    "blaupunkt": "blaupunkt",
    "thomson": "thomson",
    "kodak": "kodak",
    "acer": "acer",
    "bpl": "bpl",
    "sansui": "sansui",
}

COLOUR_FAMILIES: dict[str, str] = {
    # Brand colour codes used in Amazon titles (adidas FTWWHT/CBLACK..., Nike LT/SMK...)
    "ftwwht": "white",
    "greone": "grey",
    "gretwo": "grey",
    "grethr": "grey",
    "grefou": "grey",
    "grefiv": "grey",
    "gresix": "grey",
    "ftwr white": "white",
    "cloud white": "white",
    "cblack": "black",
    "iceblu": "blue",
    "tenabl": "blue",
    "conavy": "blue",
    "legink": "blue",
    "aurink": "blue",
    "aurora ink": "blue",
    "collegiate navy": "blue",
    "scarle": "red",
    "seblbu": "blue",
    "dkblue": "blue",
    "cognac": "brown",
    "smk gry": "grey",
    "smokey": "grey",
    "smoke": "grey",
    "platinum": "grey",
    "black": "black",
    "core black": "black",
    "jet black": "black",
    "obsidian": "black",
    "onyx": "black",
    "charcoal": "grey",
    "graphite": "grey",
    "slate": "grey",
    "grey": "grey",
    "gray": "grey",
    "silver": "grey",
    "white": "white",
    "chalk": "white",
    "ivory": "white",
    "cream": "white",
    "off white": "white",
    "off-white": "white",
    "sail": "white",
    "beige": "beige",
    "sand": "beige",
    "khaki": "beige",
    "tan": "brown",
    "brown": "brown",
    "coffee": "brown",
    "navy": "blue",
    "navy blue": "blue",
    "midnight navy": "blue",
    "midnight blue": "blue",
    "royal blue": "blue",
    "sky blue": "blue",
    "cobalt": "blue",
    "blue": "blue",
    "teal": "blue",
    "red": "red",
    "crimson": "red",
    "maroon": "red",
    "burgundy": "red",
    "wine": "red",
    "scarlet": "red",
    "green": "green",
    "olive": "green",
    "olive green": "green",
    "forest green": "green",
    "mint": "green",
    "sage": "green",
    "yellow": "yellow",
    "mustard": "yellow",
    "gold": "yellow",
    "orange": "orange",
    "coral": "orange",
    "peach": "orange",
    "pink": "pink",
    "rose": "pink",
    "magenta": "pink",
    "purple": "purple",
    "violet": "purple",
    "lavender": "purple",
    "multicolor": "multicolour",
    "multicolour": "multicolour",
    "multi": "multicolour",
}

STANDARD_TV_INCHES = (24, 32, 40, 42, 43, 48, 50, 55, 65, 75, 77, 83, 85, 98, 100)


def normalize_brand(raw: str) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"^(visit the|brand:\s*|by\s+)", "", raw.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+store$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^\w\s&.+']", " ", cleaned).strip().lower()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return BRAND_ALIASES.get(cleaned, cleaned)


def brands_match(b1: str, b2: str, aliases1: Optional[list[str]] = None) -> bool:
    n1 = normalize_brand(b1)
    n2 = normalize_brand(b2)
    if not n1 or not n2:
        return False
    if n1 == n2 or n1 in n2 or n2 in n1:
        return True
    if aliases1:
        norm_aliases = {normalize_brand(a) for a in aliases1 if a}
        if n2 in norm_aliases or any(n2 in a or a in n2 for a in norm_aliases if len(a) >= 2):
            return True
    # Acronym check (e.g., "visio world" <-> "vw")
    initials1 = "".join(w[0] for w in n1.split() if w)
    initials2 = "".join(w[0] for w in n2.split() if w)
    if (len(initials1) >= 2 and initials1 == n2) or (len(initials2) >= 2 and initials2 == n1):
        return True
    # Redmi <-> Xiaomi are frequently listed interchangeably on Indian marketplaces
    if {n1, n2} <= {"xiaomi", "redmi"}:
        return True
    return False


def parse_ram_storage(text: str) -> tuple[Optional[int], Optional[int]]:
    """Extract (ram_gb, storage_gb) from product titles/specs."""
    if not text:
        return None, None
    normalized = text.replace("\xa0", " ")

    # Pattern 1: "8GB RAM, 128GB Storage" or "8 GB RAM | 128 GB ROM"
    ram_match = re.search(r"(\d{1,2})\s*GB\s*(?:RAM|LPDDR\w*)", normalized, re.IGNORECASE)
    storage_match = re.search(
        r"(\d{2,4}\s*GB|\d\s*TB)\s*(?:ROM|Storage|Internal\s*Storage|Memory|SSD)?",
        normalized,
        re.IGNORECASE,
    )

    ram_gb = int(ram_match.group(1)) if ram_match else None
    storage_gb: Optional[int] = None

    # Pattern 2: Compact forms like "8/128GB", "8+128GB", "12GB+256GB", "(8GB, 128GB)"
    pair_match = re.search(
        r"(\d{1,2})\s*(?:GB)?\s*[/+,|]\s*(\d{2,4})\s*(GB|TB)",
        normalized,
        re.IGNORECASE,
    )
    if pair_match:
        r_val = int(pair_match.group(1))
        s_val = int(pair_match.group(2))
        unit = pair_match.group(3).upper()
        if unit == "TB":
            s_val *= 1024
        if r_val in (2, 3, 4, 6, 8, 12, 16, 24) and s_val >= 32:
            ram_gb = ram_gb or r_val
            storage_gb = s_val

    if storage_gb is None and storage_match:
        # Avoid mistaking RAM match for storage match
        for m in re.finditer(r"(\d{1,4})\s*(GB|TB)", normalized, re.IGNORECASE):
            val = int(m.group(1))
            unit = m.group(2).upper()
            if unit == "TB":
                val *= 1024
            # Check context around match isn't explicitly RAM
            after = normalized[m.end() : m.end() + 12].lower()
            if "ram" in after:
                continue
            if val >= 32:
                storage_gb = val
                break

    return ram_gb, normalize_storage_gb(storage_gb)


def normalize_storage_gb(gb: Optional[int]) -> Optional[int]:
    """Put storage on one scale: Amazon often writes 1 TB as "1000 GB", stores as 1 TB (1024 GB)."""
    if gb is None:
        return None
    gb = int(gb)
    if gb >= 900:
        tb = max(round(gb / 1024), round(gb / 1000))
        if abs(gb - tb * 1024) <= 50 or abs(gb - tb * 1000) <= 50:
            return tb * 1024
    return gb


def parse_screen_size_inches(text: str) -> Optional[float]:
    """Extract TV screen size in inches, converting cm -> inches when needed."""
    if not text:
        return None
    normalized = text.replace("\xa0", " ")

    # Prefer explicit inch measurement: "55 inch", "55-inch", '55"', "55 inches"
    inch_match = re.search(
        r'\b(\d{2,3}(?:\.\d)?)\s*(?:-\s*)?(?:inches\b|inch\b|")',
        normalized,
        re.IGNORECASE,
    )
    if inch_match:
        val = float(inch_match.group(1))
        if 19 <= val <= 120:
            return round(val, 1)

    # Convert cm: e.g., "139 cm" -> ~54.7 -> snaps to 55 if within 0.8"
    cm_match = re.search(r"\b(\d{2,3}(?:\.\d)?)\s*cm\b", normalized, re.IGNORECASE)
    if cm_match:
        cm_val = float(cm_match.group(1))
        inches_raw = cm_val / 2.54
        if 19 <= inches_raw <= 120:
            nearest_std = min(STANDARD_TV_INCHES, key=lambda s: abs(s - inches_raw))
            if abs(nearest_std - inches_raw) <= 0.9:
                return float(nearest_std)
            return round(inches_raw, 1)

    return None


def screen_sizes_match(s1: Optional[float], s2: Optional[float], tolerance: float = 1.2) -> bool:
    if s1 is None or s2 is None:
        return False
    return abs(s1 - s2) <= tolerance


def normalize_colour(raw: Optional[str]) -> tuple[str, str]:
    """Return (cleaned_colour, colour_family)."""
    if not raw:
        return "", ""
    cleaned = re.sub(r"[^\w\s/-]", " ", raw.lower()).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if cleaned in COLOUR_FAMILIES:
        return cleaned, COLOUR_FAMILIES[cleaned]
    for token, family in sorted(COLOUR_FAMILIES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(token)}\b", cleaned):
            return cleaned, family
    return cleaned, cleaned


def colour_families(text: Optional[str]) -> set[str]:
    """All base colour families named in a string, e.g. "Team Navy Blue 2/White" -> {"blue", "white"}."""
    if not text:
        return set()
    lower = re.sub(r"[^\w\s/&-]", " ", text.lower())
    found: set[str] = set()
    # Longest names first, blanking each hit so "navy blue" is not also counted as "blue" text elsewhere
    for token in sorted(COLOUR_FAMILIES.keys(), key=len, reverse=True):
        pattern = rf"\b{re.escape(token)}\b"
        if re.search(pattern, lower):
            found.add(COLOUR_FAMILIES[token])
            lower = re.sub(pattern, " ", lower)
    found.discard("multicolour")
    return found


def colours_compatible(c1: Optional[str], c2: Optional[str], *, main_colour: bool = False) -> Optional[bool]:
    """
    Returns True if the colours align, False if they clearly conflict,
    or None if one side is a marketing name with no known colour word (let vision/LLM decide).

    Multi-colour names are compared as sets of colour families: they are compatible only when
    one set contains the other ("Grey Mist/Racer Blue" vs "Grey" is fine, "Navy/White" vs
    "Black/White" is not). Plain substring overlap is NOT enough: "White" is inside
    "Team Navy Blue and White" but a white jersey is not the navy one.
    """
    n1, _ = normalize_colour(c1)
    n2, _ = normalize_colour(c2)
    if not n1 or not n2:
        return None
    if n1 == n2:
        return True
    f1 = colour_families(c1)
    f2 = colour_families(c2)
    if f1 and f2:
        if f1 == f2:
            return True
        if main_colour and (f1 < f2 or f2 < f1):
            # (Shoes) One name lists fewer colours. The main (first-named) colour must still agree: a plain "Grey"
            # listing is not the "Aurora Ink/Grey/White" shoe, whose upper is navy.
            p1, p2 = _primary_family(c1), _primary_family(c2)
            if p1 and p2 and p1 != p2:
                return False
        if f1 < f2:
            return _unnamed_parts_found(c1, c2)
        if f2 < f1:
            return _unnamed_parts_found(c2, c1)
        return False
    return None


def _colour_parts(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s*[/,&|]\s*|\s+-\s+|-|\band\b", text.lower()) if p.strip()]


def _primary_family(text: str) -> Optional[str]:
    """Colour family of the first-named colour ("Aurora Ink/Grey/White" -> blue), None if unknown."""
    for part in _colour_parts(text):
        fams = colour_families(part)
        if fams:
            return sorted(fams)[0] if len(fams) == 1 else None
        if re.sub(r"[^a-z]", "", part) in ("puma", "nike", "adidas", "core", "matte", "team"):
            continue
        return None  # first colour is a name we do not know
    return None


def _subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def _unnamed_parts_found(smaller: str, other: str) -> bool:
    """
    The colourway with fewer colours is only the same shoe if its other parts are also in the bigger one.
    "Desert Dust-Black-Gum" is not "Black-Matte Silver" just because both contain black, while
    "AURINK/GRESIX/FTWWHT" is "Aurora Ink/Grey/White" (brand codes are abbreviations of the names).
    """
    if re.search(r"\b(t-?shirts?|shirt|tee|polo|jersey|shoes?|sneakers?|men|women|neck|sleeve)\b", smaller.lower()):
        return True  # a listing title, not a colourway: its other words are not colours
    other_l = re.sub(r"[^a-z]", "", other.lower())
    for part in re.split(r"\s*[/,&|]\s*|\s+-\s+|-|\band\b", smaller.lower()):
        part = part.strip()
        if not part or colour_families(part):
            continue
        letters = re.sub(r"[^a-z]", "", part)
        if len(letters) < 3 or letters in ("puma", "nike", "adidas", "core", "matte", "colour", "color"):
            continue
        if letters not in other_l and not _subsequence(letters, other_l):
            return False
    return True


def extract_json_ld_products(html: str) -> list[dict[str, Any]]:
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    products: list[dict[str, Any]] = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            if "@graph" in item and isinstance(item["@graph"], list):
                items.extend([g for g in item["@graph"] if isinstance(g, dict)])
                continue
            t = str(item.get("@type", "")).lower()
            if "product" in t:
                products.append(item)
    return products


def detect_stock_from_page(
    html: str,
    markdown: str = "",
    json_ld_items: Optional[list[dict[str, Any]]] = None,
) -> tuple[Optional[StockStatus], list[str]]:
    """Combine JSON-LD offer availability and visible page signals."""
    signals: list[str] = []
    items = json_ld_items if json_ld_items is not None else extract_json_ld_products(html)

    for item in items:
        offers = item.get("offers")
        offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
        for offer in offer_list:
            if not isinstance(offer, dict):
                continue
            avail = str(offer.get("availability", "")).lower()
            if "outofstock" in avail or "soldout" in avail or "discontinued" in avail:
                signals.append(f"jsonld:{avail}")
                return StockStatus.OUT_OF_STOCK, signals
            if "instock" in avail or "preorder" in avail:
                signals.append(f"jsonld:{avail}")
                return StockStatus.IN_STOCK, signals

    soup = BeautifulSoup(html, "lxml") if html else None
    text_source = ""
    if soup:
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text_source = soup.get_text(" ", strip=True)
    text_combined = f"{text_source}\n{markdown}".lower()

    # A discontinued listing still shows its (greyed-out) Buy Now / Add to Cart buttons on Croma:
    # it can't be bought, so it is out of stock.
    if "this item has been discontinued" in text_combined or re.search(
        r'"approvalstatus"\s*:\s*"discontinued"', (html or "").lower()
    ):
        signals.append("discontinued")
        return StockStatus.OUT_OF_STOCK, signals

    oos_phrases = (
        "currently unavailable",
        "out of stock",
        "sold out",
        "notify me",
        "currently out of stock",
        "not available for purchase",
        "this item is currently out of stock",
        "coming soon",
    )
    in_stock_phrases = (
        "add to cart",
        "add to bag",
        "buy now",
        "buy with emi",
        "go to cart",
        "add to basket",
    )

    # Check CTA buttons / prominent availability banners first when HTML is present.
    # Important: check buyable CTAs ("Buy now", "Add to cart") BEFORE "out of stock",
    # because variant selector tiles (e.g. a sibling "1 TB Out of stock" tile on Flipkart)
    # sit inside <a>/<button> tags on the same page as an active "Buy now" button!
    disabled_texts: list[str] = []
    if soup:
        non_variant_buttons: list[str] = []
        for b in soup.find_all(["button", "a", "input"]):
            txt = b.get_text(" ", strip=True).lower()
            if not txt:
                continue
            # A disabled button ("disableBuyNow", disabled="") can't be used to buy anything
            classes = " ".join(b.get("class") or []).lower()
            if b.has_attr("disabled") or b.get("aria-disabled") == "true" or "disable" in classes:
                disabled_texts.append(txt)
                continue
            # Skip sibling variant selector pills like "1 TB Out of stock" or "Red Out of stock"
            if "out of stock" in txt and re.search(r"\b(\d+\s*(?:gb|tb)|uk\s*\d+)\b", txt):
                continue
            non_variant_buttons.append(txt)

        button_texts = " | ".join(non_variant_buttons)
        for phrase in in_stock_phrases:
            if phrase in button_texts:
                signals.append(f"cta:{phrase}")
                return StockStatus.IN_STOCK, signals
        for phrase in ("notify me", "sold out", "currently unavailable", "out of stock"):
            if phrase in button_texts:
                signals.append(f"cta:{phrase}")
                return StockStatus.OUT_OF_STOCK, signals

    disabled_joined = " | ".join(disabled_texts)
    for phrase in in_stock_phrases:
        if phrase in disabled_joined:
            continue  # that text is only on a greyed-out button
        if phrase in text_combined[:12000]:
            signals.append(f"text:{phrase}")
            return StockStatus.IN_STOCK, signals

    for phrase in oos_phrases:
        if phrase in text_combined[:12000]:
            signals.append(f"text:{phrase}")
            return StockStatus.OUT_OF_STOCK, signals

    return None, signals


ACCESSORY_KEYWORDS = (
    "back cover",
    "phone cover",
    "phone case",
    "mobile cover",
    "mobile case",
    "flip cover",
    "bumper case",
    "silicone case",
    "tempered glass",
    "screen guard",
    "screen protector",
    "camera lens protector",
    "wall mount",
    "tv mount",
    "tv stand",
    "remote control",
    "replacement remote",
    "charging cable",
    "data cable",
    "adapter",
    "compatible with",
    "cover for ",
    "case for ",
    "pouch for ",
)


def is_accessory_listing(title: str, url: str = "") -> bool:
    """Detect phone/TV accessories (cases, tempered glass, remotes, mounts) that hijack model-code searches."""
    haystack = f"{title} {url.replace('-', ' ').replace('/', ' ')}".lower()
    return any(kw in haystack for kw in ACCESSORY_KEYWORDS)


def extract_inr_price(html: str, markdown: str = "") -> Optional[str]:
    """Best-effort INR price extraction when CSS selectors fail or change."""
    if markdown:
        m = re.search(r"₹\s?([\d,]{3,9}(?:\.\d{1,2})?)", markdown[:3000])
        if m:
            return f"₹{m.group(1)}"
    if html:
        # Look for JSON price fields or meta tags first
        for pat in (
            r'"finalPrice"\s*:\s*\{"value"\s*:\s*(\d+(?:\.\d+)?)',
            r'"sellingPrice"\s*:\s*(\d+(?:\.\d+)?)',
            r'"price"\s*:\s*"?(\d{3,7}(?:\.\d+)?)"?',
        ):
            m = re.search(pat, html)
            if m:
                val = int(float(m.group(1)))
                if 99 <= val <= 999999:
                    return f"₹{val:,}"
        soup = BeautifulSoup(html, "lxml")
        text = soup.get_text(" ", strip=True)[:5000]
        m = re.search(r"₹\s?([\d,]{3,9})", text)
        if m:
            return f"₹{m.group(1)}"
    return None


def extract_colour_from_text(text: str) -> Optional[str]:
    """Scan title/text for known colour names (longest match first)."""
    if not text:
        return None
    lower = text.lower()
    for token in sorted(COLOUR_FAMILIES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(token)}\b", lower):
            return token.title()
    return None

