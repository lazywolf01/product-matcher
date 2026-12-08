import httpx
import pytest

from app.main import app
from app.models.schemas import CandidatePage, CanonicalProduct, Category, Platform, StockStatus
from app.services.fetcher import FetchResult
from app.services.matcher import apply_hard_guardrails, parse_candidate_page
from app.services.normalizer import (
    brands_match,
    colours_compatible,
    detect_stock_from_page,
    parse_ram_storage,
    parse_screen_size_inches,
    screen_sizes_match,
)
from app.services.search import SearchHit, canonicalize_platform_url, is_valid_product_url


def test_parse_ram_storage_variants():
    assert parse_ram_storage("OnePlus 12R (8GB RAM, 128GB Storage)") == (8, 128)
    assert parse_ram_storage("Redmi Note 13 Pro 12 GB RAM | 256 GB ROM") == (12, 256)
    assert parse_ram_storage("Samsung Galaxy S24 Ultra 12/512GB Titanium") == (12, 512)
    assert parse_ram_storage("Apple iPhone 15 Pro (1 TB) - Natural") == (None, 1024)


def test_parse_screen_size_cm_and_inches():
    assert parse_screen_size_inches("Sony BRAVIA 2 139 cm (55 inches) 4K Ultra HD") == 55.0
    assert parse_screen_size_inches("LG 108 cm 4K Smart LED TV") == 43.0
    assert parse_screen_size_inches('Samsung 65" QLED Smart TV') == 65.0
    assert screen_sizes_match(55.0, 54.7) is True
    assert screen_sizes_match(55.0, 43.0) is False


def test_brand_and_colour_matching():
    assert brands_match("U.S. Polo Assn.", "USPA") is True
    assert brands_match("Xiaomi", "Redmi") is True
    assert brands_match("Nike", "Adidas") is False
    assert colours_compatible("Midnight Navy", "Navy Blue") is True
    assert colours_compatible("Core Black", "Crimson Red") is False


def test_url_filtering_and_canonicalization():
    fk = "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm6ac6485515ae4?pid=MOBGTAGPTB3VS24W&srsltid=xyz123"
    assert is_valid_product_url(Platform.FLIPKART, fk) is True
    assert canonicalize_platform_url(Platform.FLIPKART, fk) == (
        "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm6ac6485515ae4?pid=MOBGTAGPTB3VS24W"
    )
    assert is_valid_product_url(Platform.FLIPKART, "https://www.flipkart.com/search?q=iphone") is False
    assert is_valid_product_url(Platform.CROMA, "https://www.croma.com/apple-iphone-15-128gb/p/300652") is True
    assert is_valid_product_url(Platform.MYNTRA, "https://www.myntra.com/tshirts/puma/puma-polo/12345678/buy") is True


def test_hard_guardrails_reject_wrong_variants():
    phone = CanonicalProduct(
        asin="B0CHX1W1XY",
        source_url="https://www.amazon.in/dp/B0CHX1W1XY",
        title="Apple iPhone 15 (128 GB) - Black",
        category=Category.SMARTPHONES,
        brand="Apple",
        model_name="iPhone 15",
        ram_gb=6,
        storage_gb=128,
    )
    wrong_storage = CandidatePage(
        platform=Platform.FLIPKART,
        url="https://www.flipkart.com/apple-iphone-15/p/itm1?pid=1",
        title="Apple iPhone 15 (Black, 256 GB)",
        brand="Apple",
        ram_gb=6,
        storage_gb=256,
    )
    verdict = apply_hard_guardrails(phone, wrong_storage)
    assert verdict is not None
    assert verdict.verdict == "wrong_variant"

    tv = CanonicalProduct(
        asin="B0TV",
        source_url="https://www.amazon.in/dp/B0TV",
        title="LG 55 inch 4K TV",
        category=Category.TELEVISIONS,
        brand="LG",
        model_name="UR7500",
        screen_size_inches=55.0,
    )
    wrong_tv = CandidatePage(
        platform=Platform.CROMA,
        url="https://www.croma.com/lg-43/p/1234",
        title="LG UR7500 43 inch 4K TV",
        brand="LG",
        screen_size_inches=43.0,
    )
    tv_verdict = apply_hard_guardrails(tv, wrong_tv)
    assert tv_verdict is not None
    assert tv_verdict.verdict == "wrong_variant"


