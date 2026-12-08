"""
Offline regression harness for the failures listed in the $cruge review.

Runs the real ProductMatcherService.match_platform pipeline, with search, page
fetches and the AI model stubbed, so every case is deterministic and needs no
API keys. The AI stub accepts every candidate it can actually read (an excerpt
of 200+ characters), which is what the live model did on the wrong matches in
the review. It refuses candidates it cannot read. So any wrong match that gets
through here is a gap in the deterministic guardrails.

Usage (from backend/):  .venv/Scripts/python.exe -m scripts.review_regression
"""

import asyncio
import json
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

from app.models.schemas import CanonicalProduct, Category, Platform
from app.services.fetcher import FetchResult
from app.services.matcher import ProductMatcherService
from app.services.search import SearchHit


def page(name: str, brand: str, *, colour: Optional[str] = None, mpn: Optional[str] = None,
         in_stock: bool = True, extra: str = "") -> str:
    ld = {
        "@type": "Product",
        "name": name,
        "brand": {"name": brand},
        "offers": {"price": "9999", "availability": "https://schema.org/" + ("InStock" if in_stock else "OutOfStock")},
    }
    if colour:
        ld["color"] = colour
    if mpn:
        ld["mpn"] = mpn
    filler = "Product details and specifications. " * 20
    return (
        f"<html><head><script type='application/ld+json'>{json.dumps(ld)}</script></head>"
        f"<body><h1>{name}</h1><p>{extra}</p><p>{filler}</p></body></html>"
    )


BLOCKED = None  # sentinel: the page fetch is blocked


@dataclass
class Case:
    label: str
    source: CanonicalProduct
    platform: Platform
    hits: list[SearchHit]
    pages: dict[str, Optional[str]]
    expected: str
    store_search_html: Optional[str] = BLOCKED  # direct store search page
    note: str = ""


class FakeSearch:
    is_configured = True

    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits

    async def search_platform(self, platform, queries, max_candidates=4, exclude_accessories=False, max_queries=4):
        return list(self.hits)

    async def search_raw(self, query, num=8):
        return []


class FakeFetcher:
    def __init__(self, pages: dict[str, Optional[str]], store_search_html: Optional[str]) -> None:
        self.pages = pages
        self.store_search_html = store_search_html
        self.calls: dict[str, int] = {}

    async def fetch(self, url: str, *, prefer_js: bool = False) -> FetchResult:
        self.calls[url] = self.calls.get(url, 0) + 1
        html = self.pages.get(url) if url in self.pages else self.store_search_html
        if html is BLOCKED:
            return FetchResult(url=url, final_url=url, status_code=403, provider="direct_curl_cffi",
                               blocked=True, error="Blocked by anti-bot check")
        title = re.search(r"<h1>(.*?)</h1>", html or "")
        markdown = f"# {title.group(1) if title else ''}\n" + "Product details and specifications.\n" * 10
        return FetchResult(url=url, final_url=url, status_code=200, html=html, markdown=markdown,
                           provider="direct_curl_cffi")


class PermissiveLLM:
    """Says exact_match for every candidate it can read, like the live model did on the review's wrong matches."""

    is_configured = True
    last_error = None

    async def generate_json(self, prompt, *, system_instruction="", image_urls=None):
        verdicts = {}
        blocks = re.split(r"\nCandidate #", prompt)
        for block in blocks[1:]:
            idx = block.split(":", 1)[0].strip()
            excerpt = block.split("Excerpt:", 1)[-1].split("\n\nReturn JSON", 1)[0]
            readable = len(excerpt.strip()) >= 200
            verdicts[idx] = {
                "verdict": "exact_match" if readable else "different_product",
                "confidence": 0.9 if readable else 0.4,
                "reason": "Looks like the same product." if readable else "Not enough page content to verify.",
                "brand_match": True, "model_match": readable, "attribute_match": readable,
            }
        return {"verdicts": verdicts}


