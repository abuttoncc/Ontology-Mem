"""DeepSeek (or any Anthropic-compatible endpoint) LLM fallback adapter.

DeepSeek exposes an Anthropic-compatible endpoint that speaks the
Messages API. This adapter wraps the official ``anthropic`` SDK
pointed at that endpoint, so the same code path also works against
official Anthropic, Bedrock, Vertex, or any compatible proxy by
swapping the ``base_url``.

Implements :class:`ontology_mem.core.relevance_gate.LLMFallback`.

Usage::

    from ontology_mem import Pipeline
    from ontology_mem.providers.deepseek import DeepSeekFallback

    fallback = DeepSeekFallback()         # reads env: ANTHROPIC_BASE_URL,
                                          # ANTHROPIC_API_KEY (or DEEPSEEK_*)
    pipe = Pipeline(llm_fallback=fallback)

The fallback fires only when the deterministic gate returns
confidence < floor (default 0.5). For most candidates the rules
win and DeepSeek is never called.

Requires ``anthropic>=0.30`` (install with
``pip install ontology-mem[anthropic-compatible]`` once that extra is
declared in pyproject).
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from ..core.relevance_gate import LLMFallback
from ..models import Candidate, Route, RouteVerdict

logger = logging.getLogger("ontology_mem.deepseek")


_SYSTEM_PROMPT = """\
You classify a single candidate piece of knowledge into ONE storage route.
Return JSON only, no prose.

Routes:
  ontology       — stable concept, entity type, metric definition, or
                   methodology that should outlive the conversation.
  fact           — time-bound observation with a specific period and a
                   numeric/scalar value (e.g. "ACME 2026Q1 revenue 1502").
  evidence       — raw source text, file chunk, citation; supports
                   facts but is not itself a claim.
  memory         — user preference, project convention, or methodology
                   note ("user wants terse responses").
  needs_review   — uncertain; a human should decide.
  discard        — out-of-domain trivia, casual chat, transient noise.

Output exactly one JSON object, no markdown fences:
  {"route": "<one of the 6 above>", "confidence": <0.0..1.0>, "reasons": ["<short reason>"]}
