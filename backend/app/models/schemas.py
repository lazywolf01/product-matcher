from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class Category(str, Enum):
    SMARTPHONES = "smartphones"
    TELEVISIONS = "televisions"
    SNEAKERS = "sneakers"
    APPAREL = "apparel"
    UNSUPPORTED = "unsupported"


class Platform(str, Enum):
    FLIPKART = "flipkart"
    CROMA = "croma"
    MYNTRA = "myntra"


class StockStatus(str, Enum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    NOT_LISTED = "not_listed"
    # The store blocked us from opening listings, so we cannot honestly say "Not listed"
    UNKNOWN = "unknown"


CATEGORY_PLATFORMS: dict[Category, list[Platform]] = {
    Category.SMARTPHONES: [Platform.FLIPKART, Platform.CROMA],
    Category.TELEVISIONS: [Platform.FLIPKART, Platform.CROMA],
    Category.SNEAKERS: [Platform.FLIPKART, Platform.MYNTRA],
    Category.APPAREL: [Platform.FLIPKART, Platform.MYNTRA],
}


CATEGORY_LABELS: dict[Category, str] = {
    Category.SMARTPHONES: "Smartphones",
    Category.TELEVISIONS: "Televisions",
    Category.SNEAKERS: "Sneakers",
    Category.APPAREL: "T-shirts, polos and jerseys",
    Category.UNSUPPORTED: "Unsupported category",
}


class CanonicalProduct(BaseModel):
    asin: str = ""
    source_url: str
    title: str
    category: Category
    brand: str
    brand_aliases: list[str] = Field(default_factory=list)
    model_name: str
    model_code: Optional[str] = None
    ram_gb: Optional[int] = None
    storage_gb: Optional[int] = None
    screen_size_inches: Optional[float] = None
    colour: Optional[str] = None
    colour_family: Optional[str] = None
    price: Optional[str] = None
    image_url: Optional[str] = None
    raw_specs: dict[str, str] = Field(default_factory=dict)
    search_queries: dict[str, list[str]] = Field(default_factory=dict)
    fetch_provider: str = "unknown"


class CandidatePage(BaseModel):
    platform: Platform
    url: str
    title: str = ""
    snippet: str = ""
    brand: Optional[str] = None
    model_code: Optional[str] = None
    ram_gb: Optional[int] = None
    storage_gb: Optional[int] = None
    screen_size_inches: Optional[float] = None
    colour: Optional[str] = None
    price: Optional[str] = None
    image_url: Optional[str] = None
    availability: Optional[StockStatus] = None
    availability_signals: list[str] = Field(default_factory=list)
    raw_text: str = ""
    # Model-code-like tokens anywhere on the page (normalised), for TV model-code checks
    page_code_tokens: list[str] = Field(default_factory=list)
    # Store's own model/collection name (Myntra "Collection Name": "Court Vision Alta")
    collection_name: Optional[str] = None
    # Other colours of the same product on the store: [{"label": "Maroon", "url": "https://..."}]
    colour_variants: list[dict[str, str]] = Field(default_factory=list)
    fetch_provider: str = "unknown"
    fetch_error: Optional[str] = None
    # Filled in during matching: who judged this listing ("rule", "ai", "heuristic", "blocked") and why
    judged_by: Optional[str] = None
    verdict: Optional[str] = None
    verdict_reason: Optional[str] = None


class CandidateLog(BaseModel):
    url: str
    title: str
    judged_by: str
    verdict: str
    reason: str
    fetch_provider: str


class MatchVerdict(BaseModel):
    verdict: str  # "exact_match" | "wrong_variant" | "different_product"
    confidence: float = 0.0
    reason: str = ""
    brand_match: bool = False
    model_match: bool = False
    attribute_match: bool = False


class PlatformResult(BaseModel):
    platform: Platform
    platform_name: str
    status: StockStatus
    product_url: Optional[str] = None
    matched_title: Optional[str] = None
    price: Optional[str] = None
    image_url: Optional[str] = None
    reason: str
    confidence: float = 0.0
    closest_rejected_note: Optional[str] = None
    candidates_checked: int = 0
    providers_used: list[str] = Field(default_factory=list)
    warning: Optional[str] = None
    checked: list[CandidateLog] = Field(default_factory=list)
    # Other listings of the same product on this store that also passed every check
    also_listed: list[str] = Field(default_factory=list)


class MatchResponse(BaseModel):
    source: CanonicalProduct
    results: list[PlatformResult]
    cached: bool = False
    elapsed_ms: int = 0
    warnings: list[str] = Field(default_factory=list)


class MatchRequest(BaseModel):
    url: str
    bypass_cache: bool = False


class ProviderStatus(BaseModel):
    gemini_configured: bool
    openai_configured: bool
    serper_configured: bool
    firecrawl_configured: bool
    scraperapi_configured: bool
    playwright_enabled: bool
    scraper_priority: str