def test_stock_detection_jsonld_and_myntra_myx():
    oos_html = """
    <html><head>
    <script type="application/ld+json">
    {"@type": "Product", "name": "Test TV", "offers": {"@type": "Offer", "availability": "https://schema.org/OutOfStock"}}
    </script>
    </head><body><button>Notify Me</button></body></html>
    """
    status, _ = detect_stock_from_page(oos_html)
    assert status == StockStatus.OUT_OF_STOCK

    myntra_html = """
    <html><body>
    <script>
    window.__myx = {"pdpData": {"id": 999111, "name": "Nike Air Force 1 '07", "brand": {"name": "Nike"}, "baseColour": "White", "price": {"discounted": 7495}, "sizes": [{"label": "UK 8", "available": true}]}}
    </script>
    </body></html>
    """
    cand = parse_candidate_page(
        Platform.MYNTRA,
        SearchHit(url="https://www.myntra.com/shoes/nike/af1/999111/buy", title="Nike AF1"),
        html=myntra_html,
        markdown="",
        provider="direct_httpx",
    )
    assert cand.brand == "Nike"
    assert cand.colour == "White"
    assert cand.price == "₹7,495"
    assert cand.availability == StockStatus.IN_STOCK


@pytest.mark.asyncio
async def test_api_health_status_and_invalid_url():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        h = await client.get("/api/health")
        assert h.status_code == 200
        assert h.json() == {"status": "ok"}

        status_resp = await client.get("/api/status")
        assert status_resp.status_code == 200
        data = status_resp.json()
        assert "firecrawl_configured" in data
        assert "scraperapi_configured" in data

        bad = await client.post("/api/match", json={"url": "https://www.flipkart.com/something"})
        assert bad.status_code == 400


@pytest.mark.asyncio
async def test_end_to_end_pipeline_mocked(monkeypatch):
    from app import main as main_mod

    amazon_html = """
    <html><body>
      <span id="productTitle">OnePlus 12R 5G (8GB RAM, 128GB Storage, Cool Blue)</span>
      <a id="bylineInfo">Visit the OnePlus Store</a>
      <div id="feature-bullets"><ul><li><span class="a-list-item">8GB RAM | 128GB Storage Smartphone</span></li></ul></div>
    </body></html>
    """
    flipkart_html = """
    <html><head>
      <script type="application/ld+json">
      {"@type": "Product", "name": "OnePlus 12R 5G (Cool Blue, 128 GB)", "brand": {"name": "OnePlus"},
       "offers": {"@type": "Offer", "price": "39999", "availability": "https://schema.org/InStock"}}
      </script>
    </head><body><h1>OnePlus 12R 5G (Cool Blue, 128 GB)</h1><table><tr><td>8 GB RAM | 128 GB ROM</td></tr></table><button>ADD TO CART</button></body></html>
    """
    croma_html = """
    <html><head>
      <script type="application/ld+json">
      {"@type": "Product", "name": "OnePlus 12R 5G (8GB RAM, 256GB, Iron Gray)", "brand": {"name": "OnePlus"},
       "offers": {"@type": "Offer", "price": "45999", "availability": "https://schema.org/InStock"}}
      </script>
    </head><body><h1>OnePlus 12R 5G (8GB RAM, 256GB, Iron Gray)</h1><button>Add to Cart</button></body></html>
    """

    async def fake_resolve(url: str) -> str:
        return url

    async def fake_fetch(url: str, *, prefer_js: bool = False) -> FetchResult:
        if "amazon.in" in url:
            return FetchResult(url=url, final_url=url, status_code=200, html=amazon_html, provider="mock")
        if "flipkart.com" in url:
            return FetchResult(url=url, final_url=url, status_code=200, html=flipkart_html, provider="mock")
        if "croma.com" in url:
            return FetchResult(url=url, final_url=url, status_code=200, html=croma_html, provider="mock")
        return FetchResult(url=url, final_url=url, status_code=404, blocked=True, provider="mock")

    async def fake_search_platform(
        platform: Platform,
        queries: list[str],
        max_candidates: int = 4,
        exclude_accessories: bool = False,
        max_queries: int = 4,
    ):
        if platform == Platform.FLIPKART:
            return [SearchHit(url="https://www.flipkart.com/oneplus-12r/p/itm1?pid=123", title="OnePlus 12R 128GB")]
        if platform == Platform.CROMA:
            return [SearchHit(url="https://www.croma.com/oneplus-12r-256gb/p/999", title="OnePlus 12R 256GB")]
        return []

    monkeypatch.setattr(main_mod.fetcher, "resolve_redirects", fake_resolve)
    monkeypatch.setattr(main_mod.fetcher, "fetch", fake_fetch)
    monkeypatch.setattr(main_mod.search_client, "search_platform", fake_search_platform)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/match",
            json={"url": "https://www.amazon.in/dp/B0MOCK1234", "bypass_cache": True},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["source"]["category"] == "smartphones"
        assert body["source"]["ram_gb"] == 8
        assert body["source"]["storage_gb"] == 128

        by_platform = {r["platform"]: r for r in body["results"]}
        assert by_platform["flipkart"]["status"] == "in_stock"
        assert by_platform["flipkart"]["product_url"].startswith("https://www.flipkart.com/")
        # Croma only had 256GB, so 128GB must be classified as NOT_LISTED!
        assert by_platform["croma"]["status"] == "not_listed"


