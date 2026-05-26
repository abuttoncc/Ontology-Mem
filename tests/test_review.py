"""Tests for the review state machine."""

from __future__ import annotations

import pytest

from ontology_mem import (
    Candidate,
    IllegalTransition,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
    allowed_next,
    can_transition,
    transition,
)
from ontology_mem.core.review import (
    auto_verifiable,
    next_status_after_routing,
)


def _record(status: ReviewStatus = ReviewStatus.PROPOSED) -> ReviewRecord:
    return ReviewRecord(
        candidate=Candidate(user_id="u1", title="X"),
        status=status,
    )


class TestTransitionGraph:
    def test_proposed_can_go_to_routed_or_rejected(self) -> None:
        assert can_transition(ReviewStatus.PROPOSED, ReviewStatus.ROUTED)
        assert can_transition(ReviewStatus.PROPOSED, ReviewStatus.REJECTED)

    def test_proposed_cannot_jump_to_promoted(self) -> None:
        assert not can_transition(ReviewStatus.PROPOSED, ReviewStatus.PROMOTED)

    def test_terminal_superseded_has_no_successors(self) -> None:
        assert list(allowed_next(ReviewStatus.SUPERSEDED)) == []

    def test_promoted_can_be_demoted(self) -> None:
        assert can_transition(ReviewStatus.PROMOTED, ReviewStatus.DEMOTED)


class TestTransitionApply:
    def test_legal_transition_updates_status_and_metadata(self) -> None:
        r = transition(_record(), to=ReviewStatus.ROUTED, reviewer="alice", decision_reason="ok")
        assert r.status == ReviewStatus.ROUTED
        assert r.reviewer == "alice"
        assert r.decision_reason == "ok"

    def test_illegal_transition_raises(self) -> None:
        with pytest.raises(IllegalTransition):
            transition(_record(), to=ReviewStatus.PROMOTED)

    def test_record_is_treated_as_immutable(self) -> None:
        original = _record()
        new = transition(original, to=ReviewStatus.ROUTED)
        # Original record's status is unchanged — transition returns a new record.
        assert original.status == ReviewStatus.PROPOSED
        assert new.status == ReviewStatus.ROUTED


class TestPolicyHelpers:
    def test_routing_a_discard_lands_in_rejected(self) -> None:
        verdict = RouteVerdict(route=Route.DISCARD, confidence=1.0)
        assert next_status_after_routing(verdict) == ReviewStatus.REJECTED

    def test_routing_a_needs_review_lands_in_needs_review(self) -> None:
        verdict = RouteVerdict(route=Route.NEEDS_REVIEW, confidence=0.3)
        assert next_status_after_routing(verdict) == ReviewStatus.NEEDS_REVIEW

    def test_routing_memory_lands_in_routed_for_downstream_decision(self) -> None:
        verdict = RouteVerdict(route=Route.MEMORY, confidence=0.8)
        assert next_status_after_routing(verdict) == ReviewStatus.ROUTED

    def test_auto_verifiable_blocks_ontology_by_default(self) -> None:
        verdict = RouteVerdict(route=Route.ONTOLOGY, confidence=0.9)
        assert not auto_verifiable(route_verdict=verdict, conflict_verdict=None)

    def test_auto_verifiable_allows_memory_at_high_deterministic_confidence(self) -> None:
        verdict = RouteVerdict(route=Route.MEMORY, confidence=0.8)
        assert auto_verifiable(route_verdict=verdict, conflict_verdict=None)

    def test_auto_verifiable_blocks_llm_decided(self) -> None:
        verdict = RouteVerdict(route=Route.MEMORY, confidence=0.8, decided_by="llm")
        assert not auto_verifiable(route_verdict=verdict, conflict_verdict=None)
