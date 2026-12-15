"""
backend/services/ai/gemini_service.py
=====================================
Central AI Service for Google Gemini with Ollama fallback,
model routing, real token tracking, pricing versioning & reproducibility,
request-specific output limits, latency breakdown, and schema validation.
"""
import os
import json
import time
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, Generator, Optional, Tuple
try:
    from google import genai
    from google.genai import types as genai_types
except ImportError:
    genai = None
    genai_types = None
try:
    import ollama
except ImportError:
    ollama = None
from config import Config
from .exceptions import (
    AIServiceError,
    AITimeoutError,
    AIRateLimitError,
    AIValidationError,
    AIProviderUnavailableError,
)
from .pricing import (
    calculate_token_cost,
    get_model_pricing_metadata,
    get_max_output_tokens,
    get_prompt_version,
)
from .router import model_router

logger = logging.getLogger(__name__)

# Configurable limits, timeouts, and bounded retries
try:
    _raw_retries = int(os.getenv("MAX_AI_RETRIES", str(getattr(Config, "MAX_AI_RETRIES", 2))))
except ValueError:
    _raw_retries = 2
MAX_AI_RETRIES = max(0, min(5, _raw_retries))
RETRY_BASE_DELAY = 1.0  # seconds

try:
    GEMINI_TIMEOUT_MS = max(1000, int(os.getenv("GEMINI_TIMEOUT_MS", "30000")))
except ValueError:
    GEMINI_TIMEOUT_MS = 30000

try:
    OLLAMA_TIMEOUT_SECONDS = max(1.0, float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "30.0")))
except ValueError:
    OLLAMA_TIMEOUT_SECONDS = 30.0


@dataclass
class TokenUsage:
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    input_cost: float = 0.0
    output_cost: float = 0.0
    estimated_cost: float = 0.0
    pricing_version: str = "google_gemini_2026_01"
    pricing_effective_date: str = "2026-01-01"
    input_price_per_million: float = 0.10
    output_price_per_million: float = 0.40


@dataclass
class AIResult:
    data: Any
    usage: TokenUsage
    latency_ms: int
    provider_latency_ms: int
    retry_delay_ms: int
    retry_count: int
    model_used: str
    prompt_version: str = "v1"
    provider: str = "gemini"
    status: str = "success"
    cache_hit: bool = False
    validation_failed: bool = False
    truncation_detected: bool = False