def test_amazon_title_priority_tv_5ghz_and_accessory_rejection():
    from app.services.amazon import _guess_category_heuristic, _parse_amazon_html

    html_with_drawer = """
    <html><body>
      <h1>Add to your order</h1>
      <span id="productTitle">LG 139 cms (55 inches) 4K Ultra HD Smart webOS LED TV 55NU870BPLA</span>
      <div id="productOverview_feature_div">
        <table>
          <tr><td>Brand</td><td>LG</td></tr>
          <tr><td>Screen Size</td><td>55 Inches</td></tr>
        </table>
      </div>
    </body></html>
    """
    parsed = _parse_amazon_html(html_with_drawer, "", "https://www.amazon.in/dp/B0GTZ8WM5W")
    assert parsed["title"].startswith("LG 139 cms (55 inches)")
    assert "Add to your order" not in parsed["title"]

    assert _guess_category_heuristic("LG 55 inch 4K Smart webOS LED TV with 5GHz Wi-Fi") == Category.TELEVISIONS

    phone = CanonicalProduct(
        asin="B0CHX1W1XY",
        source_url="https://www.amazon.in/dp/B0CHX1W1XY",
        title="Apple iPhone 15 (128 GB) - Black",
        category=Category.SMARTPHONES,
        brand="Apple",
        model_name="iPhone 15",
        model_code="MTP03HN/A",
        storage_gb=128,
    )
    case_cand = CandidatePage(
        platform=Platform.FLIPKART,
        url="https://www.flipkart.com/orqenza-back-cover-apple-iphone-15-mtp03hn-a-hello-kitty/p/itm1",
        title="ORQENZA Back Cover for Apple iPhone 15, MTP03HN/A Hello Kitty",
        brand="ORQENZA",
    )
    verdict = apply_hard_guardrails(phone, case_cand)
    assert verdict is not None
    assert verdict.verdict == "different_product"


def test_flipkart_sibling_variant_oos_does_not_override_buy_now_and_iphone_queries():
    from app.services.amazon import _build_default_queries

    flipkart_html = """
    <html><body>
      <h1>Apple iPhone 17 Pro (Deep Blue, 512 GB)</h1>
      <a href="/apple-iphone-17-pro-1-tb/p/itm1">1 TB Out of stock</a>
      <button>Buy now at ₹1,48,900</button>
    </body></html>
    """
    status, _ = detect_stock_from_page(flipkart_html)
    assert status == StockStatus.IN_STOCK

    iphone = CanonicalProduct(
        asin="B0FQF5DG3P",
        source_url="https://www.amazon.in/dp/B0FQF5DG3P",
        title="Apple iPhone 17 Pro 512 GB Deep Blue",
        category=Category.SMARTPHONES,
        brand="Apple",
        model_name="iPhone 17 Pro",
        model_code="MG8N4HN/A",
        ram_gb=None,
        storage_gb=512,
        colour="Deep Blue",
    )
    queries = _build_default_queries(iphone)
    assert any("512" in q for q in queries["flipkart"])
    assert any("512" in q for q in queries["croma"])


