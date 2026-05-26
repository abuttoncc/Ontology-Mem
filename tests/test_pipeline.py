"""End-to-end tests for the Pipeline orchestrator.

Covers the four MUST invariants from ``docs/spec-phase1.md``:
route-before-store, multitenant-user-id, ontology-passes-conflict,
archive-not-delete (i.e. reject keeps the row).
"""

from __future__ import annotations

import pytest

from ontology_mem import (
    Candidate,
    CandidateKind,
    Edge,
    IllegalTransition,
    OriginRole,
    Pipeline,
    ReviewStatus,
    Route,
)


def _u(uid: str = "u1") -> str:
    return uid


class TestRouteBeforeStore:
    def test_ingest_records_route_and_persists_to_store(self) -> None:
        pipe = Pipeline()
        result = pipe.ingest(Candidate(user_id=_u(), content="I prefer terse responses"))
        assert result.status in {ReviewStatus.VERIFIED, ReviewStatus.NEEDS_REVIEW}
        stored = pipe.store.get(_u(), result.candidate.id)
        assert stored is not None
        assert stored.route_verdict is not None
        assert stored.route_verdict.route == Route.MEMORY


class TestOntologyMustPassConflictDetector:
    def test_ontology_route_runs_conflict_detector(self) -> None:
        pipe = Pipeline()
        # A bare ambiguous metric: routes to ontology, fires conflict
        # detector rules (ambiguous_unresolved + metric_scope).
        result = pipe.ingest(Candidate(
            user_id=_u(),
            title="net income",
            kind=CandidateKind.CONCEPT,
        ))
        assert result.route_verdict is not None
        assert result.route_verdict.route == Route.ONTOLOGY
        assert result.conflict_verdict is not None
        assert result.status == ReviewStatus.CONFLICT_CHECKED

    def test_ontology_with_constraint_violation_queues_for_review(self) -> None:
        pipe = Pipeline()
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "A",
            "target_name": "B",
            "source_aliases": [],
            "target_aliases": [],
            "id": "c1",
        }]
        result = pipe.ingest(
            Candidate(
                user_id=_u(),
                title="A",
                kind=CandidateKind.CONCEPT,
                edges=[Edge(type="same_as", target="B")],
                # Force ontology route — bare title "A" wouldn't trip
                # the metric vocab.
                content="revenue and profit comparisons across A and B",
            ),
            constraints=constraints,
        )
        assert result.conflict_verdict is not None
        # CONFLICT-level violations stop short of VERIFIED; require an
        # admin override to advance.
        assert result.status != ReviewStatus.VERIFIED


class TestVerifyOverrides:
    def test_verify_refuses_unresolved_conflict_without_override(self) -> None:
        pipe = Pipeline()
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "A",
            "target_name": "B",
            "source_aliases": [],
            "target_aliases": [],
            "id": "c1",
        }]
        ingested = pipe.ingest(
            Candidate(
                user_id=_u(),
                title="A",
                kind=CandidateKind.CONCEPT,
                edges=[Edge(type="same_as", target="B")],
                content="ROE comparisons across A and B",
            ),
            constraints=constraints,
        )
        with pytest.raises(IllegalTransition):
            pipe.verify(
                user_id=_u(),
                candidate_id=ingested.candidate.id,
                reviewer="admin",
            )

    def test_verify_with_override_succeeds(self) -> None:
        pipe = Pipeline()
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "A",
            "target_name": "B",
            "source_aliases": [],
            "target_aliases": [],
            "id": "c1",
        }]
        ingested = pipe.ingest(
            Candidate(
                user_id=_u(),
                title="A",
                kind=CandidateKind.CONCEPT,
                edges=[Edge(type="same_as", target="B")],
                content="ROE comparisons across A and B",
            ),
            constraints=constraints,
        )
        verified = pipe.verify(
            user_id=_u(),
            candidate_id=ingested.candidate.id,
            reviewer="admin",
            override_conflict=True,
        )
        assert verified.status == ReviewStatus.VERIFIED
        assert verified.reviewer == "admin"


