"""
backend/services/ai/exceptions.py
=================================
Custom exception hierarchy for AI operations in PrepAI.
"""

from typing import Optional


class AIServiceError(Exception):
    """Base exception for all AI service errors."""
    def __init__(
        self,
        message: str,
        is_transient: bool = False,
        retry_count: int = 0,
        retry_delay_ms: int = 0,
        model_used: Optional[str] = None,
        provider: Optional[str] = None,
        validation_failed: bool = False,
        truncation_detected: bool = False,
    ):
        super().__init__(message)
        self.is_transient = is_transient
        self.retry_count = retry_count
        self.retry_delay_ms = retry_delay_ms
        self.model_used = model_used
        self.provider = provider
        self.validation_failed = validation_failed
        self.truncation_detected = truncation_detected


class AITimeoutError(AIServiceError):
    """Raised when an AI provider times out."""
    def __init__(self, message: str = "AI request timed out", **kwargs):
        kwargs.pop("is_transient", None)
        super().__init__(message, is_transient=True, **kwargs)


class AIRateLimitError(AIServiceError):
    """Raised when an AI provider throttles or returns 429 rate limit."""
    def __init__(self, message: str = "AI rate limit exceeded", **kwargs):
        kwargs.pop("is_transient", None)
        super().__init__(message, is_transient=True, **kwargs)


class AIValidationError(AIServiceError):
    """Raised when AI output fails schema validation."""
    def __init__(self, message: str = "AI response failed schema validation", retryable: bool = True, **kwargs):
        kwargs.pop("is_transient", None)
        kwargs.setdefault("validation_failed", True)
        super().__init__(message, is_transient=False, **kwargs)
        self.retryable = retryable


class AIProviderUnavailableError(AIServiceError):
    """Raised when no AI provider (Gemini or Ollama) is reachable."""
    def __init__(self, message: str = "No AI provider available", **kwargs):
        kwargs.pop("is_transient", None)
        super().__init__(message, is_transient=True, **kwargs)