def test_visio_world_vw_brand_alias_and_deep_flipkart_specs():
    assert brands_match("Visio World", "VW") is True

    vw_tv = CanonicalProduct(
        asin="B0GX52LD7V",
        source_url="https://www.amazon.in/dp/B0GX52LD7V",
        title="Visio World VW 109 cm (43 Inches) SmartChoice Spectra Series Full HD Smart QLED Android TV VW43AQ3",
        category=Category.TELEVISIONS,
        brand="Visio World",
        model_name="SmartChoice Spectra Series Full HD Smart QLED Android TV",
        model_code="VW43AQ3",
        screen_size_inches=43.0,
    )
    deep_markdown = ("Some long Flipkart promo text. " * 120) + "\nSpecifications\nModel Name: VW43AQ3\nDisplay Size: 109 cm (43 inch)\n"
    cand = parse_candidate_page(
        Platform.FLIPKART,
        SearchHit(url="https://www.flipkart.com/vw-109-cm-43-inch-qled/p/itmf523c32314fae?pid=TVS1", title="VW 109 cm (43 inch) QLED TV"),
        html="<html><body><h1>VW 109 cm (43 inch) QLED Full HD Smart Android TV 2026 Edition</h1><button>Buy now at ₹16,798</button></body></html>",
        markdown=deep_markdown,
        provider="firecrawl",
    )
    assert cand.model_code == "VW43AQ3"
    assert "VW43AQ3" in cand.raw_text
    assert apply_hard_guardrails(vw_tv, cand) is None





# --- Regressions from the $cruge review -------------------------------------------------

def test_storage_1tb_same_on_both_scales():
    from app.services.normalizer import normalize_storage_gb

    assert normalize_storage_gb(1000) == normalize_storage_gb(1024) == 1024
    assert normalize_storage_gb(2000) == 2048
    assert normalize_storage_gb(256) == 256


def test_multicolour_needs_every_colour_to_match():
    assert colours_compatible("Team Navy Blue 2/White", "White") is True  # one listed colour is a subset
    assert colours_compatible("Team Navy Blue 2/White", "Black & White") is False
    assert colours_compatible("Grey Mist/Racer Blue", "Grey") is True
    assert colours_compatible("Black", "Grey Melange") is False


def _cand(title, platform=Platform.FLIPKART, **kw):
    return CandidatePage(platform=platform, url="https://www.flipkart.com/x/p/itm1", title=title, **kw)


def _src(title, category, model_name, **kw):
    return CanonicalProduct(source_url="https://www.amazon.in/dp/X", title=title, category=category,
                            brand=kw.pop("brand", "Brand"), model_name=model_name, **kw)


def test_guardrails_from_review():
    redmi = _src("REDMI A7 Pro 5G (Black, 4GB RAM, 64GB)", Category.SMARTPHONES, "A7 Pro 5G",
                 brand="Redmi", ram_gb=4, storage_gb=64, colour="Black")
    assert apply_hard_guardrails(redmi, _cand("REDMI A7 Pro 4G (4GB RAM, 64GB, Black)", brand="Redmi")).verdict == "different_product"
    assert apply_hard_guardrails(redmi, _cand("REDMI A7 Pro 5G (Orange, 64 GB) (4 GB RAM)", brand="Redmi", colour="Orange")) is None  # assignment: phone colour may differ
    assert apply_hard_guardrails(redmi, _cand("REDMI A7 Pro 5G (Black, 64 GB) (4 GB RAM)", brand="Redmi", colour="Black")) is None

    iphone = _src("Apple iPhone 18 Pro (1 TB) - Black", Category.SMARTPHONES, "iPhone 18 Pro", brand="Apple", storage_gb=1000)
    assert apply_hard_guardrails(iphone, _cand("Apple iPhone 18 Pro (Black, 1 TB)", brand="Apple", storage_gb=1024)) is None
    assert apply_hard_guardrails(iphone, _cand("Apple iPhone 17 Pro (Black, 1 TB)", brand="Apple", storage_gb=1024)) is not None

    sony = _src("Sony BRAVIA 2M2 55 K-55S25BM2", Category.TELEVISIONS, "BRAVIA 2M2", brand="Sony",
                model_code="K-55S25BM2", screen_size_inches=55.0)
    assert apply_hard_guardrails(sony, _cand("Sony Bravia 2M2 139 cm (55 inch) K-55S25M2", brand="Sony", model_code="K-55S25M2")) is not None
    assert apply_hard_guardrails(sony, _cand("Sony Bravia 2M2 139 cm (55 inch) K-55S25BM2", brand="Sony", model_code="K55S25BM2")) is None

    conv = _src("Converse Chuck Taylor All Star Ox Canvas Sneaker Black", Category.SNEAKERS,
                "Chuck Taylor All Star Ox", brand="Converse", colour="Black")
    assert apply_hard_guardrails(conv, _cand("Converse Chuck Taylor All Star Leather Sneakers (Black)", brand="Converse", colour="Black")) is not None

    tiro = _src("adidas TIRO 23 League Jersey", Category.APPAREL, "TIRO 23 League Jersey", brand="adidas",
                colour="Team Navy Blue 2/White")
    assert apply_hard_guardrails(tiro, _cand("ADIDAS Men Fortore 23 Football Jersey", brand="ADIDAS", colour="Navy Blue")) is not None
    assert apply_hard_guardrails(tiro, _cand("ADIDAS Men Black & White Tiro 23 League Jersey", brand="ADIDAS", colour="White")) is not None
    assert apply_hard_guardrails(tiro, _cand("ADIDAS Men Navy Blue Tiro 23 League Jersey", brand="ADIDAS", colour="Navy Blue")) is None


