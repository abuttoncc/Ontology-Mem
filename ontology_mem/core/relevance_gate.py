"""Relevance Gate — the routing step before storage.

Answers exactly one question per candidate:

    Where should this go?
    ontology | fact | evidence | memory | needs_review | discard

This is *not* the conflict detector. The gate asks "is this even
ontology-shaped"; the detector (run only on the ``ontology`` route)
asks "does this conflict with what's already canonical".

## Design

A deterministic floor under an LLM ceiling:

1. ``deterministic_route`` runs eight rules in priority order. Empty
   candidate → discard. Out-of-domain lexicon hit → discard. Quote
   shape → evidence. Period + numeric value → fact. Preference verb →
   memory. Metric vocab without a period → ontology. Methodology /
   architecture marker → memory. Anything left → ``needs_review`` at
   low confidence.

2. ``route_candidate`` wraps the deterministic call and optionally
   escalates anything below the deterministic floor (0.5) to an
   ``LLMFallback`` if one is provided. The fallback is a Protocol,
   not a concrete model wiring; the consumer plugs in their own
   router model.

## Why deterministic-first?

Two pieces of published evidence:

* KGValidator (arxiv 2404.15923) — LLMs systematically over-accept
  candidate triples when used as the sole judge.
* Self-Preference Bias (NeurIPS 2024 — arxiv 2410.21819) — LLM
  judges favor outputs in their own style with an 8–15pp gap.

So the rule set absorbs the obvious cases at zero cost, and the LLM
only sees what no rule could classify. Every LLM-routed candidate is
tagged ``decided_by="llm"`` so downstream audit can weight it.

## origin_role rule

``OriginRole.AGENT`` candidates get downgraded one notch: anything
the deterministic rules would have routed to ``memory`` or ``fact``
goes to ``needs_review`` instead. This is the README's headline
differentiator. Rationale: agent-coined paraphrase is recursive use
of model output as evidence (Shumailov et al., Nature 2024) and
shouldn't auto-promote without a human in the loop.
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable

from ..models import (
    Candidate,
    CandidateKind,
    OriginRole,
    Route,
    RouteVerdict,
)


# ── Lexicon (toy, deliberately small) ────────────────────────────────
#
# Recipes extend this via ``RelevanceGate(extra_lexicon=...)`` rather
# than monkey-patching the module. The defaults stay small enough to
# be obvious, easy to test, and free of any domain catalogue.


_PERIOD_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"\b\d{4}\s*(?:Q[1-4]|H[12])\b", re.IGNORECASE),
    re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b"),
    re.compile(r"\b\d{4}/\d{1,2}(?:/\d{1,2})?\b"),
    re.compile(r"\b(?:fy|FY)\s*\d{2,4}\b"),
    re.compile(r"\b(?:yesterday|today|last\s+(?:week|month|quarter|year))\b", re.IGNORECASE),
)

_NUMERIC_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|‰|bps?|pct)\b", re.IGNORECASE),
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:USD|EUR|GBP|JPY|RMB|CNY)\b", re.IGNORECASE),
    re.compile(r"\b\d{4,}\b"),  # bare 4+ digit number — count or magnitude
)

# A small generic metric vocabulary. Domain recipes override / extend.
_METRIC_TERMS: frozenset[str] = frozenset({
    "revenue", "profit", "margin", "ebitda", "roe", "roa", "eps",
    "pe", "pb", "ps", "cash flow", "net income", "gross profit",
})

_PREFERENCE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"\b(?:i (?:prefer|like|want|need|expect))\b", re.IGNORECASE),
    re.compile(r"\b(?:user (?:prefers?|wants?|expects?))\b", re.IGNORECASE),
    re.compile(r"\b(?:always|never|by default)\b", re.IGNORECASE),
    re.compile(r"\b(?:in this project|on this team)\b", re.IGNORECASE),
)

_METHODOLOGY_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"\b(?:methodology|pattern|framework|architecture)\b", re.IGNORECASE),
    re.compile(r"\b(?:two[- ]loop|control[- ]?loop|pipeline)\b", re.IGNORECASE),
)

_QUOTE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r'^["“”「『].{20,}["“”」』]$'),
    re.compile(r"\b(?:quoted|citation|per (?:report|filing|press release))\b", re.IGNORECASE),
)

# Out-of-domain noise. Intentionally toy — real recipes extend this.
_OUT_OF_DOMAIN_TERMS: frozenset[str] = frozenset({
    "weather forecast", "horoscope", "fish species",
})


# ── LLM fallback Protocol ─────────────────────────────────────────────


@runtime_checkable
class LLMFallback(Protocol):
    """Pluggable residual router for low-confidence cases.

    Implementations call a small router model with a tight prompt. The
    consumer owns vendor wiring; Ontology-Mem only knows the contract.
    """

    def route(self, candidate: Candidate) -> RouteVerdict:
        """Return a verdict for the candidate.

        Implementations MUST return ``decided_by="llm"`` on success and
        fall back to ``needs_review`` on any failure.
        """
        ...


# ── Confidence policy ─────────────────────────────────────────────────


# Anything below this from the deterministic step is eligible for LLM
# escalation. Tuned conservatively — the "no signal" return is 0.3.
DETERMINISTIC_CONFIDENCE_FLOOR = 0.5


# ── Implementation ────────────────────────────────────────────────────


class RelevanceGate:
    """Bundle of the lexicon plus the eight-rule fast path.

    Stateless apart from configuration. Reuse one instance across
    requests; or construct ad-hoc with custom lexicon for a recipe.
    """

    def __init__(
        self,
        *,
        period_patterns: tuple[re.Pattern, ...] = _PERIOD_PATTERNS,
        numeric_patterns: tuple[re.Pattern, ...] = _NUMERIC_PATTERNS,
        metric_terms: frozenset[str] = _METRIC_TERMS,
        preference_patterns: tuple[re.Pattern, ...] = _PREFERENCE_PATTERNS,
        methodology_patterns: tuple[re.Pattern, ...] = _METHODOLOGY_PATTERNS,
        quote_patterns: tuple[re.Pattern, ...] = _QUOTE_PATTERNS,
        out_of_domain_terms: frozenset[str] = _OUT_OF_DOMAIN_TERMS,
        confidence_floor: float = DETERMINISTIC_CONFIDENCE_FLOOR,
    ) -> None:
        self._period_patterns = period_patterns
        self._numeric_patterns = numeric_patterns
        self._metric_terms = metric_terms
        self._preference_patterns = preference_patterns
        self._methodology_patterns = methodology_patterns
        self._quote_patterns = quote_patterns
        self._out_of_domain_terms = out_of_domain_terms
        self._confidence_floor = confidence_floor

    # ── Predicates ────────────────────────────────────────────────────

    def _has_period_and_number(self, text: str) -> bool:
        has_period = any(p.search(text) for p in self._period_patterns)
        has_number = any(n.search(text) for n in self._numeric_patterns)
        return has_period and has_number

    def _has_metric_term(self, text: str) -> bool:
        t_low = text.lower()
        return any(term.lower() in t_low for term in self._metric_terms)

    def _has_preference_marker(self, text: str) -> bool:
        return any(p.search(text) for p in self._preference_patterns)

    def _has_methodology_marker(self, text: str) -> bool:
        return any(p.search(text) for p in self._methodology_patterns)

    def _looks_like_quote(self, text: str) -> bool:
        return any(p.search(text) for p in self._quote_patterns)

    def _is_out_of_domain(self, text: str) -> bool:
        t_low = text.lower()
        return any(term.lower() in t_low for term in self._out_of_domain_terms)

    # ── Public API ────────────────────────────────────────────────────

    def deterministic_route(self, candidate: Candidate) -> RouteVerdict:
        """Eight-rule fast path. Returns a verdict in microseconds."""
        text = candidate.surface_text
        if not text:
            return RouteVerdict(
                route=Route.DISCARD,
                confidence=1.0,
                reasons=["empty_candidate"],
            )

        if self._is_out_of_domain(text):
            return RouteVerdict(
                route=Route.DISCARD,
                confidence=0.85,
                reasons=["out_of_domain_lexicon_hit"],
            )

        if self._looks_like_quote(text):
            return RouteVerdict(
                route=Route.EVIDENCE,
                confidence=0.8,
                reasons=["raw_quote_or_citation_shape"],
            )

        if self._has_period_and_number(text):
            return RouteVerdict(
                route=Route.FACT,
                confidence=0.85,
                reasons=["period_marker_and_numeric_value"],
            )

        if self._has_preference_marker(text):
            return RouteVerdict(
                route=Route.MEMORY,
                confidence=0.75,
                reasons=["preference_verb_hit"],
            )

        if self._has_metric_term(text):
            if candidate.kind in {
                CandidateKind.CONCEPT,
                CandidateKind.METRIC,
                CandidateKind.CLAIM,
                CandidateKind.UNKNOWN,
            }:
                return RouteVerdict(
                    route=Route.ONTOLOGY,
                    confidence=0.7,
                    reasons=["metric_lexicon_hit_without_period_number"],
                )

        if self._has_methodology_marker(text):
            return RouteVerdict(
                route=Route.MEMORY,
                confidence=0.65,
                reasons=["methodology_or_architecture_marker"],
            )

        return RouteVerdict(
            route=Route.NEEDS_REVIEW,
            confidence=0.3,
            reasons=["no_deterministic_signal"],
        )

    def route(
        self,
        candidate: Candidate,
        *,
        llm_fallback: LLMFallback | None = None,
    ) -> RouteVerdict:
        """Deterministic-first routing with optional LLM escalation.

        Applies the ``origin_role`` downgrade after the route lands.
        See module docstring.
        """
        verdict = self.deterministic_route(candidate)

        if verdict.confidence < self._confidence_floor and llm_fallback is not None:
            llm_verdict = llm_fallback.route(candidate)
            verdict = RouteVerdict(
                route=llm_verdict.route,
                confidence=llm_verdict.confidence,
                reasons=verdict.reasons + ["-> llm_fallback"] + llm_verdict.reasons,
                decided_by="llm_assisted",
            )

        verdict = self._apply_origin_role_policy(candidate, verdict)
        return verdict

    # ── Policy ────────────────────────────────────────────────────────

    @staticmethod
    def _apply_origin_role_policy(
        candidate: Candidate,
        verdict: RouteVerdict,
    ) -> RouteVerdict:
        """Agent-coined candidates do not auto-route to memory or fact.

        These routes are "boring enough to auto-store" only when a
        human (or a deterministic extractor of a structured source)
        produced them. For agent paraphrase, force a human review.
        """
        if candidate.origin_role != OriginRole.AGENT:
            return verdict
        if verdict.route in {Route.MEMORY, Route.FACT}:
            return RouteVerdict(
                route=Route.NEEDS_REVIEW,
                confidence=min(0.4, verdict.confidence),
                reasons=verdict.reasons
                + [f"origin_role=agent_blocked_auto_route_to_{verdict.route.value}"],
                decided_by=verdict.decided_by,
            )
        return verdict


# Module-level default — for one-off scripts that don't want to import
# the class. Recipes / production callers should construct their own.
default_gate = RelevanceGate()


def route_candidate(
    candidate: Candidate,
    *,
    llm_fallback: LLMFallback | None = None,
) -> RouteVerdict:
    """Convenience wrapper around :class:`RelevanceGate.route`."""
    return default_gate.route(candidate, llm_fallback=llm_fallback)


__all__ = [
    "DETERMINISTIC_CONFIDENCE_FLOOR",
    "LLMFallback",
    "RelevanceGate",
    "default_gate",
    "route_candidate",
]
