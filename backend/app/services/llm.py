import base64
import json
import re
from typing import Any, Optional
import httpx

from app.config import Settings


class LLMClient:
    """
    Lightweight async LLM client supporting Google Gemini (primary free tier)
    and OpenAI (optional fallback), including multimodal image inputs.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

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

    async def _gemini_json(
        self,
        prompt: str,
        *,
        system_instruction: str,
        image_urls: list[str],
    ) -> Optional[dict[str, Any]]:
        model = self.settings.gemini_model
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={self.settings.gemini_api_key}"
        )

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

        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                resp = await client.post(url, json=body)
                if resp.status_code >= 400:
                    return None
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    return None
                text = (
                    candidates[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                )
                return _parse_json_loose(text)
        except Exception:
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
                    return None
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                return _parse_json_loose(text)
        except Exception:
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