def test_review_regression_harness_all_pass():
    import asyncio
    import app.services.matcher as m
    from scripts.review_regression import run

    m.RETRY_DELAY_SECONDS = 0
    assert asyncio.run(run()) == 0


def test_phone_colour_names_and_5g_from_20_link_run():
    vivo = CanonicalProduct(
        source_url="https://www.amazon.in/dp/B0H3KZHC8L", platform_source="amazon", title="vivo Y31 5G (Blush Red, 6GB RAM, 128GB Storage)",
        brand="vivo", model_name="Y31 5G", category=Category.SMARTPHONES, ram_gb=6, storage_gb=128, colour="Blush Red",
    )
    rose = _cand("Buy vivo Y31 5G (6GB RAM, 128GB, Rose Red) Online - Croma", brand="vivo", colour="Rose Red")
    rose.ram_gb, rose.storage_gb = 6, 128
    assert apply_hard_guardrails(vivo, rose) is None  # assignment: phone colour may differ
    redmi = CanonicalProduct(
        source_url="https://www.amazon.in/dp/B0GS5SM6JR", platform_source="amazon", title="REDMI A7 Pro 5G (Black, 4GB RAM, 64GB Storage)",
        brand="Redmi", model_name="A7 Pro 5G", category=Category.SMARTPHONES, ram_gb=4, storage_gb=64, colour="Black",
    )
    c4g = _cand("Buy Redmi A7 Pro (4GB RAM, 64GB, Black) Online - Croma", brand="Redmi", colour="Black")
    c4g.url = "https://www.croma.com/redmi-a7-pro-4gb-ram-64gb-black-/p/322535"
    assert apply_hard_guardrails(redmi, c4g) is not None


def test_discontinued_or_disabled_buttons_are_out_of_stock():
    # Croma keeps greyed-out Buy Now / Add to Cart buttons on a discontinued listing
    croma_discontinued = """
    <html><body>
    <span class="approvalStatus-span-message">This item has been discontinued</span>
    <button class="btn disable-btn-in-pdp disableBuyNow">Buy Now</button>
    <button class="btn pdp-add-to-cart disable-btn-in-pdp disableCartBtn">Add to Cart</button>
    </body></html>
    """
    status, _ = detect_stock_from_page(croma_discontinued)
    assert status == StockStatus.OUT_OF_STOCK

    # Disabled buttons alone are no sign of stock either way
    disabled_only = '<html><body><button disabled>Add to Cart</button></body></html>'
    status, _ = detect_stock_from_page(disabled_only)
    assert status != StockStatus.IN_STOCK

    active = '<html><body><button class="pdp-add-to-cart">Add to Cart</button></body></html>'
    status, _ = detect_stock_from_page(active)
    assert status == StockStatus.IN_STOCK


