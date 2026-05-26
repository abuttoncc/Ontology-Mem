"""Tests for the SQLite store + ledger adapters.

Two suites:

* Conformance — runs the exact same scenarios that test_pipeline.py
  uses, but with a SQLite-backed Pipeline. Proves the SQLite adapter
  is interchangeable with the in-memory reference at the Protocol
  level. If anything diverges, this catches it.

* SQLite-specific — persistence across re-open, schema idempotency,
  multi-tenant isolation enforced at the SQL layer, round-trip of
  Candidate / RouteVerdict / ConflictVerdict via JSON.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from ontology_mem import (
    Candidate,
    CandidateKind,
    ConflictVerdict,
    ConflictVerdictLevel,
    Edge,
    LedgerEvent,
    OriginRole,
    Pipeline,
    RecommendedAction,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
    Severity,
    Violation,
)
from ontology_mem.providers.sqlite import (
    SQLiteActionLedger,
    SQLiteCandidateStore,
)


# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def store():
    s = SQLiteCandidateStore(":memory:")
    yield s
    s.close()


@pytest.fixture
def ledger():
    l = SQLiteActionLedger(":memory:")
    yield l
    l.close()


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "wiki.db"


# ── Conformance: ReviewRecord round-trip ──────────────────────────────


def _make_full_record(user_id: str = "alice") -> ReviewRecord:
    cand = Candidate(
        user_id=user_id,
        title="net income",
        content="attributable to parent",
        kind=CandidateKind.CONCEPT,
        origin_role=OriginRole.USER,
        aliases=["NI", "净利润"],
        edges=[Edge(type="alias_of", target="net_profit")],
        team_id="team-finance",
        source_refs=[{"source": "filing-2026q1"}],
        confidence=0.8,
    )
    return ReviewRecord(
        candidate=cand,
        status=ReviewStatus.CONFLICT_CHECKED,
        route_verdict=RouteVerdict(
            route=Route.ONTOLOGY,
            confidence=0.7,
            reasons=["metric_lexicon_hit"],
            decided_by="deterministic",
        ),
        conflict_verdict=ConflictVerdict(
            level=ConflictVerdictLevel.NEEDS_REVIEW,
            severity=Severity.MEDIUM,
            violations=[
                Violation(
                    rule="metric_scope_conflict",
                    severity=Severity.MEDIUM,
                    detail="missing scope qualifier",
                    evidence=[{"source": "ambiguous_terms"}],
                ),
            ],
            authority_hits=[{"uri": "http://example.org/NetIncome"}],
            recommended_action=RecommendedAction.REVIEW,
        ),
        reviewer="admin",
        decision_reason="awaiting clarification",
    )


class TestReviewRecordRoundTrip:
    def test_full_record_survives_put_then_get(self, store) -> None:
        original = _make_full_record()
        store.put(original)
        got = store.get("alice", original.candidate.id)
        assert got is not None
        assert got.candidate.id == original.candidate.id
        assert got.candidate.user_id == "alice"
        assert got.candidate.title == "net income"
        assert got.candidate.kind == CandidateKind.CONCEPT
        assert got.candidate.origin_role == OriginRole.USER
        assert got.candidate.aliases == ["NI", "净利润"]
        assert len(got.candidate.edges) == 1
        assert got.candidate.edges[0].type == "alias_of"
        assert got.candidate.team_id == "team-finance"
        assert got.candidate.confidence == 0.8
        assert got.status == ReviewStatus.CONFLICT_CHECKED
        assert got.route_verdict is not None
        assert got.route_verdict.route == Route.ONTOLOGY
        assert got.conflict_verdict is not None
        assert got.conflict_verdict.level == ConflictVerdictLevel.NEEDS_REVIEW
        assert len(got.conflict_verdict.violations) == 1
        assert got.conflict_verdict.violations[0].rule == "metric_scope_conflict"
        assert got.reviewer == "admin"

    def test_put_is_idempotent(self, store) -> None:
        rec = _make_full_record()
        store.put(rec)
        store.put(rec)
        store.put(rec)
        assert len(store) == 1

    def test_put_upserts_status(self, store) -> None:
        rec = _make_full_record()
        store.put(rec)
        updated = ReviewRecord(
            candidate=rec.candidate,
            status=ReviewStatus.VERIFIED,
            route_verdict=rec.route_verdict,
            conflict_verdict=rec.conflict_verdict,
            reviewer="reviewer-2",
        )
        store.put(updated)
        got = store.get("alice", rec.candidate.id)
        assert got.status == ReviewStatus.VERIFIED
        assert got.reviewer == "reviewer-2"


# ── Conformance: list filters ────────────────────────────────────────


class TestListFilters:
    def _seed(self, store):
        # Two tenants, three records for alice, one for bob.
        a1 = ReviewRecord(
            candidate=Candidate(user_id="alice", title="A1"),
            status=ReviewStatus.VERIFIED,
            route_verdict=RouteVerdict(route=Route.MEMORY, confidence=0.9),
        )
        a2 = ReviewRecord(
            candidate=Candidate(user_id="alice", title="A2"),
            status=ReviewStatus.NEEDS_REVIEW,
            route_verdict=RouteVerdict(route=Route.MEMORY, confidence=0.4),
        )
        a3 = ReviewRecord(
            candidate=Candidate(user_id="alice", title="A3"),
            status=ReviewStatus.VERIFIED,
            route_verdict=RouteVerdict(route=Route.FACT, confidence=0.9),
        )
        b1 = ReviewRecord(
            candidate=Candidate(user_id="bob", title="B1"),
            status=ReviewStatus.VERIFIED,
            route_verdict=RouteVerdict(route=Route.MEMORY, confidence=0.9),
        )
        for r in (a1, a2, a3, b1):
            store.put(r)
        return a1, a2, a3, b1

    def test_list_scopes_by_user(self, store) -> None:
        self._seed(store)
        alice = store.list("alice")
        bob = store.list("bob")
        assert {r.candidate.user_id for r in alice} == {"alice"}
        assert {r.candidate.user_id for r in bob} == {"bob"}
        assert len(alice) == 3
        assert len(bob) == 1

    def test_list_filter_by_route(self, store) -> None:
        self._seed(store)
        memory_only = store.list("alice", route=Route.MEMORY)
        fact_only = store.list("alice", route=Route.FACT)
        assert {r.candidate.title for r in memory_only} == {"A1", "A2"}
        assert {r.candidate.title for r in fact_only} == {"A3"}

    def test_list_filter_by_status(self, store) -> None:
        self._seed(store)
        verified = store.list("alice", status=ReviewStatus.VERIFIED)
        needs = store.list("alice", status=ReviewStatus.NEEDS_REVIEW)
        assert {r.candidate.title for r in verified} == {"A1", "A3"}
        assert {r.candidate.title for r in needs} == {"A2"}

    def test_list_filter_by_status_set(self, store) -> None:
        self._seed(store)
        rows = store.list(
            "alice",
            statuses=[ReviewStatus.VERIFIED, ReviewStatus.NEEDS_REVIEW],
        )
        assert {r.candidate.title for r in rows} == {"A1", "A2", "A3"}

    def test_list_limit(self, store) -> None:
        self._seed(store)
        assert len(store.list("alice", limit=2)) == 2


# ── Conformance: tenant red-line ─────────────────────────────────────


class TestTenantBoundary:
    def test_get_other_user_returns_none(self, store) -> None:
        rec = ReviewRecord(candidate=Candidate(user_id="alice", title="A"))
        store.put(rec)
        assert store.get("bob", rec.candidate.id) is None

    def test_empty_user_id_raises_on_get(self, store) -> None:
        with pytest.raises(ValueError, match="user_id"):
            store.get("", "any-id")

    def test_empty_user_id_raises_on_list(self, store) -> None:
        with pytest.raises(ValueError, match="user_id"):
            store.list("")

    def test_empty_user_id_raises_on_delete(self, store) -> None:
        with pytest.raises(ValueError, match="user_id"):
            store.delete("", "any-id")


# ── Conformance: delete ──────────────────────────────────────────────


class TestDelete:
    def test_delete_existing_returns_true(self, store) -> None:
        rec = ReviewRecord(candidate=Candidate(user_id="alice", title="A"))
        store.put(rec)
        assert store.delete("alice", rec.candidate.id) is True
        assert store.get("alice", rec.candidate.id) is None

    def test_delete_missing_returns_false(self, store) -> None:
        assert store.delete("alice", "no-such-id") is False

    def test_delete_other_user_is_a_noop(self, store) -> None:
        rec = ReviewRecord(candidate=Candidate(user_id="alice", title="A"))
        store.put(rec)
        # Bob tries to delete alice's record — must not succeed.
        assert store.delete("bob", rec.candidate.id) is False
        assert store.get("alice", rec.candidate.id) is not None


# ── Conformance: ledger ──────────────────────────────────────────────


class TestLedger:
    def test_append_then_history(self, ledger) -> None:
        event = LedgerEvent(
            action="route",
            candidate_id="c1",
            user_id="alice",
            actor="ontology_mem",
            from_status=ReviewStatus.PROPOSED,
            to_status=ReviewStatus.ROUTED,
            payload={"route": "memory"},
            reason="preference verb hit",
        )
        ledger.append(event)
        rows = ledger.history(user_id="alice")
        assert len(rows) == 1
        assert rows[0].action == "route"
        assert rows[0].from_status == ReviewStatus.PROPOSED
        assert rows[0].to_status == ReviewStatus.ROUTED
        assert rows[0].payload == {"route": "memory"}
        assert rows[0].reason == "preference verb hit"

    def test_history_scopes_by_user(self, ledger) -> None:
        ledger.append(LedgerEvent(action="x", candidate_id="c", user_id="alice", actor="a"))
        ledger.append(LedgerEvent(action="x", candidate_id="c", user_id="bob", actor="b"))
        assert len(ledger.history(user_id="alice")) == 1
        assert len(ledger.history(user_id="bob")) == 1

    def test_history_can_filter_candidate(self, ledger) -> None:
        ledger.append(LedgerEvent(action="x", candidate_id="c1", user_id="a", actor="x"))
        ledger.append(LedgerEvent(action="x", candidate_id="c2", user_id="a", actor="x"))
        c1 = ledger.history(user_id="a", candidate_id="c1")
        assert len(c1) == 1
        assert c1[0].candidate_id == "c1"

    def test_empty_user_id_raises(self, ledger) -> None:
        with pytest.raises(ValueError, match="user_id"):
            ledger.history(user_id="")


# ── Conformance: full Pipeline run with SQLite backing ────────────────


class TestPipelineIntegration:
    def test_full_ingest_with_sqlite_backing(self, store, ledger) -> None:
        pipe = Pipeline(store=store, ledger=ledger)
        result = pipe.ingest(Candidate(
            user_id="demo",
            content="I prefer terse responses",
        ))
        assert result.status == ReviewStatus.VERIFIED
        # Persisted in SQLite, retrievable via get
        stored = pipe.store.get("demo", result.candidate.id)
        assert stored is not None
        assert stored.status == ReviewStatus.VERIFIED
        # Ledger has the ingest + route + verify chain
        events = pipe.ledger.history(user_id="demo")
        actions = {e.action for e in events}
        assert "ingest" in actions
        assert "route" in actions
        assert "verify" in actions

    def test_reject_with_sqlite(self, store, ledger) -> None:
        pipe = Pipeline(store=store, ledger=ledger)
        result = pipe.ingest(Candidate(
            user_id="demo",
            title="net income",
            kind=CandidateKind.CONCEPT,
        ))
        rejected = pipe.reject(
            user_id="demo",
            candidate_id=result.candidate.id,
            reviewer="admin",
            reason="duplicate",
        )
        stored = pipe.store.get("demo", result.candidate.id)
        assert stored.status == ReviewStatus.REJECTED
        assert stored.decision_reason == "duplicate"


# ── SQLite-specific: persistence across re-open ──────────────────────


class TestPersistence:
    def test_data_survives_close_and_reopen(self, db_path) -> None:
        with SQLiteCandidateStore(db_path) as store:
            rec = _make_full_record(user_id="alice")
            store.put(rec)
            saved_id = rec.candidate.id

        # Reopen the same file in a new store object.
        with SQLiteCandidateStore(db_path) as store2:
            got = store2.get("alice", saved_id)
            assert got is not None
            assert got.candidate.title == "net income"
            assert got.conflict_verdict is not None

    def test_ledger_persists_across_reopen(self, db_path) -> None:
        with SQLiteActionLedger(db_path) as l1:
            l1.append(LedgerEvent(
                action="route",
                candidate_id="c1",
                user_id="alice",
                actor="ontology_mem",
                to_status=ReviewStatus.ROUTED,
            ))

        with SQLiteActionLedger(db_path) as l2:
            events = l2.history(user_id="alice")
            assert len(events) == 1
            assert events[0].action == "route"

    def test_schema_creation_is_idempotent(self, db_path) -> None:
        # Two stores against same path; both should run the DDL safely.
        s1 = SQLiteCandidateStore(db_path)
        s2 = SQLiteCandidateStore(db_path)
        rec = ReviewRecord(candidate=Candidate(user_id="alice", title="X"))
        s1.put(rec)
        # s2 should see the row via its own connection.
        assert s2.get("alice", rec.candidate.id) is not None
        s1.close()
        s2.close()


class TestSharedConnection:
    def test_store_and_ledger_can_share_connection(self) -> None:
        store = SQLiteCandidateStore(":memory:")
        ledger = SQLiteActionLedger(connection=store._conn)
        # Round-trip through both — they share the same in-memory DB
        rec = ReviewRecord(candidate=Candidate(user_id="alice", title="X"))
        store.put(rec)
        ledger.append(LedgerEvent(
            action="route",
            candidate_id=rec.candidate.id,
            user_id="alice",
            actor="ontology_mem",
        ))
        assert store.get("alice", rec.candidate.id) is not None
        assert len(ledger.history(user_id="alice")) == 1
        # Closing the ledger doesn't kill the store's connection.
        ledger.close()
        assert store.get("alice", rec.candidate.id) is not None
        store.close()