class GeminiService:
    def __init__(self):
        self.provider = os.getenv("AI_PROVIDER", "gemini").strip().lower() or "gemini"
        self.gemini_key = os.getenv("GEMINI_API_KEY")
        self.gemini_client: Optional[genai.Client] = None
        self.allow_ollama_fallback = os.getenv(
            "OLLAMA_FALLBACK_ENABLED",
            "false" if Config.is_production() else "true",
        ).strip().lower() in ("true", "1", "yes")

        if self.gemini_key and genai is not None:
            try:
                client_kwargs = {"api_key": self.gemini_key}
                if genai_types and hasattr(genai_types, "HttpOptions"):
                    http_opts_kwargs = {"timeout": GEMINI_TIMEOUT_MS}
                    if hasattr(genai_types, "HttpRetryOptions"):
                        http_opts_kwargs["retry_options"] = genai_types.HttpRetryOptions(attempts=1)
                    client_kwargs["http_options"] = genai_types.HttpOptions(**http_opts_kwargs)
                self.gemini_client = genai.Client(**client_kwargs)
            except Exception as e:
                logger.warning("Failed to initialize Gemini Client (%s)", type(e).__name__)

        self.ollama_client = ollama.Client(host=Config.OLLAMA_HOST, timeout=OLLAMA_TIMEOUT_SECONDS) if ollama else None
        self.ollama_model = Config.OLLAMA_MODEL

    def _clean_json_response(self, content: str) -> Tuple[Any, bool]:
        """
        Strips markdown wrappers first, checks truncation on JSON body, and parses JSON.
        Returns tuple of (parsed_json, truncation_detected).
        """
        if not content or not isinstance(content, str):
            return None, False
        clean = content.strip()
        if "```json" in clean:
            clean = clean.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in clean:
            clean = clean.split("```", 1)[1].split("```", 1)[0].strip()

        truncation = not clean.endswith(("}", "]"))
        try:
            first_brace = clean.find("{")
            first_bracket = clean.find("[")
            last_brace = clean.rfind("}")
            last_bracket = clean.rfind("]")

            if first_brace != -1 and (first_bracket == -1 or first_brace < first_bracket):
                if last_brace == -1 or last_brace < first_brace:
                    return None, True
                json_str = clean[first_brace:last_brace + 1]
                return json.loads(json_str), truncation
            if first_bracket != -1:
                if last_bracket == -1 or last_bracket < first_bracket:
                    return None, True
                json_str = clean[first_bracket:last_bracket + 1]
                return json.loads(json_str), truncation

            return json.loads(clean), truncation
        except Exception:
            logger.warning("JSON extract failed for AI response (len=%d)", len(clean))
            return None, truncation

    def execute_structured_request(
        self,
        prompt: str,
        request_type: str,
        validator: Callable[[Any], Any],
        model: Optional[str] = None,
        complexity: Optional[str] = None,
        system_instruction: Optional[str] = None,
    ) -> AIResult:
        """
        Executes an AI request with request-specific token ceilings,
        model routing, pricing metadata capture, latency breakdown,
        bounded retries, and strict schema validation.
        """
        selected_model = model or model_router.select_model(request_type, complexity=complexity)
        max_tokens = get_max_output_tokens(request_type)
        prompt_ver = get_prompt_version(request_type)
        retries = 0
        total_retry_delay_ms = 0
        validation_failed_flag = False
        truncation_flag = False
        actual_model = selected_model
        active_provider = self.provider
        start_time = time.perf_counter()

        while retries <= MAX_AI_RETRIES:
            try:
                logger.info(
                    "AI request started: type=%s provider=%s model=%s max_output_tokens=%d ver=%s attempt=%d",
                    request_type, active_provider, selected_model, max_tokens, prompt_ver, retries + 1,
                )
                t_prov_start = time.perf_counter()
                raw_text, token_usage, actual_model, active_provider = self._call_provider(
                    prompt=prompt,
                    model=selected_model,
                    max_output_tokens=max_tokens,
                    system_instruction=system_instruction,
                )
                prov_latency_ms = int((time.perf_counter() - t_prov_start) * 1000)

                if raw_text is None or (isinstance(raw_text, str) and not raw_text.strip()):
                    validation_failed_flag = True
                    raise AIValidationError(
                        f"Empty or blocked AI response for {request_type}",
                        retryable=False,
                        retry_count=retries,
                        retry_delay_ms=total_retry_delay_ms,
                        model_used=actual_model,
                        provider=active_provider,
                        validation_failed=True,
                    )

                parsed_json, truncation_detected = self._clean_json_response(raw_text)
                truncation_flag = truncation_flag or truncation_detected
                if parsed_json is None:
                    validation_failed_flag = True
                    if truncation_detected:
                        logger.warning("Output truncated for %s at %d chars", request_type, len(raw_text))
                    raise AIValidationError(
                        f"Could not parse valid JSON from AI response for {request_type}",
                        retry_count=retries,
                        retry_delay_ms=total_retry_delay_ms,
                        model_used=actual_model,
                        provider=active_provider,
                        validation_failed=True,
                        truncation_detected=truncation_detected,
                    )

                validated_data = validator(parsed_json)

                latency_ms = int((time.perf_counter() - start_time) * 1000)
                logger.info(
                    "AI request completed: type=%s provider=%s tokens=%s cost=$%.6f latency=%dms retries=%d",
                    request_type, active_provider, token_usage.total_tokens, token_usage.estimated_cost, latency_ms, retries,
                )

                return AIResult(
                    data=validated_data,
                    usage=token_usage,
                    latency_ms=latency_ms,
                    provider_latency_ms=prov_latency_ms,
                    retry_delay_ms=total_retry_delay_ms,
                    retry_count=retries,
                    model_used=actual_model,
                    prompt_version=prompt_ver,
                    provider=active_provider,
                    status="success",
                    cache_hit=False,
                    validation_failed=validation_failed_flag,
                    truncation_detected=truncation_detected,
                )

            except (AITimeoutError, AIRateLimitError) as err:
                retries += 1
                if retries > MAX_AI_RETRIES:
                    logger.error("AI request failed after %d attempts (%s)", retries, type(err).__name__)
                    raise AIServiceError(
                        f"AI service failed for {request_type} ({type(err).__name__})",
                        is_transient=True,
                        retry_count=retries - 1,
                        retry_delay_ms=total_retry_delay_ms,
                        model_used=actual_model,
                        provider=active_provider,
                        validation_failed=validation_failed_flag,
                        truncation_detected=truncation_flag,
                    ) from err
                delay = RETRY_BASE_DELAY * (2 ** (retries - 1))
                total_retry_delay_ms += int(delay * 1000)
                logger.warning("Transient AI failure (%s). Retrying in %.1fs...", type(err).__name__, delay)
                time.sleep(delay)

            except AIProviderUnavailableError as prov_err:
                logger.warning("AI provider unavailable (%s)", type(prov_err).__name__)
                raise AIServiceError(
                    f"AI provider unavailable for {request_type}",
                    is_transient=False,
                    retry_count=retries,
                    retry_delay_ms=total_retry_delay_ms,
                    model_used=actual_model,
                    provider=active_provider,
                    validation_failed=validation_failed_flag,
                    truncation_detected=truncation_flag,
                ) from prov_err

            except AIValidationError as val_err:
                validation_failed_flag = True
                if not getattr(val_err, "retryable", True):
                    logger.error("Non-retryable AI validation error (%s)", type(val_err).__name__)
                    val_err.retry_count = retries
                    val_err.retry_delay_ms = total_retry_delay_ms
                    val_err.model_used = actual_model
                    val_err.provider = active_provider
                    raise val_err
                retries += 1
                if retries > MAX_AI_RETRIES:
                    logger.error("AI schema validation failed after %d attempts", retries)
                    val_err.retry_count = retries - 1
                    val_err.retry_delay_ms = total_retry_delay_ms
                    val_err.model_used = actual_model
                    val_err.provider = active_provider
                    raise val_err
                total_retry_delay_ms += 1000
                logger.warning("AI output schema invalid (%s), retrying...", type(val_err).__name__)
                time.sleep(1.0)

            except Exception as e:
                logger.error("Non-transient AI exception (%s)", type(e).__name__)
                raise AIServiceError(
                    f"AI processing failed for {request_type} ({type(e).__name__})",
                    is_transient=False,
                    retry_count=retries,
                    retry_delay_ms=total_retry_delay_ms,
                    model_used=actual_model,
                    provider=active_provider,
                    validation_failed=validation_failed_flag,
                    truncation_detected=truncation_flag,
                ) from e

        raise AIServiceError(
            f"Max retries exceeded for {request_type}",
            is_transient=True,
            retry_count=retries,
            retry_delay_ms=total_retry_delay_ms,
            model_used=actual_model,
            provider=active_provider,
        )

    def _call_gemini(
        self,
        prompt: str,
        model: str,
        max_output_tokens: int = 512,
        system_instruction: Optional[str] = None,
    ) -> Tuple[str, TokenUsage, str, str]:
        config_kwargs = {}
        if genai_types and hasattr(genai_types, "GenerateContentConfig"):
            cfg_fields = {
                "max_output_tokens": max_output_tokens,
                "temperature": 0.2,
                "response_mime_type": "application/json",
            }
            if system_instruction:
                cfg_fields["system_instruction"] = system_instruction
            config_kwargs["config"] = genai_types.GenerateContentConfig(**cfg_fields)
        contents = prompt if (system_instruction and config_kwargs) else (
            f"{system_instruction}\n\n{prompt}" if system_instruction else prompt
        )

        response = self.gemini_client.models.generate_content(
            model=model,
            contents=contents,
            **config_kwargs,
        )

        pricing_meta = get_model_pricing_metadata(model)
        usage = TokenUsage(
            pricing_version=pricing_meta.get("pricing_version", "google_gemini_2026_01"),
            pricing_effective_date=pricing_meta.get("effective_date", "2026-01-01"),
            input_price_per_million=float(pricing_meta.get("input_per_million", 0.10)),
            output_price_per_million=float(pricing_meta.get("output_per_million", 0.40)),
        )
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            meta = response.usage_metadata
            usage.input_tokens = getattr(meta, "prompt_token_count", None)
            usage.output_tokens = getattr(meta, "candidates_token_count", None)
            usage.total_tokens = getattr(meta, "total_token_count", None)

        in_cost, out_cost, tot_cost = calculate_token_cost(
            model_name=model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            custom_pricing=pricing_meta,
        )
        usage.input_cost = in_cost
        usage.output_cost = out_cost
        usage.estimated_cost = tot_cost
        return getattr(response, "text", None), usage, model, "gemini"

    def _call_provider(
        self,
        prompt: str,
        model: str,
        max_output_tokens: int = 512,
        system_instruction: Optional[str] = None,
    ) -> Tuple[str, TokenUsage, str, str]:
        """Routes AI calls according to configured AI_PROVIDER with controlled fallback."""
        if self.provider == "ollama":
            return self._call_ollama_fallback(prompt, max_output_tokens, system_instruction)

        if self.gemini_client:
            try:
                return self._call_gemini(prompt, model, max_output_tokens, system_instruction)
            except Exception as e:
                err_msg = str(e).lower()
                if "429" in err_msg or "quota" in err_msg or "rate limit" in err_msg:
                    raise AIRateLimitError(f"Gemini rate limit ({type(e).__name__})", model_used=model, provider="gemini") from e
                if "timeout" in err_msg or "timed out" in err_msg or "deadline_exceeded" in err_msg or "504" in err_msg:
                    raise AITimeoutError(f"Gemini timeout ({type(e).__name__})", model_used=model, provider="gemini") from e
                if not self.allow_ollama_fallback:
                    raise AIProviderUnavailableError(
                        f"Gemini provider failed ({type(e).__name__})",
                        model_used=model,
                        provider="gemini",
                    ) from e
                logger.warning("Gemini failed (%s). Attempting configured Ollama fallback.", type(e).__name__)
        elif not self.allow_ollama_fallback:
            raise AIProviderUnavailableError("Gemini client is not configured.", model_used=model, provider="gemini")

        return self._call_ollama_fallback(prompt, max_output_tokens, system_instruction)

    def _call_ollama_fallback(
        self,
        prompt: str,
        max_output_tokens: int = 512,
        system_instruction: Optional[str] = None,
    ) -> Tuple[str, TokenUsage, str, str]:
        """Calls Ollama or raises AIProviderUnavailableError if offline."""
        if self.ollama_client:
            try:
                messages = []
                if system_instruction:
                    messages.append({"role": "system", "content": system_instruction})
                messages.append({"role": "user", "content": prompt + "\n\nIMPORTANT: Return ONLY valid JSON."})

                res = self.ollama_client.chat(
                    model=self.ollama_model,
                    messages=messages,
                    options={
                        "temperature": 0.2,
                        "num_predict": max_output_tokens,
                        "num_ctx": max(1024, max_output_tokens * 2),
                    },
                )
                raw_text = res["message"]["content"]
                in_tok = res.get("prompt_eval_count")
                out_tok = res.get("eval_count")
                tot_tok = None if (in_tok is None and out_tok is None) else ((in_tok or 0) + (out_tok or 0))

                pricing_meta = get_model_pricing_metadata("ollama")
                in_cost, out_cost, tot_cost = calculate_token_cost(
                    model_name="ollama",
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    custom_pricing=pricing_meta,
                )

                usage = TokenUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=tot_tok,
                    input_cost=in_cost,
                    output_cost=out_cost,
                    estimated_cost=tot_cost,
                    pricing_version=pricing_meta.get("pricing_version", "ollama_local_v1"),
                    pricing_effective_date=pricing_meta.get("effective_date", "2026-01-01"),
                    input_price_per_million=0.0,
                    output_price_per_million=0.0,
                )
                return raw_text, usage, f"ollama/{self.ollama_model}", "ollama"
            except Exception as e:
                logger.warning("Ollama connection failed (%s)", type(e).__name__)

        raise AIProviderUnavailableError("No active AI provider (Gemini or Ollama) reachable.")

    def stream_response(self, prompt: str, system_instruction: Optional[str] = None) -> Generator[str, None, None]:
        """Streams AI responses in real-time for live WebSocket interview sessions. Raises on failure."""
        if self.provider != "ollama" and self.gemini_client:
            try:
                cfg = None
                if genai_types and hasattr(genai_types, "GenerateContentConfig") and system_instruction:
                    cfg = genai_types.GenerateContentConfig(system_instruction=system_instruction)
                contents = prompt if cfg else (f"{system_instruction}\n\n{prompt}" if system_instruction else prompt)
                kwargs = {"model": model_router.select_model("ANSWER_EVALUATION"), "contents": contents}
                if cfg:
                    kwargs["config"] = cfg
                response_stream = self.gemini_client.models.generate_content_stream(**kwargs)
                for chunk in response_stream:
                    if getattr(chunk, "text", None):
                        yield chunk.text
                return
            except Exception as e:
                logger.warning("Gemini streaming failed (%s).", type(e).__name__)
                if not self.allow_ollama_fallback:
                    raise AIProviderUnavailableError("Gemini streaming unavailable.") from e

        if self.ollama_client:
            try:
                messages = []
                if system_instruction:
                    messages.append({"role": "system", "content": system_instruction})
                messages.append({"role": "user", "content": prompt})

                stream = self.ollama_client.chat(
                    model=self.ollama_model,
                    messages=messages,
                    stream=True,
                )
                for chunk in stream:
                    yield chunk["message"]["content"]
                return
            except Exception as e:
                logger.error("Ollama streaming error (%s)", type(e).__name__)
                raise AIProviderUnavailableError("Ollama streaming unavailable.") from e

        raise AIProviderUnavailableError("No active AI streaming provider reachable.")


# Central singleton instance
gemini_service = GeminiService()