"""

_VALID_ROUTES: frozenset[str] = frozenset(
    {"ontology", "fact", "evidence", "memory", "needs_review", "discard"},
)


def _resolve_credentials(
    api_key: str | None,
    base_url: str | None,
    model: str | None,
) -> tuple[str, str, str]:
    """Pick API key / base_url / model from constructor args then env.

    Honours both the ``ANTHROPIC_*`` and ``DEEPSEEK_*`` env-var families
    so users can point the same adapter at either provider without
    code changes.
    """
    # Try several common spellings. dotenv preserves case, so we
    # check the Anthropic-canonical names, the DeepSeek-canonical
    # names, and a few looser case variants.
    def _first_env(*names: str) -> str | None:
        for n in names:
            v = os.environ.get(n)
            if v:
                return v
        return None

    resolved_key = api_key or _first_env(
        "ANTHROPIC_API_KEY",
        "DEEPSEEK_API_KEY",
        "Deepseek_Key",
        "DEEPSEEK_KEY",
    )
    if not resolved_key:
        raise ValueError(
            "No API key found. Set ANTHROPIC_API_KEY or DEEPSEEK_API_KEY, "
            "or pass api_key= to the constructor.",
        )
    resolved_base_url = base_url or _first_env(
        "ANTHROPIC_BASE_URL",
        "DEEPSEEK_BASE_URL",
        "Base_Url",
        "BASE_URL",
    ) or "https://api.deepseek.com/anthropic"
    resolved_model = model or _first_env(
        "ANTHROPIC_MODEL",
        "DEEPSEEK_MODEL",
        "Model",
        "MODEL",
    ) or "deepseek-v4-flash"
    return resolved_key, resolved_base_url, resolved_model


class DeepSeekFallback(LLMFallback):
    """Residual LLM router backed by an Anthropic Messages-compatible endpoint.

    Defaults to DeepSeek's compatible endpoint, but works against any
    provider that speaks the Messages API (official Anthropic, Bedrock,
    Vertex, LiteLLM, etc.) by swapping ``base_url`` + ``model``.

    Any call failure falls back to ``needs_review`` so the pipeline
    keeps moving.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        # Higher default than the no-thinking case — DeepSeek thinking
        # eats output budget; 200 was fine pre-thinking but cuts the
        # JSON response off when thinking is on.
        max_tokens: int = 800,
        request_timeout: float = 30.0,
        disable_thinking: bool = False,
    ) -> None:
        try:
            from anthropic import Anthropic
        except ImportError as e:
            raise ImportError(
                "DeepSeekFallback requires `anthropic>=0.30`. "
                "Install with `pip install anthropic`.",
            ) from e

        resolved_key, resolved_base_url, resolved_model = _resolve_credentials(
            api_key, base_url, model,
        )
        self._model = resolved_model
        self._max_tokens = max_tokens
        self._disable_thinking = disable_thinking
        self._client = Anthropic(
            api_key=resolved_key,
            base_url=resolved_base_url,
            timeout=request_timeout,
        )

    # ── LLMFallback contract ──────────────────────────────────────────

    def route(self, candidate: Candidate) -> RouteVerdict:
        user_prompt = self._build_prompt(candidate)
        request_kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": _SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        if self._disable_thinking:
            # Both the typed param (Anthropic SDK) and the extra_body
            # path (older proxies) — whichever the endpoint honours.
            request_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        try:
            response: Any = self._client.messages.create(**request_kwargs)
            raw_text = _extract_text(response).strip()
            data = _parse_json_or_fail(raw_text)
        except json.JSONDecodeError as e:
            logger.warning("provider returned non-JSON: %s", e)
            return _failure_verdict(f"json_decode_error: {e}")
        except Exception as e:  # network / auth / provider errors
            logger.warning("provider call failed: %s", e)
            return _failure_verdict(f"provider_error: {type(e).__name__}")

        route_value = str(data.get("route") or "needs_review").lower()
        if route_value not in _VALID_ROUTES:
            logger.warning("provider returned unknown route %r", route_value)
            route_value = "needs_review"
        try:
            confidence = float(data.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        reasons = data.get("reasons") or ["llm_inferred"]
        if not isinstance(reasons, list):
            reasons = [str(reasons)]
        reasons = [str(r) for r in reasons][:4]

        return RouteVerdict(
            route=Route(route_value),
            confidence=confidence,
            reasons=reasons,
            decided_by="llm",
        )

    # ── Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _build_prompt(candidate: Candidate) -> str:
        parts = [
            f"kind: {candidate.kind.value}",
            f"origin_role: {candidate.origin_role.value}",
            f"title: {candidate.title}",
            f"content: {(candidate.content or '')[:400]}",
        ]
        if candidate.aliases:
            parts.append(f"aliases: {candidate.aliases[:5]}")
        if candidate.edges:
            parts.append(
                "edges: "
                + ", ".join(f"{e.type}->{e.target}" for e in candidate.edges[:5]),
            )
        return "\n".join(parts)


def _extract_text(response: Any) -> str:
    """Pull the first text block from a Messages API response.

    Anthropic SDK exposes ``response.content`` as a list of typed
    content blocks; for our prompt the first block is text.
    """
    content = getattr(response, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            return text
    return ""


_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE | re.MULTILINE)


def _parse_json_or_fail(raw: str) -> dict:
    """Strip optional markdown fences then parse. Some providers wrap JSON."""
    cleaned = _FENCE_RE.sub("", raw).strip()
    # Some models prefix with prose; grab the first {...} block.
    if not cleaned.startswith("{"):
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if match:
            cleaned = match.group(0)
    return json.loads(cleaned)


def _failure_verdict(reason: str) -> RouteVerdict:
    return RouteVerdict(
        route=Route.NEEDS_REVIEW,
        confidence=0.2,
        reasons=[reason],
        decided_by="llm",
    )


__all__ = ["DeepSeekFallback"]
