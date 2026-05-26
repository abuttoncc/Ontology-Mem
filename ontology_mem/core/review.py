"""Review state machine.

A single ``ReviewRecord`` walks through a small, explicit state graph:

    proposed
      |
      v
    routed                       (relevance gate decided)
      |
      v
    conflict_checked             (only when route == ONTOLOGY)
      |
      +---> needs_review         (low confidence / authority unsure)
      |        |
      |        +---> verified --> promoted
      |        |
      |        +---> rejected   (final, append-only via demote / supersede)
      |
      +---> verified --> promoted
      |
      +---> rejected
            |
            v
          (terminal, but a future candidate may supersede)

Already-stored rows go to ``superseded`` (a newer candidate replaced
this) or ``demoted`` (operator removed it from canonical without
deleting, for the "archive don't delete" invariant).

All transitions are pure-functional on a ``ReviewRecord``. Side
effects (persistence, ledger writes) belong to whoever calls the
state machine — typically the Pipeline class — and they should
journal an :class:`ontology_mem.providers.ledger.LedgerEvent` after
each successful transition.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from ..models import (
    ConflictVerdict,
    ConflictVerdictLevel,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
)


# ── Transition table ──────────────────────────────────────────────────


# The full graph. Outgoing edges only. Any pair not listed here is
# illegal and ``transition`` will refuse it.
_ALLOWED: dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.PROPOSED: frozenset({
        ReviewStatus.ROUTED,
        ReviewStatus.NEEDS_REVIEW,     # gate returned needs_review at low confidence
        ReviewStatus.REJECTED,         # rejected during ingest (e.g., empty / discard)
    }),
    ReviewStatus.ROUTED: frozenset({
        ReviewStatus.CONFLICT_CHECKED,  # ontology route ran the detector
        ReviewStatus.NEEDS_REVIEW,      # gate is low-confidence
        ReviewStatus.VERIFIED,           # non-ontology + high confidence (memory/fact)
        ReviewStatus.REJECTED,           # route == DISCARD
    }),
    ReviewStatus.CONFLICT_CHECKED: frozenset({
        ReviewStatus.NEEDS_REVIEW,
        ReviewStatus.VERIFIED,
        ReviewStatus.REJECTED,
    }),
    ReviewStatus.NEEDS_REVIEW: frozenset({
        ReviewStatus.VERIFIED,
        ReviewStatus.REJECTED,
    }),
    ReviewStatus.VERIFIED: frozenset({
        ReviewStatus.PROMOTED,
        ReviewStatus.REJECTED,           # operator can still reverse
        ReviewStatus.SUPERSEDED,
    }),
    ReviewStatus.PROMOTED: frozenset({
        ReviewStatus.SUPERSEDED,
        ReviewStatus.DEMOTED,             # operator removes from canonical
    }),
    ReviewStatus.REJECTED: frozenset({
        ReviewStatus.SUPERSEDED,          # a later candidate replaced this one
    }),
    ReviewStatus.SUPERSEDED: frozenset(),
    ReviewStatus.DEMOTED: frozenset({
        ReviewStatus.SUPERSEDED,
    }),
}


# Statuses that consumers should treat as "no more state changes
# expected from the pipeline". Operators may still flip them via
# supersede / demote, but those are explicit human actions.
TERMINAL_STATUSES: frozenset[ReviewStatus] = frozenset({
    ReviewStatus.PROMOTED,
    ReviewStatus.SUPERSEDED,
    ReviewStatus.DEMOTED,
})


class IllegalTransition(ValueError):
    """Raised when ``transition`` is asked to do something not in the graph."""


def allowed_next(status: ReviewStatus) -> Iterable[ReviewStatus]:
    """Return the set of legal successor states from ``status``."""
    return _ALLOWED.get(status, frozenset())


def can_transition(from_status: ReviewStatus, to_status: ReviewStatus) -> bool:
    return to_status in _ALLOWED.get(from_status, frozenset())


def transition(
    record: ReviewRecord,
    *,
    to: ReviewStatus,
    reviewer: str | None = None,
    decision_reason: str | None = None,
) -> ReviewRecord:
    """Move a record's status, returning a new record.

    Pure function. Caller is responsible for journaling the change
    into whatever ledger they use. Raises :class:`IllegalTransition`
    when the move is not in the table.
    """
    if not can_transition(record.status, to):
        raise IllegalTransition(
            f"{record.status.value} -> {to.value} is not a legal transition "
            f"for candidate {record.candidate.id!r}. "
            f"Allowed next: {sorted(s.value for s in allowed_next(record.status))}"
        )
    new = ReviewRecord(
        candidate=record.candidate,
        status=to,
        route_verdict=record.route_verdict,
        conflict_verdict=record.conflict_verdict,
        reviewer=reviewer if reviewer is not None else record.reviewer,
        decision_reason=(
            decision_reason if decision_reason is not None else record.decision_reason
        ),
        updated_at=datetime.now(timezone.utc),
    )
    return new


# ── Policy helpers ────────────────────────────────────────────────────


def next_status_after_routing(verdict: RouteVerdict) -> ReviewStatus:
    """What status to attach right after the relevance gate decides.

    * ``DISCARD``        -> ``REJECTED`` (rejection_reason = the gate's reason)
    * ``NEEDS_REVIEW``   -> ``NEEDS_REVIEW``
    * ``ONTOLOGY``       -> ``ROUTED`` (wait for the conflict detector)
    * everything else    -> ``ROUTED``

    The pipeline calls this then runs the conflict detector (for
    ontology) before advancing further. See
    :class:`ontology_mem.pipeline.Pipeline` for the wiring.
    """
    if verdict.route == Route.DISCARD:
        return ReviewStatus.REJECTED
    if verdict.route == Route.NEEDS_REVIEW:
        return ReviewStatus.NEEDS_REVIEW
    return ReviewStatus.ROUTED


def next_status_after_conflict(verdict: ConflictVerdict) -> ReviewStatus:
    """What status to attach after the conflict detector runs.

    Mirrors the verdict's level:

    * ``PASS``           -> ``CONFLICT_CHECKED`` (then auto-verify upstream)
    * ``WARN``           -> ``CONFLICT_CHECKED``
    * ``NEEDS_REVIEW``   -> ``CONFLICT_CHECKED`` (then human takes over)
    * ``CONFLICT``       -> ``CONFLICT_CHECKED`` (override required to verify)
    """
    # All paths land in CONFLICT_CHECKED first; downstream decisions
    # decide whether to auto-verify or queue for human review. This
    # keeps the state graph simple and the ledger entries uniform.
    del verdict
    return ReviewStatus.CONFLICT_CHECKED


def auto_verifiable(
    *,
    route_verdict: RouteVerdict,
    conflict_verdict: ConflictVerdict | None,
    require_human_for_ontology: bool = True,
) -> bool:
    """Decide whether the pipeline may flip a routed record to ``VERIFIED``.

    Default policy:

    * Non-ontology routes that came out of the deterministic gate at
      adequate confidence may auto-verify (memory, fact, evidence).
    * Ontology candidates require a human reviewer unless
      ``require_human_for_ontology`` is set to ``False``, which is
      only safe for systems with a non-human review backstop.
    * Any ``WARN`` / ``NEEDS_REVIEW`` / ``CONFLICT`` from the detector
      blocks auto-verify regardless of route.
    """
    if route_verdict.route == Route.ONTOLOGY:
        if require_human_for_ontology:
            return False
        if conflict_verdict is None:
            return False
        return conflict_verdict.level == ConflictVerdictLevel.PASS
    if route_verdict.route in {Route.NEEDS_REVIEW, Route.DISCARD}:
        return False
    return route_verdict.decided_by != "llm" and route_verdict.confidence >= 0.6


__all__ = [
    "IllegalTransition",
    "TERMINAL_STATUSES",
    "allowed_next",
    "auto_verifiable",
    "can_transition",
    "next_status_after_conflict",
    "next_status_after_routing",
    "transition",
]