def src(title, category, brand, model_name, **kw) -> CanonicalProduct:
    return CanonicalProduct(source_url="https://www.amazon.in/dp/TEST", title=title, category=category,
                            brand=brand, model_name=model_name, **kw)


FK = "https://www.flipkart.com/{}/p/itm{}"
CR = "https://www.croma.com/{}/p/{}"
MY = "https://www.myntra.com/{}/{}/buy"


def build_cases() -> list[Case]:
    cases: list[Case] = []

    # 1. iPhone 1 TB: Amazon "1000 GB" vs store "1 TB" (1024 GB)
    iphone = src("Apple iPhone 18 Pro (1 TB) - Black", Category.SMARTPHONES, "Apple", "iPhone 18 Pro",
                 storage_gb=1000, colour="Black")
    for plat, url in ((Platform.FLIPKART, FK.format("apple-iphone-18-pro-black-1-tb", "3e8f460d243aa")),
                      (Platform.CROMA, CR.format("apple-iphone-18-pro-1tb-black", "324754"))):
        cases.append(Case("iPhone 18 Pro 1TB", iphone, plat,
                          [SearchHit(url, "Apple iPhone 18 Pro (Black, 1 TB)")],
                          {url: page("Apple iPhone 18 Pro (Black, 1 TB)", "Apple", colour="Black")},
                          "in_stock", note="1 TB read as 1000 GB vs 1024 GB"))

    # 2. REDMI A7 Pro 5G: Croma 4G model, Flipkart orange colour
    redmi = src("REDMI A7 Pro 5G (Black, 4GB RAM, 64GB Storage)", Category.SMARTPHONES, "Redmi", "A7 Pro 5G",
                ram_gb=4, storage_gb=64, colour="Black")
    u = CR.format("redmi-a7-pro-4g-4gb-ram-64gb-black", "309999")
    cases.append(Case("REDMI A7 Pro 5G", redmi, Platform.CROMA,
                      [SearchHit(u, "REDMI A7 Pro 4G (4GB RAM, 64GB, Black)")],
                      {u: page("REDMI A7 Pro 4G (4GB RAM, 64GB, Black)", "Redmi", colour="Black")},
                      "not_listed", note="4G model accepted for 5G"))
    u = FK.format("redmi-a7-pro-5g-orange-64-gb", "88c66032a6b5f")
    cases.append(Case("REDMI A7 Pro 5G", redmi, Platform.FLIPKART,
                      [SearchHit(u, "REDMI A7 Pro 5G (Orange, 64 GB) (4 GB RAM)")],
                      {u: page("REDMI A7 Pro 5G (Orange, 64 GB) (4 GB RAM)", "Redmi", colour="Orange")},
                      "in_stock", note="other colour, same RAM/storage: a match per the assignment"))

    # 3. Sony K-55S25BM2 vs K-55S25M2
    sony = src("Sony BRAVIA 2M2 139 cm (55 inches) 4K Ultra HD Smart LED Google TV K-55S25BM2",
               Category.TELEVISIONS, "Sony", "BRAVIA 2M2", model_code="K-55S25BM2", screen_size_inches=55.0)
    u = FK.format("sony-bravia-2m2-139-cm-55-inch-k-55s25m2", "170167561d8ce")
    cases.append(Case("Sony BRAVIA 2M2 55", sony, Platform.FLIPKART,
                      [SearchHit(u, "Sony Bravia 2M2 139 cm (55 inch) Ultra HD (4K) LED Smart Google TV K-55S25M2")],
                      {u: page("Sony Bravia 2M2 139 cm (55 inch) Ultra HD (4K) LED Smart Google TV K-55S25M2",
                               "Sony", mpn="K-55S25M2")},
                      "not_listed", note="different model code accepted"))

    # 4. Converse canvas vs leather
    conv = src("Converse Unisex Chuck Taylor All Star Ox Canvas Low-Top Sneaker, Black (M9166)",
               Category.SNEAKERS, "Converse", "Chuck Taylor All Star Ox", model_code="M9166", colour="Black")
    u = FK.format("converse-chuck-taylor-all-star-leather-sneakers-men", "2c3c4b3deffdd")
    cases.append(Case("Converse Chuck Taylor", conv, Platform.FLIPKART,
                      [SearchHit(u, "Converse Chuck Taylor All Star Leather Sneakers For Men (Black)")],
                      {u: page("Converse Chuck Taylor All Star Leather Sneakers For Men (Black)", "Converse",
                               colour="Black")},
                      "not_listed", note="leather accepted for canvas"))

    # 5. adidas TIRO 23: Fortore 23 jersey, and black/white colourway
    tiro = src("adidas Men's TIRO 23 League Jersey, Team Navy Blue 2/White", Category.APPAREL, "adidas",
               "TIRO 23 League Jersey", colour="Team Navy Blue 2/White")
    u = MY.format("tshirts/adidas/adidas-men-fortore-23-football-jersey", "30850259")
    cases.append(Case("adidas TIRO 23", tiro, Platform.MYNTRA,
                      [SearchHit(u, "ADIDAS Men Fortore 23 Football Jersey")],
                      {u: page("ADIDAS Men Navy Blue Fortore 23 Football Jersey", "ADIDAS", colour="Navy Blue")},
                      "not_listed", note="different jersey (Fortore 23)"))
    u = MY.format("tshirts/adidas/adidas-men-tiro-23-league-jersey", "30850260")
    cases.append(Case("adidas TIRO 23", tiro, Platform.MYNTRA,
                      [SearchHit(u, "ADIDAS Men Black & White Tiro 23 League Jersey")],
                      {u: page("ADIDAS Men Black & White Tiro 23 League Jersey", "ADIDAS", colour="White")},
                      "not_listed", note="black/white accepted for navy/white"))

    # 6. Nike Revolution 8 on Myntra: candidate pages blocked -> was "Not listed"
    rev = src("Nike Men's Revolution 8 Running Shoes, Grey Mist/Racer Blue", Category.SNEAKERS, "Nike",
              "Revolution 8", colour="Grey Mist/Racer Blue")
    u1 = MY.format("sports-shoes/nike/nike-men-revolution-8-road-running-shoes", "46802735")
    cases.append(Case("Nike Revolution 8", rev, Platform.MYNTRA,
                      [SearchHit(u1, "Nike Men Revolution 8 Road Running Shoes")],
                      {u1: BLOCKED},
                      "unknown", note="every page blocked, said Not listed"))

    # 7. Puma teamLIGA on Flipkart: one wrong-colour page opened, the right one was blocked
    liga = src("Puma Men's teamLIGA Football Jersey, Puma Red", Category.APPAREL, "Puma", "teamLIGA Jersey",
               colour="Red")
    u1 = FK.format("puma-teamliga-jersey-men-black", "c1a604341ed7e")
    u2 = FK.format("puma-teamliga-jersey-men-red", "c1a604341ed7d")
    cases.append(Case("Puma teamLIGA", liga, Platform.FLIPKART,
                      [SearchHit(u1, "PUMA teamLIGA Solid Men Round Neck Black T-Shirt"),
                       SearchHit(u2, "PUMA teamLIGA Solid Men Round Neck Red T-Shirt")],
                      {u1: page("PUMA teamLIGA Solid Men Round Neck Black T-Shirt", "PUMA", colour="Black"),
                       u2: BLOCKED},
                      "unknown", note="right listing blocked, said Not listed with no warning"))

    # 8. Store search blocked and Google found nothing
    xi = src("Xiaomi 80 cm (32 inches) F Series HD Ready Smart LED Fire TV L32MA-FVIN", Category.TELEVISIONS,
             "Xiaomi", "F Series HD Ready Fire TV", model_code="L32MA-FVIN", screen_size_inches=32.0)
    cases.append(Case("Xiaomi 32 F Series", xi, Platform.FLIPKART, [], {}, "unknown",
                      note="store search blocked, said Not listed"))

    # Controls: true matches that must keep working
    m36 = src("Samsung Galaxy M36 5G (Velvet Black, 8GB RAM, 128GB Storage)", Category.SMARTPHONES, "Samsung",
              "Galaxy M36 5G", ram_gb=8, storage_gb=128, colour="Velvet Black")
    u = FK.format("samsung-galaxy-m36-5g-velvet-black-128-gb", "f77ec4e8758a8")
    cases.append(Case("Control: Galaxy M36", m36, Platform.FLIPKART,
                      [SearchHit(u, "Samsung Galaxy M36 5G (Velvet Black, 128 GB) (8 GB RAM)")],
                      {u: page("Samsung Galaxy M36 5G (Velvet Black, 128 GB) (8 GB RAM)", "Samsung",
                               colour="Velvet Black")},
                      "in_stock"))
    lg = src("LG 108 cm (43 inches) NU87 AI Series Nano 4K Smart TV 43NU870BPLA", Category.TELEVISIONS, "LG",
             "NU87 AI Series Nano 4K", model_code="43NU870BPLA", screen_size_inches=43.0)
    u = CR.format("lg-nu87-108-cm-43-inch-4k-nano-cell-tv-43nu870bpla", "316033")
    cases.append(Case("Control: LG 43NU870BPLA", lg, Platform.CROMA,
                      [SearchHit(u, "LG NU87 108 cm (43 inch) 4K Ultra HD Smart Nano TV (43NU870BPLA)")],
                      {u: page("LG NU87 108 cm (43 inch) 4K Ultra HD Smart Nano TV (43NU870BPLA)", "LG",
                               mpn="43NU870BPLA")},
                      "in_stock"))
    u = MY.format("sports-shoes/nike/nike-men-revolution-8-road-running-shoes", "46802736")
    cases.append(Case("Control: Revolution 8", rev, Platform.MYNTRA,
                      [SearchHit(u, "Nike Men Revolution 8 Road Running Shoes")],
                      {u: page("Nike Men Grey Revolution 8 Road Running Shoes", "Nike", colour="Grey")},
                      "in_stock"))
    mu = src("adidas Men's Manchester United 24/25 Home Jersey, Red", Category.APPAREL, "adidas",
             "Manchester United 24/25 Home Jersey", colour="Red")
    u = MY.format("jersey/adidas/adidas-manchester-united-24-25-home-jersey", "30777713")
    cases.append(Case("Control: Man Utd jersey", mu, Platform.MYNTRA,
                      [SearchHit(u, "ADIDAS Men Manchester United 24/25 Home Jersey")],
                      {u: page("ADIDAS Men Red Manchester United 24/25 Home Jersey", "ADIDAS", colour="Red")},
                      "in_stock"))
    return cases


async def run() -> int:
    rows = []
    for c in build_cases():
        svc = ProductMatcherService(fetcher=FakeFetcher(c.pages, c.store_search_html),
                                    search=FakeSearch(c.hits), llm=PermissiveLLM())
        res = await svc.match_platform(c.source, c.platform)
        got = res.status.value
        rows.append((c.label, c.platform.value, c.expected, got, got == c.expected, c.note, res.reason))

    w = max(len(r[0]) for r in rows)
    print(f"{'CASE':<{w}}  {'STORE':<8}  {'EXPECTED':<12}  {'GOT':<12}  OK   NOTE")
    for label, plat, exp, got, ok, note, reason in rows:
        print(f"{label:<{w}}  {plat:<8}  {exp:<12}  {got:<12}  {'yes' if ok else 'NO ':<3}  {note}")
        print(f"{'':<{w}}    reason: {reason[:130]}")
    passed = sum(r[4] for r in rows)
    print(f"\n{passed}/{len(rows)} store results correct")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    try:  # no real waiting between retries in the harness
        import app.services.matcher as _m
        _m.RETRY_DELAY_SECONDS = 0
    except Exception:
        pass
    sys.exit(asyncio.run(run()))
