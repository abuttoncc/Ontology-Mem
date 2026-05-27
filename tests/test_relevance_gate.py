"""Tests for the deterministic relevance gate.

Every rule path gets at least one positive and (where relevant) one
negative example. The LLM fallback Protocol is covered with a stub.
"""

from __future__ import annotations

import pytest

from ontology_mem import (
    Candidate,
    CandidateKind,
    LLMFallback,
    OriginRole,
    RelevanceGate,
    Route,
    RouteVerdict,
    route_candidate,
)


def _c(**kwargs) -> Candidate:
    kwargs.setdefault("user_id", "u1")
    return Candidate(**kwargs)


class TestDeterministicRules:
    def test_empty_candidate_is_discarded(self) -> None:
        verdict = route_candidate(_c())
        assert verdict.route == Route.DISCARD
        assert "empty_candidate" in verdict.reasons

    def test_out_of_domain_lexicon_hit_is_discarded(self) -> None:
        verdict = route_candidate(_c(title="weather forecast for tomorrow"))
        assert verdict.route == Route.DISCARD
        assert "out_of_domain_lexicon_hit" in verdict.reasons

    def test_quote_shape_routes_to_evidence(self) -> None:
        verdict = route_candidate(_c(
            title='"This is a long quoted passage from the prospectus."',
        ))
        assert verdict.route == Route.EVIDENCE
        assert "raw_quote_or_citation_shape" in verdict.reasons

    def test_citation_marker_routes_to_evidence(self) -> None:
        verdict = route_candidate(_c(
            content="per filing the company reported strong results",
        ))
        assert verdict.route == Route.EVIDENCE

    def test_period_plus_number_routes_to_fact(self) -> None:
        verdict = route_candidate(_c(
            title="ACME 2026Q1 revenue 1502 USD",
        ))
        assert verdict.route == Route.FACT

    def test_preference_marker_routes_to_memory(self) -> None:
        verdict = route_candidate(_c(content="I prefer terse responses"))
        assert verdict.route == Route.MEMORY

    def test_metric_term_no_period_routes_to_ontology(self) -> None:
        verdict = route_candidate(_c(
            title="net income",
            kind=CandidateKind.CONCEPT,
        ))
        assert verdict.route == Route.ONTOLOGY

    def test_metric_with_period_prefers_fact(self) -> None:
        verdict = route_candidate(_c(
            title="net income 2026Q1 500 USD",
            kind=CandidateKind.CONCEPT,
        ))
        assert verdict.route == Route.FACT

    def test_methodology_marker_routes_to_memory(self) -> None:
        verdict = route_candidate(_c(
            content="this team uses a two-loop control pattern",
        ))
        assert verdict.route == Route.MEMORY

    def test_no_signal_routes_to_needs_review_at_low_confidence(self) -> None:
        verdict = route_candidate(_c(title="rrgghhh"))
        assert verdict.route == Route.NEEDS_REVIEW
        assert verdict.confidence < 0.5


class TestOriginRolePolicy:
    """Agent-coined candidates do not auto-route to memory or fact."""

    def test_user_preference_with_user_origin_lands_in_memory(self) -> None:
        verdict = route_candidate(_c(
            content="I prefer terse responses",
            origin_role=OriginRole.USER,
        ))
        assert verdict.route == Route.MEMORY

    def test_agent_origin_blocks_auto_memory_route(self) -> None:
        verdict = route_candidate(_c(
            content="I prefer terse responses",
            origin_role=OriginRole.AGENT,
        ))
        assert verdict.route == Route.NEEDS_REVIEW
        assert any("origin_role=agent_blocked" in r for r in verdict.reasons)

    def test_agent_origin_blocks_auto_fact_route(self) -> None:
        verdict = route_candidate(_c(
            title="ACME 2026Q1 revenue 1502 USD",
            origin_role=OriginRole.AGENT,
        ))
        assert verdict.route == Route.NEEDS_REVIEW

    def test_agent_origin_does_not_block_ontology(self) -> None:
        verdict = route_candidate(_c(
            title="net income",
            kind=CandidateKind.CONCEPT,
            origin_role=OriginRole.AGENT,
        ))
        assert verdict.route == Route.ONTOLOGY


class _StubLLM:
    """Always returns ontology at 0.9 to make the assertion obvious."""

    def route(self, candidate: Candidate) -> RouteVerdict:
        return RouteVerdict(
            route=Route.ONTOLOGY,
            confidence=0.9,
            reasons=["stub_llm_decision"],
            decided_by="llm",
        )


class TestLLMFallback:
    def test_protocol_is_runtime_checkable(self) -> None:
        assert isinstance(_StubLLM(), LLMFallback)

    def test_escalates_when_deterministic_is_low_confidence(self) -> None:
        gate = RelevanceGate()
        verdict = gate.route(_c(title="rrgghhh"), llm_fallback=_StubLLM())
        assert verdict.route == Route.ONTOLOGY
        assert verdict.decided_by == "llm_assisted"
        assert any("llm_fallback" in r for r in verdict.reasons)

    def test_does_not_escalate_when_deterministic_is_confident(self) -> None:
        gate = RelevanceGate()
        verdict = gate.route(
            _c(title='"a long quoted passage from the filing"'),
            llm_fallback=_StubLLM(),
        )
        assert verdict.route == Route.EVIDENCE
        assert verdict.decided_by == "deterministic"


class TestExtensibility:
    def test_custom_metric_terms_change_routing(self) -> None:
        gate = RelevanceGate(metric_terms=frozenset({"widget velocity"}))
        verdict = gate.route(_c(title="widget velocity", kind=CandidateKind.CONCEPT))
        assert verdict.route == Route.ONTOLOGY

    def test_custom_out_of_domain_term_discards(self) -> None:
        gate = RelevanceGate(out_of_domain_terms=frozenset({"meatballs"}))
        verdict = gate.route(_c(title="meatballs in tomato sauce"))
        assert verdict.route == Route.DISCARD


def test_route_verdict_confidence_is_clamped() -> None:
    v = RouteVerdict(route=Route.MEMORY, confidence=99.0)
    assert v.confidence == 1.0
    v2 = RouteVerdict(route=Route.MEMORY, confidence=-3.0)
    assert v2.confidence == 0.0


def test_candidate_requires_user_id() -> None:
    with pytest.raises(ValueError, match="user_id"):
        Candidate(user_id="")
