import base64
import json
import re
from typing import Any, Optional
import httpx

from app.config import Settings


FALLBACK_GEMINI_MODELS = (
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-2.0-flash",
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

    async def _discover_flash_model(self, client: httpx.AsyncClient) -> Optional[str]:
        """Query Gemini ListModels to pick an active flash model for this API key."""
        try:
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": self.settings.gemini_api_key},
            )
            if resp.status_code >= 400:
                return None
            models = resp.json().get("models") or []
            candidates = [
                m["name"].replace("models/", "")
                for m in models
                if "flash" in m.get("name", "").lower()
                and "generateContent" in (m.get("supportedGenerationMethods") or [])
                and "tts" not in m.get("name", "").lower()
                and "image" not in m.get("name", "").lower()
            ]
            # Prefer lite / newer flash variants first
            candidates.sort(key=lambda n: ("lite" not in n, n), reverse=False)
            return candidates[0] if candidates else None
        except Exception:
            return None

    async def _gemini_json(
        self,
        prompt: str,
        *,
        system_instruction: str,
        image_urls: list[str],
    ) -> Optional[dict[str, Any]]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for img_url in image_urls[:3]:
            fetched = await self._fetch_image_b64(img_url)
            if fetched:
                mime, b64 = fetched
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        headers = {"x-goog-api-key": self.settings.gemini_api_key, "Content-Type": "application/json"}
        candidates: list[str] = []
        for m in [self._resolved_gemini_model, self.settings.gemini_model, *FALLBACK_GEMINI_MODELS]:
            if m and m not in candidates:
                candidates.append(m)

        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                for model in candidates:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    resp = await client.post(url, headers=headers, json=body)
                    if resp.status_code < 400:
                        self._resolved_gemini_model = model
                        data = resp.json()
                        cand_list = data.get("candidates") or []
                        if not cand_list:
                            continue
                        text = cand_list[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        parsed = _parse_json_loose(text)
                        if parsed is not None:
                            return parsed
                    else:
                        self.last_error = f"Gemini {model} HTTP {resp.status_code}: {resp.text[:160]}"
                        # Stop retrying immediately on auth error
                        if resp.status_code in (401, 403):
                            return None

                # Last resort: dynamically query available Flash models
                discovered = await self._discover_flash_model(client)
                if discovered and discovered not in candidates:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{discovered}:generateContent"
                    resp = await client.post(url, headers=headers, json=body)
                    if resp.status_code < 400:
                        self._resolved_gemini_model = discovered
                        data = resp.json()
                        cand_list = data.get("candidates") or []
                        if cand_list:
                            text = cand_list[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                            return _parse_json_loose(text)
        except Exception as exc:
            self.last_error = f"Gemini request error: {exc}"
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
            "temperature": 0.1,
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
