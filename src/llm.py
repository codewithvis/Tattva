"""
LLM Integration Module for Tattva (Phase 7).

Provides a modular provider interface with Google Gemini as the default backend.
Loads API keys from Config (.env) and handles API errors and rate limits gracefully.
"""

from abc import ABC, abstractmethod
import time
from typing import Optional

from google import genai
from google.genai import types
from google.genai.errors import APIError

from config import Config


class LLMError(Exception):
    """Raised when the LLM provider is misconfigured or fails to respond."""


class BaseLLMProvider(ABC):
    """Abstract base class so additional LLM providers can be plugged in easily."""

    @abstractmethod
    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Generate a text response given a system prompt and user prompt."""


class GeminiLLMProvider(BaseLLMProvider):
    """Google Gemini API provider using the official google-genai SDK."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: str = Config.GEMINI_MODEL,
        temperature: float = Config.LLM_TEMPERATURE,
        max_output_tokens: int = Config.LLM_MAX_OUTPUT_TOKENS,
    ) -> None:
        self.api_key = (api_key if api_key is not None else Config.GEMINI_API_KEY).strip()
        self.model_name = model_name
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens

        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            raise LLMError(
                "GEMINI_API_KEY is missing or not configured. "
                "Please set GEMINI_API_KEY in your .env file."
            )

        self.client = genai.Client(api_key=self.api_key)

    def generate(self, system_prompt: str, user_prompt: str, max_retries: int = 2) -> str:
        """Call Gemini to generate a grounded response with bounded retry on transient errors."""
        last_exc: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            try:
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=self.temperature,
                        max_output_tokens=self.max_output_tokens,
                    ),
                )
                text = getattr(response, "text", None)
                if not text or not text.strip():
                    raise LLMError(
                        "The Gemini API returned an empty response. Please try again."
                    )
                return text.strip()
            except LLMError:
                raise
            except APIError as exc:
                last_exc = exc
                msg = str(exc)
                if "401" in msg or "403" in msg or "API_KEY_INVALID" in msg:
                    raise LLMError(
                        "Invalid Gemini API key. Please check GEMINI_API_KEY in your .env file."
                    ) from exc
                if "404" in msg or "NOT_FOUND" in msg:
                    raise LLMError(
                        f"Configured Gemini model '{self.model_name}' was not found or is unavailable."
                    ) from exc
                if ("429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg) and attempt < max_retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    raise LLMError(
                        "Gemini API rate limit or quota exceeded. Please wait a moment and try again."
                    ) from exc
                raise LLMError("Gemini API request failed due to an upstream error.") from exc
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise LLMError("Unexpected error calling Gemini API. Please retry.") from exc
        raise LLMError(f"Gemini API failed after retries: {type(last_exc).__name__}")


def get_llm_provider(provider_name: str = Config.LLM_PROVIDER) -> BaseLLMProvider:
    """Factory function returning the configured LLM provider."""
    provider = (provider_name or "gemini").lower()
    if provider == "gemini":
        return GeminiLLMProvider()
    raise LLMError(
        f"Unsupported LLM_PROVIDER '{provider_name}'. Currently supported: 'gemini'."
    )
