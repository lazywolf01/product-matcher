import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.models.schemas import (
    CATEGORY_PLATFORMS,
    Category,
    MatchRequest,
    MatchResponse,
    ProviderStatus,
)
from app.services.amazon import AmazonExtractor, is_amazon_url
from app.services.cache import ResponseCache
from app.services.fetcher import HybridFetcher
from app.services.llm import LLMClient
from app.services.matcher import PLATFORM_DISPLAY_NAMES, ProductMatcherService
from app.services.search import SerperSearchClient


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
settings = get_settings()
app = FastAPI(title=settings.app_name, version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

cache = ResponseCache(settings.cache_db_path, ttl_seconds=settings.cache_ttl_seconds)
fetcher = HybridFetcher(settings)
llm = LLMClient(settings)
search_client = SerperSearchClient(settings, cache=cache)
amazon_extractor = AmazonExtractor(fetcher=fetcher, llm=llm, search=search_client)
matcher_service = ProductMatcherService(fetcher=fetcher, search=search_client, llm=llm, cache=cache)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/version")
async def version() -> dict[str, str]:
    return {"commit": os.environ.get("RENDER_GIT_COMMIT", "unknown")[:7]}


@app.get("/api/status", response_model=ProviderStatus)
async def provider_status() -> ProviderStatus:
    return ProviderStatus(
        gemini_configured=bool(settings.gemini_api_key),
        openai_configured=bool(settings.openai_api_key),
        serper_configured=bool(settings.serper_api_key),
        firecrawl_configured=bool(settings.firecrawl_api_key),
        scraperapi_configured=bool(settings.scraperapi_key),
        playwright_enabled=settings.enable_playwright,
        scraper_priority=settings.scraper_priority,
    )


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _run_match_pipeline(url: str, bypass_cache: bool) -> MatchResponse:
    t0 = time.perf_counter()
    clean_url = url.strip()
    if not is_amazon_url(clean_url):
        raise HTTPException(status_code=400, detail="Please enter a valid Amazon product URL (amazon.in or amzn.in).")

    cache_key = f"match:v4:{clean_url}"
    if not bypass_cache:
        cached = cache.get(cache_key)
        if cached:
            resp = MatchResponse.model_validate(cached)
            resp.cached = True
            resp.elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return resp

    source = await amazon_extractor.extract(clean_url)
    if source.category == Category.UNSUPPORTED:
        raise HTTPException(
            status_code=422,
            detail=(
                "This product doesn't appear to be in the 4 supported categories "
                "(Smartphones, Televisions, Sneakers, or T-shirts/polos/jerseys)."
            ),
        )

    platforms = CATEGORY_PLATFORMS[source.category]
    results = await asyncio.gather(*[matcher_service.match_platform(source, p) for p in platforms])
    warnings = [r.warning for r in results if r.warning]
    if llm.last_error:
        warnings.append(f"AI fallback active ({llm.last_error})")

    response = MatchResponse(
        source=source,
        results=list(results),
        cached=False,
        elapsed_ms=int((time.perf_counter() - t0) * 1000),
        warnings=warnings,
    )
    if not warnings:
        cache.set(cache_key, response.model_dump(mode="json"))
    return response


@app.post("/api/match", response_model=MatchResponse)
async def match_product(req: MatchRequest) -> MatchResponse:
    return await _run_match_pipeline(req.url, req.bypass_cache)


@app.post("/api/match/stream")
async def match_product_stream(req: MatchRequest) -> StreamingResponse:
    async def event_stream() -> AsyncGenerator[str, None]:
        t0 = time.perf_counter()
        clean_url = req.url.strip()
        if not is_amazon_url(clean_url):
            yield _sse("error", {"detail": "Please enter a valid Amazon product URL (amazon.in or amzn.in)."})
            return

        cache_key = f"match:v4:{clean_url}"
        if not req.bypass_cache:
            cached = cache.get(cache_key)
            if cached:
                yield _sse("progress", {"step": "cache", "message": "Loaded verified result from cache."})
                resp = MatchResponse.model_validate(cached)
                resp.cached = True
                resp.elapsed_ms = int((time.perf_counter() - t0) * 1000)
                yield _sse("result", resp.model_dump(mode="json"))
                return

        try:
            yield _sse("progress", {"step": "amazon", "message": "Reading Amazon product page & extracting specs..."})
            source = await amazon_extractor.extract(clean_url)
        except Exception as exc:
            yield _sse("error", {"detail": str(exc)})
            return

        if source.category == Category.UNSUPPORTED:
            yield _sse(
                "error",
                {
                    "detail": (
                        "This product doesn't appear to belong to the 4 supported categories: "
                        "Smartphones, Televisions, Sneakers, or T-shirts/polos/jerseys."
                    )
                },
            )
            return

        yield _sse("source", source.model_dump(mode="json"))
        platforms = CATEGORY_PLATFORMS[source.category]
        platform_names = " & ".join(PLATFORM_DISPLAY_NAMES[p] for p in platforms)
        yield _sse(
            "progress",
            {
                "step": "search",
                "message": f"Searching {platform_names} and verifying exact brand, model & variant...",
            },
        )

        results = await asyncio.gather(*[matcher_service.match_platform(source, p) for p in platforms])
        warnings = [r.warning for r in results if r.warning]
        if llm.last_error:
            warnings.append(f"AI fallback active ({llm.last_error})")
        response = MatchResponse(
            source=source,
            results=list(results),
            cached=False,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            warnings=warnings,
        )
        if not warnings:
            cache.set(cache_key, response.model_dump(mode="json"))
        yield _sse("result", response.model_dump(mode="json"))

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# Serve built React SPA when present (single-URL production deployment)
_BASE_DIR = Path(__file__).resolve().parents[1]
_CANDIDATE_DISTS = [
    _BASE_DIR / "frontend_dist",
    _BASE_DIR.parent / "frontend" / "dist",
    Path.cwd() / "frontend_dist",
]
FRONTEND_DIST = next((p for p in _CANDIDATE_DISTS if p.exists()), None)

if FRONTEND_DIST is not None:
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
