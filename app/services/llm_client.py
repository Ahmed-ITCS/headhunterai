"""OpenRouter chat client with strict-JSON structured output and corrective retry."""

import json
import logging

from openai import OpenAI
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.prompts import REPAIR_SUFFIX

logger = logging.getLogger("hh.llm")

_client: OpenAI | None = None


def client() -> OpenAI:
    global _client
    if _client is None:
        api_key_raw = settings.openrouter_api_key_value
        # Validate and sanitize the API key: must be a non-empty string with surrounding whitespace removed
        if not isinstance(api_key_raw, str) or not api_key_raw.strip():
            raise RuntimeError(
                "OPENROUTER_API_KEY is not set. Generate a key at https://openrouter.ai/keys and save it to .env; OPENAI_API_KEY also works as a compatibility alias."
            )
        api_key = api_key_raw.strip()

        # Build default headers explicitly to ensure the Authorization header is sent as
        # "Bearer <key>" (some SDKs or proxies may otherwise strip or alter headers).
        default_headers = {
            "Authorization": "Bearer " + api_key,
            "HTTP-Referer": "http://localhost:8000",
            "X-Title": "HeadHunter AI",
        }

        _client = OpenAI(
            base_url=settings.OPENROUTER_BASE_URL,
            api_key=api_key,
            timeout=settings.LLM_TIMEOUT_SECONDS,
            default_headers=default_headers,
        )
    return _client


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        first_newline = text.find("\n")
        if first_newline != -1:
            text = text[first_newline + 1 :]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def complete_structured(system_prompt: str, schema: type[BaseModel]) -> BaseModel:
    """Call the configured OpenRouter model; validate against `schema`.

    On validation failure, retries once feeding the error back to the model.
    Raises ValueError after exhausting retries (caller marks job failed).
    """
    messages = [{"role": "user", "content": system_prompt}]
    previous_raw = ""
    last_error: Exception | None = None

    for attempt in range(settings.LLM_MAX_RETRIES + 1):
        content = system_prompt if attempt == 0 else (
            system_prompt + REPAIR_SUFFIX.format(error=last_error, previous=previous_raw[:4000])
        )
        messages = [{"role": "user", "content": content}]

        try:
            response = client().chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                messages=messages,
                temperature=0,
                max_tokens=4096,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            if getattr(exc, "status_code", None) == 401 or "Missing Authentication header" in message or "AuthenticationError" in type(exc).__name__:
                raise ValueError(
                    "OpenRouter rejected the API key. Regenerate a valid key at https://openrouter.ai/keys, put it in .env as OPENROUTER_API_KEY, and restart the app."
                ) from exc
            raise
        raw = response.choices[0].message.content or ""
        try:
            return schema.model_validate_json(_strip_fences(raw))
        except ValidationError as exc:
            last_error = exc
            previous_raw = raw
            logger.warning("LLM output failed schema validation (attempt %d): %s", attempt + 1, exc)
        except json.JSONDecodeError as exc:
            last_error = exc
            previous_raw = raw
            logger.warning("LLM output was not valid JSON (attempt %d)", attempt + 1)

    raise ValueError(f"LLM output failed schema validation after retries: {last_error}")
