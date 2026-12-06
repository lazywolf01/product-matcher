from functools import lru_cache
from typing import Any, Literal
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Cross-Platform Product Matcher"
    gemini_api_key: str = ""
    gemini_model: str = ""  # empty = use the best flash model Gemini lists for this key
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    serper_api_key: str = ""
    firecrawl_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("FIRECRAWL_API_KEY", "FIRECRAWL_KEY", "firecrawl_api_key"),
    )
    # Accept common spellings of the env var name (SCRAPERAPI_KEY is the documented one)
    scraperapi_key: str = Field(
        default="",
        validation_alias=AliasChoices("SCRAPERAPI_KEY", "SCRAPER_API_KEY", "SCRAPERAPI_API_KEY", "scraperapi_key"),
    )
    scraper_priority: Literal["auto", "firecrawl_first", "scraperapi_first", "direct_only"] = "auto"

    enable_playwright: bool = False
    cache_ttl_seconds: int = 3600
    cache_db_path: str = "data/cache.db"
    request_timeout_seconds: float = 25.0

    @field_validator(
        "gemini_api_key",
        "gemini_model",
        "openai_api_key",
        "serper_api_key",
        "firecrawl_api_key",
        "scraperapi_key",
        mode="before",
    )
    @classmethod
    def _strip_whitespace(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v


@lru_cache
def get_settings() -> Settings:
    return Settings()