class TestArchiveNotDelete:
    def test_rejection_keeps_the_row(self) -> None:
        pipe = Pipeline()
        ingested = pipe.ingest(
            Candidate(user_id=_u(), title="net income", kind=CandidateKind.CONCEPT),
        )
        pipe.reject(
            user_id=_u(),
            candidate_id=ingested.candidate.id,
            reviewer="admin",
            reason="duplicate of #42",
        )
        stored = pipe.store.get(_u(), ingested.candidate.id)
        assert stored is not None
        assert stored.status == ReviewStatus.REJECTED
        assert stored.decision_reason == "duplicate of #42"

    def test_demotion_keeps_the_row(self) -> None:
        pipe = Pipeline()
        ingested = pipe.ingest(Candidate(user_id=_u(), content="I prefer terse responses"))
        # Walk it forward to PROMOTED via the legal path.
        promoted = pipe.promote(
            user_id=_u(),
            candidate_id=ingested.candidate.id,
            reviewer="admin",
        )
        assert promoted.status == ReviewStatus.PROMOTED
        demoted = pipe.demote(
            user_id=_u(),
            candidate_id=ingested.candidate.id,
            reviewer="admin",
            reason="superseded by new policy",
        )
        assert demoted.status == ReviewStatus.DEMOTED


class TestMultiTenantIsolation:
    """The MUST that the parent product flagged as # unverified."""

    def test_store_get_for_other_user_returns_none(self) -> None:
        pipe = Pipeline()
        a = pipe.ingest(Candidate(user_id="alice", content="I prefer terse responses"))
        b = pipe.ingest(Candidate(user_id="bob", content="I prefer verbose responses"))
        assert pipe.store.get("alice", a.candidate.id) is not None
        assert pipe.store.get("alice", b.candidate.id) is None
        assert pipe.store.get("bob", b.candidate.id) is not None

    def test_store_list_only_returns_own_user_records(self) -> None:
        pipe = Pipeline()
        pipe.ingest(Candidate(user_id="alice", content="I prefer terse responses"))
        pipe.ingest(Candidate(user_id="alice", content="I always want bullet points"))
        pipe.ingest(Candidate(user_id="bob", content="I always want long prose"))
        alice_rows = pipe.store.list("alice")
        bob_rows = pipe.store.list("bob")
        assert {r.candidate.user_id for r in alice_rows} == {"alice"}
        assert {r.candidate.user_id for r in bob_rows} == {"bob"}
        assert len(alice_rows) == 2
        assert len(bob_rows) == 1

    def test_store_list_rejects_empty_user_id(self) -> None:
        pipe = Pipeline()
        with pytest.raises(ValueError, match="user_id"):
            pipe.store.list("")

    def test_ledger_history_rejects_empty_user_id(self) -> None:
        pipe = Pipeline()
        with pytest.raises(ValueError, match="user_id"):
            pipe.ledger.history(user_id="")

    def test_candidate_constructor_rejects_empty_user_id(self) -> None:
        with pytest.raises(ValueError, match="user_id"):
            Candidate(user_id="", content="anything")


class TestLedgerAppendOnly:
    def test_every_transition_writes_an_event(self) -> None:
        pipe = Pipeline()
        ingested = pipe.ingest(Candidate(user_id=_u(), content="I prefer terse responses"))
        events = pipe.ledger.history(user_id=_u(), candidate_id=ingested.candidate.id)
        actions = {e.action for e in events}
        # ingest + route + (auto-verify or queue) all leave a trace.
        assert "ingest" in actions
        assert "route" in actions

    def test_reject_appends_event_with_reason(self) -> None:
        pipe = Pipeline()
        ingested = pipe.ingest(Candidate(user_id=_u(), title="net income", kind=CandidateKind.CONCEPT))
        pipe.reject(
            user_id=_u(),
            candidate_id=ingested.candidate.id,
            reviewer="admin",
            reason="duplicate",
        )
        events = pipe.ledger.history(user_id=_u(), candidate_id=ingested.candidate.id)
        reject_events = [e for e in events if e.action == "reject"]
        assert reject_events
        assert reject_events[0].reason == "duplicate"


class TestAgentOriginIntegration:
    def test_agent_origin_memory_candidate_lands_in_needs_review(self) -> None:
        pipe = Pipeline()
        result = pipe.ingest(Candidate(
            user_id=_u(),
            content="I prefer terse responses",
            origin_role=OriginRole.AGENT,
        ))
        # Agent-coined preference should NOT auto-verify; it routes to
        # needs_review at the gate.
        assert result.status == ReviewStatus.NEEDS_REVIEW
        assert result.route_verdict is not None
        assert result.route_verdict.route == Route.NEEDS_REVIEW

    def test_user_origin_same_content_auto_verifies(self) -> None:
        pipe = Pipeline()
        result = pipe.ingest(Candidate(
            user_id=_u(),
            content="I prefer terse responses",
            origin_role=OriginRole.USER,
        ))
        assert result.status == ReviewStatus.VERIFIED