def test_tv_listing_without_our_code_but_with_sibling_codes_is_rejected():
    from app.services.matcher import _page_code_tokens

    sony = _src("Sony BRAVIA 2M2 55 inch K-55S25BM2", Category.TELEVISIONS, "BRAVIA 2M2",
                brand="Sony", model_code="K-55S25BM2", screen_size_inches=55.0)
    # Spec table missing (scraper copy); the page names only related models
    page = ('<img src="https://x/television/2/6/2/k-55s25m2-sony-original-imahe39.jpeg">'
            '<div>SONY BRAVIA 2 II 138.8 cm (55 inch) K-55S25EM2</div>')
    wrong = _cand("SONY BRAVIA 2 II 139 cm (55 inch) Ultra HD (4K) LED Smart Google TV", brand="Sony",
                  screen_size_inches=55.0, page_code_tokens=_page_code_tokens(page))
    v = apply_hard_guardrails(sony, wrong)
    assert v is not None and v.verdict == "different_product"

    # Our code appears (image name) next to siblings: not rejected by this rule
    page_ok = page + '<img src="https://x/television/a/b/c/k-55s25bm2-sony-original-imah1.jpeg">'
    right = _cand("SONY BRAVIA 2 II 139 cm (55 inch) Ultra HD (4K) LED Smart Google TV", brand="Sony",
                  screen_size_inches=55.0, page_code_tokens=_page_code_tokens(page_ok))
    assert apply_hard_guardrails(sony, right) is None


def test_same_style_code_beats_missing_model_number_in_title():
    tiro = _src("adidas Men TIRO 23 JSY Jerseys TENABL/White L", Category.APPAREL, "TIRO 23 JSY",
                brand="adidas", model_code="HR4608", colour="Blue")
    cand = _cand("ADIDAS Striped Men Crew Neck Blue T-Shirt", brand="ADIDAS", model_code="HR4608", colour="Blue")
    cand.url = "https://www.flipkart.com/adidas-striped-men-crew-neck-blue-t-shirt/p/itmc1a604341ed7d"
    v = apply_hard_guardrails(tiro, cand)
    assert v is None or v.verdict == "exact_match"

    # Without the code, the title's missing "23" still rejects it
    cand.model_code = None
    v = apply_hard_guardrails(tiro, cand)
    assert v is not None and v.verdict == "different_product"


def test_other_style_code_and_department_gender_reject_womens_jersey():
    mufc = _src("adidas x Manchester United 24/25 Home Jersey Round Neck Football Tee", Category.APPAREL,
                "Manchester United 24/25 Home Jersey", brand="adidas", model_code="IU1397", colour="Red",
                raw_specs={"Department\n   ‏": "Men"})
    womens = _cand("ADIDAS Printed Women Crew Neck Red T-Shirt", brand="ADIDAS", model_code="IT1973", colour="MUFRED")
    womens.url = "https://www.flipkart.com/adidas-printed-women-crew-neck-red-t-shirt/p/itm0e92fac205989"
    v = apply_hard_guardrails(mufc, womens)
    assert v is not None and v.verdict == "different_product"

    # No style code on the listing: the women's cut is still rejected through Amazon's "Department: Men"
    womens.model_code = None
    v = apply_hard_guardrails(mufc, womens)
    assert v is not None and v.verdict == "different_product" and "women" in v.reason

    right = _cand("ADIDAS Graphic Print Men Crew Neck Red T-Shirt", brand="ADIDAS", model_code="IU1397", colour="MUFRED")
    right.url = "https://www.flipkart.com/adidas-graphic-print-men-crew-neck-red-t-shirt/p/itm7c11def2232b6"
    v = apply_hard_guardrails(mufc, right)
    assert v is None or v.verdict == "exact_match"


def test_myntra_listing_number_is_not_a_style_code():
    polo = _src("Puma Ess Logo Polo M", Category.APPAREL, "Ess Logo Polo M", brand="Puma",
                model_code="68709349", colour="Red")
    myntra = _cand("Puma Men Logo Polo", platform=Platform.MYNTRA, brand="Puma", model_code="30850258", colour="Red")
    myntra.url = "https://www.myntra.com/tshirts/puma/puma-mens-logo-polo---red/30850258/buy"
    v = apply_hard_guardrails(polo, myntra)
    assert v is None or v.verdict != "different_product" or "style code" not in v.reason
    # A real, different Puma code on the listing still rejects it
    other = _cand("Puma Men Polo", brand="Puma", model_code="68709301", colour="Red")
    other.url = "https://www.flipkart.com/puma-solid-men-polo-neck-red-t-shirt/p/itmc9c78cee665be"
    v = apply_hard_guardrails(polo, other)
    assert v is not None and v.verdict == "different_product"
