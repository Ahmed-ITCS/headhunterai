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
        if not settings.OPENROUTER_API_KEY:
            raise RuntimeError(
                "OPENROUTER_API_KEY is not set. Add it to .env (free key at openrouter.ai/keys)."
            )
        _client = OpenAI(
            base_url=settings.OPENROUTER_BASE_URL,
            api_key=settings.OPENROUTER_API_KEY,
            timeout=settings.LLM_TIMEOUT_SECONDS,
            default_headers={
                "HTTP-Referer": "http://localhost:8000",
                "X-Title": "HeadHunter AI",
            },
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

        response = client().chat.completions.create(
            model=settings.OPENROUTER_MODEL,
            messages=messages,
            temperature=0,
            max_tokens=4096,
            response_format={"type": "json_object"},
        )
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
