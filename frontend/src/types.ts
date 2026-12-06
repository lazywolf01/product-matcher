export type Category = 'smartphones' | 'televisions' | 'sneakers' | 'apparel' | 'unsupported';
export type Platform = 'flipkart' | 'croma' | 'myntra';
export type StockStatus = 'in_stock' | 'out_of_stock' | 'not_listed' | 'unknown';

export interface CanonicalProduct {
  asin: string;
  source_url: string;
  title: string;
  category: Category;
  brand: string;
  brand_aliases: string[];
  model_name: string;
  model_code?: string | null;
  ram_gb?: number | null;
  storage_gb?: number | null;
  screen_size_inches?: number | null;
  colour?: string | null;
  colour_family?: string | null;
  price?: string | null;
  image_url?: string | null;
  fetch_provider: string;
}

export interface PlatformResult {
  platform: Platform;
  platform_name: string;
  status: StockStatus;
  product_url?: string | null;
  matched_title?: string | null;
  price?: string | null;
  image_url?: string | null;
  reason: string;
  confidence: number;
  closest_rejected_note?: string | null;
  candidates_checked: number;
  providers_used: string[];
  warning?: string | null;
  also_listed?: string[];
}

export interface MatchResponse {
  source: CanonicalProduct;
  results: PlatformResult[];
  cached: boolean;
  elapsed_ms: number;
  warnings: string[];
}

export interface ProviderStatus {
  gemini_configured: boolean;
  openai_configured: boolean;
  serper_configured: boolean;
  firecrawl_configured: boolean;
  scraperapi_configured: boolean;
  playwright_enabled: boolean;
  scraper_priority: string;
}
