"""End-to-end ingest pipeline.

A single :class:`Pipeline` instance bundles the gate, the conflict
detector, and the storage / ledger providers. The only public method a
consumer needs is :meth:`Pipeline.ingest` — one candidate in, one
:class:`~ontology_mem.models.ReviewRecord` out, plus a side effect on
the store and ledger.

## Invariants honoured here

Phase 1 of the open-source spec calls out four MUST invariants the
pipeline enforces directly:

* **MUST-route-before-store** — :meth:`ingest` is the only entry
  point. Anything that goes straight to ``store.put`` bypasses the
  policy and is the consumer's mistake.
* **MUST-multitenant-user-id** — enforced at the model boundary in
  :class:`~ontology_mem.models.Candidate.__post_init__`.
* **MUST-ontology-route-passes-conflict-detector** — the pipeline
  refuses to leave the ``ROUTED`` state for an ontology candidate
  without first calling the detector.
* **SHOULD-archive-not-delete** — the pipeline never calls
  ``store.delete``; ``reject``/``demote`` flip a status and keep the
  row.
"""

from __future__ import annotations

from typing import Iterable

from .core.conflict_detector import (
    AuthorityProvider,
    ConflictDetector,
    Constraint,
    default_detector,
)
from .core.relevance_gate import (
    LLMFallback,
    RelevanceGate,
    default_gate,
)
from .core.review import (
    IllegalTransition,
    auto_verifiable,
    next_status_after_conflict,
    next_status_after_routing,
    transition,
)
from .models import (
    Candidate,
    ConflictVerdict,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
)
from .providers.ledger import ActionLedger, InMemoryActionLedger, LedgerEvent
from .providers.store import CandidateStore, InMemoryCandidateStore


