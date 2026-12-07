"""Thin LLM interface so the rest of the code never touches the SDK, and tests use a fake model."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """The model call failed or returned nothing usable (auth, refusal, truncated output...)."""


@dataclass
class LLMResult(Generic[T]):
    parsed: T
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    request_id: str | None = None


class LLM(Protocol):
    model: str

    def parse(self, system: str, user: str, schema: type[T]) -> LLMResult[T]: ...


class AnthropicLLM:
    """Claude via the official SDK, returning a validated pydantic object (structured outputs)."""

    def __init__(self, api_key: str, model: str, max_tokens: int = 4000, effort: str | None = None,
                 fallbacks: bool = False, timeout: float = 900.0):
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        # Server-side refusal fallback: if the model declines, the API re-runs the request on a fallback model
        # in the same call. The model that actually answered is reported in LLMResult.model.
        self.fallbacks = fallbacks

    def parse(self, system: str, user: str, schema: type[T]) -> LLMResult[T]:
        a = self._anthropic
        kw: dict = dict(model=self.model, max_tokens=self.max_tokens, system=system,
                        messages=[{"role": "user", "content": user}], output_format=schema)
        if self.effort:
            kw["output_config"] = {"effort": self.effort}
        try:
            if self.fallbacks:
                resp = self._client.beta.messages.parse(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
            else:
                resp = self._client.messages.parse(**kw)
        except a.AuthenticationError as exc:
            raise LLMError("Anthropic rejected the API key (check ANTHROPIC_API_KEY in .env)") from exc
        except a.PermissionDeniedError as exc:
            raise LLMError("This API key lacks permission for the model; check billing and model access") from exc
        except a.NotFoundError as exc:
            raise LLMError(f"Model {self.model!r} not found") from exc
        except a.RateLimitError as exc:
            raise LLMError("Rate limited by Anthropic; retry shortly") from exc
        except a.APIConnectionError as exc:
            raise LLMError(f"Network error reaching Anthropic: {exc}") from exc
        except a.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        if resp.stop_reason == "refusal":
            raise LLMError("The model declined this request (safety refusal)")
        if resp.stop_reason == "max_tokens":
            raise LLMError("The model's answer was cut off (max_tokens); raise llm.max_tokens")
        if resp.parsed_output is None:
            raise LLMError("The model returned no structured output")
        return LLMResult(parsed=resp.parsed_output, model=resp.model or self.model,
                         input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                         request_id=getattr(resp, "_request_id", None))
