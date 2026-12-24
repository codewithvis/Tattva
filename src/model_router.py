"""
Provider-Independent Model Router & Execution Controls for Tattva (Phase 4).

Routes tasks by complexity (`simple`, `complex`, `extraction`), enforces
timeouts, validates model output against empty/malformed responses, tracks
latency and estimated token usage, and degrades gracefully on provider failure.
"""

from dataclasses import dataclass
import time
from typing import Optional

from config import Config
from src.llm import BaseLLMProvider, LLMError, get_llm_provider


@dataclass
class ModelCallResult:
    """Structured result of a routed model invocation."""

    text: str
    provider_name: str
    model_tier: str  # "lightweight" | "standard" | "complex"
    latency_ms: float
    estimated_input_tokens: int
    estimated_output_tokens: int
    degraded: bool = False
    error_message: str = ""


class ModelRouter:
    """Routes requests to an appropriate LLM provider with output validation."""

    def __init__(
        self,
        primary_provider: Optional[BaseLLMProvider] = None,
        fallback_provider: Optional[BaseLLMProvider] = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._primary = primary_provider
        self._fallback = fallback_provider
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def select_tier(complexity: str, has_conflicts: bool = False) -> str:
        if has_conflicts or complexity == "complex":
            return "complex"
        if complexity == "simple":
            return "lightweight"
        return "standard"

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len((text or "").split()) * 4 // 3)

    @staticmethod
    def validate_model_output(text: str) -> str:
        """Reject empty or malformed/control-only model responses."""
        cleaned = (text or "").strip()
        if len(cleaned) < 10:
            raise LLMError("Model output was empty or too short to be valid.")
        if cleaned.startswith("{") and not cleaned.endswith("}"):
            raise LLMError("Model output contained truncated/malformed JSON.")
        return cleaned

    def invoke(
        self,
        system_prompt: str,
        user_prompt: str,
        complexity: str = "standard",
        has_conflicts: bool = False,
    ) -> ModelCallResult:
        tier = self.select_tier(complexity, has_conflicts=has_conflicts)
        in_tokens = self._estimate_tokens(system_prompt) + self._estimate_tokens(user_prompt)

        provider = self._primary
        if provider is None:
            provider = get_llm_provider()

        t0 = time.perf_counter()
        try:
            raw = provider.generate(system_prompt=system_prompt, user_prompt=user_prompt)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            if elapsed_ms > self.timeout_seconds * 1000:
                raise LLMError(
                    f"Model response exceeded timeout of {self.timeout_seconds:.1f}s."
                )
            valid_text = self.validate_model_output(raw)
            return ModelCallResult(
                text=valid_text,
                provider_name=type(provider).__name__,
                model_tier=tier,
                latency_ms=round(elapsed_ms, 2),
                estimated_input_tokens=in_tokens,
                estimated_output_tokens=self._estimate_tokens(valid_text),
            )
        except Exception as exc:
            if self._fallback is not None:
                try:
                    t1 = time.perf_counter()
                    fb_raw = self._fallback.generate(system_prompt=system_prompt, user_prompt=user_prompt)
                    fb_valid = self.validate_model_output(fb_raw)
                    return ModelCallResult(
                        text=fb_valid,
                        provider_name=type(self._fallback).__name__,
                        model_tier=tier,
                        latency_ms=round((time.perf_counter() - t1) * 1000, 2),
                        estimated_input_tokens=in_tokens,
                        estimated_output_tokens=self._estimate_tokens(fb_valid),
                        degraded=True,
                        error_message=str(exc),
                    )
                except Exception as fb_exc:
                    raise LLMError(
                        f"Primary and fallback providers failed: {type(exc).__name__} / {type(fb_exc).__name__}"
                    ) from fb_exc
            if isinstance(exc, LLMError):
                raise
            raise LLMError(f"Provider invocation failed: {type(exc).__name__}") from exc