class Pipeline:
    """Bundle of all moving parts.

    The defaults make ``Pipeline()`` immediately usable in tests and
    examples. Production users typically pass a real store and ledger
    and may pass a configured gate / detector.
    """

    def __init__(
        self,
        *,
        gate: RelevanceGate | None = None,
        detector: ConflictDetector | None = None,
        store: CandidateStore | None = None,
        ledger: ActionLedger | None = None,
        authority: AuthorityProvider | None = None,
        llm_fallback: LLMFallback | None = None,
        require_human_for_ontology: bool = True,
        actor: str = "ontology_mem",
    ) -> None:
        self._gate = gate or default_gate
        self._detector = detector or default_detector
        self._store = store or InMemoryCandidateStore()
        self._ledger = ledger or InMemoryActionLedger()
        self._authority = authority
        self._llm_fallback = llm_fallback
        self._require_human_for_ontology = require_human_for_ontology
        self._actor = actor

    @property
    def store(self) -> CandidateStore:
        return self._store

    @property
    def ledger(self) -> ActionLedger:
        return self._ledger

    # ── Ingest ────────────────────────────────────────────────────────

    def ingest(
        self,
        candidate: Candidate,
        *,
        constraints: Iterable[Constraint] | None = None,
    ) -> ReviewRecord:
        """Run a candidate through the full pipeline.

        Side effects: writes a :class:`ReviewRecord` to the store and
        appends one or more :class:`LedgerEvent` entries describing
        every transition. Returns the final record.
        """
        constraints_list = list(constraints or [])

        record = ReviewRecord(candidate=candidate, status=ReviewStatus.PROPOSED)
        self._store.put(record)
        self._log_event(
            "ingest",
            record=record,
            from_status=None,
            to_status=record.status,
            payload={"origin_role": candidate.origin_role.value},
        )

        # 1. Route.
        route_verdict = self._gate.route(
            candidate, llm_fallback=self._llm_fallback,
        )
        record_after_route = ReviewRecord(
            candidate=record.candidate,
            status=record.status,
            route_verdict=route_verdict,
        )
        next_status = next_status_after_routing(route_verdict)
        record_after_route = transition(
            record_after_route,
            to=next_status,
            decision_reason=";".join(route_verdict.reasons[:3]),
        )
        self._store.put(record_after_route)
        self._log_event(
            "route",
            record=record_after_route,
            from_status=record.status,
            to_status=next_status,
            payload={"route_verdict": route_verdict.to_dict()},
        )

        # Discard / needs_review short-circuits.
        if route_verdict.route == Route.DISCARD:
            return record_after_route
        if next_status == ReviewStatus.NEEDS_REVIEW:
            return record_after_route

        # 2. Conflict detector — ontology route MUST run; other routes skip.
        conflict_verdict: ConflictVerdict | None = None
        if route_verdict.route == Route.ONTOLOGY:
            conflict_verdict = self._detector.detect(
                candidate,
                constraints=constraints_list,
                authority=self._authority,
            )
            cc_record = ReviewRecord(
                candidate=record_after_route.candidate,
                status=record_after_route.status,
                route_verdict=route_verdict,
                conflict_verdict=conflict_verdict,
            )
            cc_record = transition(
                cc_record,
                to=next_status_after_conflict(conflict_verdict),
            )
            self._store.put(cc_record)
            self._log_event(
                "detect_conflicts",
                record=cc_record,
                from_status=record_after_route.status,
                to_status=cc_record.status,
                payload={"conflict_verdict": conflict_verdict.to_dict()},
            )
            record_after_route = cc_record

        # 3. Auto-verify if policy allows.
        if auto_verifiable(
            route_verdict=route_verdict,
            conflict_verdict=conflict_verdict,
            require_human_for_ontology=self._require_human_for_ontology,
        ):
            verified = transition(
                record_after_route,
                to=ReviewStatus.VERIFIED,
                reviewer=self._actor,
                decision_reason="auto_verified",
            )
            self._store.put(verified)
            self._log_event(
                "verify",
                record=verified,
                from_status=record_after_route.status,
                to_status=verified.status,
                payload={"auto": True},
            )
            return verified

        # Otherwise queue for human review.
        if record_after_route.status not in {
            ReviewStatus.NEEDS_REVIEW,
            ReviewStatus.CONFLICT_CHECKED,
        }:
            # Route was MEMORY/FACT/EVIDENCE but auto-verifiable said
            # no (low confidence, LLM-decided, or agent origin) — park
            # for review by advancing through the legal NEEDS_REVIEW
            # path.
            queued = transition(
                record_after_route,
                to=ReviewStatus.NEEDS_REVIEW,
                decision_reason="below_auto_verify_threshold",
            )
            self._store.put(queued)
            self._log_event(
                "queue_for_review",
                record=queued,
                from_status=record_after_route.status,
                to_status=queued.status,
            )
            return queued

        return record_after_route

    # ── Reviewer actions ──────────────────────────────────────────────

    def verify(
        self,
        *,
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str | None = None,
        override_conflict: bool = False,
    ) -> ReviewRecord:
        """Promote a candidate's status to VERIFIED.

        Refuses if the candidate is in a CONFLICT-level state unless
        ``override_conflict=True`` — this mirrors the parent product's
        "HTTP 409 unless override" behaviour.
        """
        record = self._require(user_id, candidate_id)
        cv = record.conflict_verdict
        if cv is not None and cv.level.value == "conflict" and not override_conflict:
            raise IllegalTransition(
                f"candidate {candidate_id!r} has unresolved conflict — "
                "pass override_conflict=True to verify anyway",
            )
        verified = transition(
            record,
            to=ReviewStatus.VERIFIED,
            reviewer=reviewer,
            decision_reason=reason,
        )
        self._store.put(verified)
        self._log_event(
            "verify",
            record=verified,
            from_status=record.status,
            to_status=verified.status,
            payload={"override_conflict": override_conflict},
        )
        return verified

    def reject(
        self,
        *,
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str,
    ) -> ReviewRecord:
        record = self._require(user_id, candidate_id)
        rejected = transition(
            record,
            to=ReviewStatus.REJECTED,
            reviewer=reviewer,
            decision_reason=reason,
        )
        self._store.put(rejected)
        self._log_event(
            "reject",
            record=rejected,
            from_status=record.status,
            to_status=rejected.status,
        )
        return rejected

    def promote(
        self,
        *,
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str | None = None,
    ) -> ReviewRecord:
        record = self._require(user_id, candidate_id)
        promoted = transition(
            record,
            to=ReviewStatus.PROMOTED,
            reviewer=reviewer,
            decision_reason=reason,
        )
        self._store.put(promoted)
        self._log_event(
            "promote",
            record=promoted,
            from_status=record.status,
            to_status=promoted.status,
        )
        return promoted

    def demote(
        self,
        *,
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str,
    ) -> ReviewRecord:
        """Walk a promoted record back to DEMOTED — never delete."""
        record = self._require(user_id, candidate_id)
        demoted = transition(
            record,
            to=ReviewStatus.DEMOTED,
            reviewer=reviewer,
            decision_reason=reason,
        )
        self._store.put(demoted)
        self._log_event(
            "demote",
            record=demoted,
            from_status=record.status,
            to_status=demoted.status,
        )
        return demoted

    # ── Helpers ───────────────────────────────────────────────────────

    def _require(self, user_id: str, candidate_id: str) -> ReviewRecord:
        record = self._store.get(user_id, candidate_id)
        if record is None:
            raise KeyError(
                f"candidate {candidate_id!r} not found for user_id={user_id!r}",
            )
        return record

    def _log_event(
        self,
        action: str,
        *,
        record: ReviewRecord,
        from_status: ReviewStatus | None,
        to_status: ReviewStatus | None,
        payload: dict | None = None,
        reason: str | None = None,
    ) -> None:
        event = LedgerEvent(
            action=action,
            candidate_id=record.candidate.id,
            user_id=record.candidate.user_id,
            actor=record.reviewer or self._actor,
            from_status=from_status,
            to_status=to_status,
            payload=payload or {},
            reason=reason if reason is not None else record.decision_reason,
        )
        self._ledger.append(event)


__all__ = ["Pipeline"]
