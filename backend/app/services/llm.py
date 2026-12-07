import asyncio
import base64
import json
import re
from typing import Any, Optional
import httpx

from app.config import Settings


# Only a last resort: the live model list from ListModels is tried first.
FALLBACK_GEMINI_MODELS = (
    "gemini-flash-latest",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
)


class LLMClient:
    """
    Lightweight async LLM client supporting Google Gemini (primary free tier)
    and OpenAI (optional fallback), including multimodal image inputs and
    automatic Gemini model discovery if a configured model ID is unavailable.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._resolved_gemini_model: Optional[str] = None
        self._discovered_models: Optional[list[str]] = None
        self._dead_models: set[str] = set()
        self._errors: list[str] = []
        self.last_error: Optional[str] = None

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.gemini_api_key or self.settings.openai_api_key)

    async def generate_json(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        image_urls: Optional[list[str]] = None,
    ) -> Optional[dict[str, Any]]:
        self.last_error = None
        if self.settings.gemini_api_key:
            result = await self._gemini_json(
                prompt,
                system_instruction=system_instruction,
                image_urls=image_urls or [],
            )
            if result is not None:
                return result

        if self.settings.openai_api_key:
            return await self._openai_json(
                prompt,
                system_instruction=system_instruction,
                image_urls=image_urls or [],
            )

        return None

    async def _fetch_image_b64(self, url: str) -> Optional[tuple[str, str]]:
        if not url or not url.startswith("http"):
            return None
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                resp = await client.get(url)
                if resp.status_code != 200 or len(resp.content) > 4_000_000:
                    return None
                mime = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
                if not mime.startswith("image/"):
                    return None
                return mime, base64.b64encode(resp.content).decode("ascii")
        except Exception:
            return None

    async def _list_flash_models(self, client: httpx.AsyncClient) -> list[str]:
        """Ask Gemini which flash models this key can use right now (names change and old ones get retired)."""
        if self._discovered_models is not None:
            return self._discovered_models
        try:
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                headers={"x-goog-api-key": self.settings.gemini_api_key},
            )
            if resp.status_code >= 400:
                self._errors.append(f"ListModels HTTP {resp.status_code}")
                return []
            names = [
                m["name"].replace("models/", "")
                for m in resp.json().get("models") or []
                if "flash" in m.get("name", "").lower()
                and "generateContent" in (m.get("supportedGenerationMethods") or [])
                and not any(bad in m.get("name", "").lower() for bad in ("tts", "image", "audio", "live", "embedding"))
            ]

            def _key(n: str):
                ver = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
                unstable = any(t in n for t in ("preview", "exp"))
                return (unstable, -float(ver.group(1)) if ver else 0.0, "lite" in n, n)

            self._discovered_models = sorted(names, key=_key)
            return self._discovered_models
        except Exception as exc:
            self._errors.append(f"ListModels error: {exc}")
            return []

    async def _gemini_json(
        self,
        prompt: str,
        *,
        system_instruction: str,
        image_urls: list[str],
    ) -> Optional[dict[str, Any]]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        # Label every image ("Image #2:") so a failed download doesn't shift the numbering the prompt uses
        fetched_all = await asyncio.gather(*(self._fetch_image_b64(u) for u in image_urls[:9]))
        for num, fetched in enumerate(fetched_all, start=1):
            if fetched:
                mime, b64 = fetched
                parts.append({"text": f"Image #{num}:"})
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})
            else:
                parts.append({"text": f"Image #{num}: (could not be loaded)"})

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        headers = {"x-goog-api-key": self.settings.gemini_api_key, "Content-Type": "application/json"}
        self._errors = []
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                discovered = await self._list_flash_models(client)
                candidates: list[str] = []
                for m in [self._resolved_gemini_model, self.settings.gemini_model, *discovered, *FALLBACK_GEMINI_MODELS]:
                    if m and m not in candidates and m not in self._dead_models:
                        candidates.append(m)

                # When every model is rate-limited (per-minute quota) or overloaded (503), wait for the quota window and go again
                # instead of handing the verdicts to the much weaker keyword fallback.
                for round_no in range(3):
                    all_rate_limited = True
                    for model in candidates[:6]:
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                        try:
                            for attempt in range(2):
                                resp = await client.post(url, headers=headers, json=body)
                                if resp.status_code in (429, 500, 503) and attempt == 0:
                                    await asyncio.sleep(2.0)  # rate limit / overloaded: one short retry
                                    continue
                                break
                        except httpx.TransportError as exc:
                            # One model hanging or dropping the connection must not end the whole check:
                            # note it and try the next model.
                            all_rate_limited = False
                            self._errors.append(f"{model} request error: {type(exc).__name__}")
                            continue
                        if resp.status_code not in (429, 503):
                            all_rate_limited = False  # 503 "high demand" passes like a rate limit: wait and retry
                        if resp.status_code >= 400:
                            self._errors.append(f"{model} HTTP {resp.status_code}: {resp.text[:120]}")
                            if resp.status_code == 429 and "per day" in resp.text.lower().replace("perday", "per day"):
                                self._dead_models.add(model)  # daily quota used up: skip it for this run
                            if resp.status_code == 404:
                                self._dead_models.add(model)  # retired model, never try it again
                            if resp.status_code in (401, 403):
                                break  # bad key: no model will work
                            continue
                        text = _response_text(resp.json())
                        parsed = _parse_json_loose(text)
                        if parsed is not None:
                            self._resolved_gemini_model = model
                            return parsed
                        self._errors.append(f"{model}: unparseable response ({text[:80]!r})")
                    if not all_rate_limited:
                        break
                    await asyncio.sleep(20.0 * (round_no + 1))
        except Exception as exc:
            self._errors.append(f"Gemini request error: {type(exc).__name__}: {exc}")
        self.last_error = " | ".join(self._errors[-4:]) or "Gemini returned nothing"
        return None

    async def _openai_json(
        self,
        prompt: str,
        *,
        system_instruction: str,
        image_urls: list[str],
    ) -> Optional[dict[str, Any]]:
        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
        }
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img_url in image_urls[:3]:
            if img_url and img_url.startswith("http"):
                content.append({"type": "image_url", "image_url": {"url": img_url}})

        messages: list[dict[str, Any]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": content})

        body = {
            "model": self.settings.openai_model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                resp = await client.post(url, headers=headers, json=body)
                if resp.status_code >= 400:
                    self.last_error = f"OpenAI HTTP {resp.status_code}"
                    return None
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                return _parse_json_loose(text)
        except Exception as exc:
            self.last_error = f"OpenAI request error: {exc}"
            return None


def _parse_json_loose(raw: str) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {"items": parsed}
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None


def _response_text(data: dict[str, Any]) -> str:
    """Join the answer text of the first candidate, skipping "thought" parts of thinking models."""
    cand_list = data.get("candidates") or []
    if not cand_list:
        return ""
    parts = (cand_list[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
