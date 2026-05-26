"""Candidate store — Protocol + an in-memory reference implementation.

The store holds :class:`ontology_mem.models.ReviewRecord` rows, keyed
by candidate id and partitioned by tenant. Concrete adapters (SQLite,
Postgres, Redis) implement the same Protocol so the pipeline never
binds to a specific backend.

Tenant isolation invariant (the SaaS red-line — see ``docs/spec-phase1.md``):

    Every read/list method requires a ``user_id``. There is no
    cross-tenant escape hatch. ``InMemoryCandidateStore`` enforces
    this in its filter logic; production adapters MUST do the same
    in their SQL.
"""

from __future__ import annotations

from threading import RLock
from typing import Iterable, Protocol, runtime_checkable

from ..models import ReviewRecord, ReviewStatus, Route


@runtime_checkable
class CandidateStore(Protocol):
    """Persistence contract for review records.

    All methods take ``user_id`` for tenant scoping. The store MAY
    perform admin-scope reads internally (sweeps, audits), but those
    paths MUST be explicitly named — never via ``user_id=None``.
    """

    def put(self, record: ReviewRecord) -> None:
        """Insert or overwrite. Idempotent by ``candidate.id``."""
        ...

    def get(self, user_id: str, candidate_id: str) -> ReviewRecord | None:
        ...

    def list(
        self,
        user_id: str,
        *,
        route: Route | None = None,
        status: ReviewStatus | None = None,
        statuses: Iterable[ReviewStatus] | None = None,
        limit: int = 100,
    ) -> list[ReviewRecord]:
        """Newest-first list for a tenant. Returns at most ``limit`` rows."""
        ...

    def delete(self, user_id: str, candidate_id: str) -> bool:
        """Hard-delete. Tests use this; production should prefer
        ``demote`` via the state machine and keep the row."""
        ...


class InMemoryCandidateStore:
    """Reference implementation backed by a dict.

    Safe for single-process use; not safe across worker boundaries.
    Concrete adapters should preserve the same semantics — especially
    the strict tenant filter — and add their own concurrency story.
    """

    def __init__(self) -> None:
        # Two-level keying: (user_id, candidate_id) -> ReviewRecord.
        self._records: dict[tuple[str, str], ReviewRecord] = {}
        self._lock = RLock()

    def put(self, record: ReviewRecord) -> None:
        key = (record.candidate.user_id, record.candidate.id)
        with self._lock:
            self._records[key] = record

    def get(self, user_id: str, candidate_id: str) -> ReviewRecord | None:
        if not user_id:
            raise ValueError("get() requires a non-empty user_id (tenant red-line)")
        with self._lock:
            return self._records.get((user_id, candidate_id))

    def list(
        self,
        user_id: str,
        *,
        route: Route | None = None,
        status: ReviewStatus | None = None,
        statuses: Iterable[ReviewStatus] | None = None,
        limit: int = 100,
    ) -> list[ReviewRecord]:
        if not user_id:
            raise ValueError("list() requires a non-empty user_id (tenant red-line)")
        status_set: set[ReviewStatus] | None = None
        if statuses is not None:
            status_set = set(statuses)
        if status is not None:
            status_set = (status_set or set()) | {status}
        with self._lock:
            rows = [
                r for (uid, _cid), r in self._records.items() if uid == user_id
            ]
        if route is not None:
            rows = [r for r in rows if r.route_verdict and r.route_verdict.route == route]
        if status_set is not None:
            rows = [r for r in rows if r.status in status_set]
        rows.sort(key=lambda r: r.updated_at, reverse=True)
        return rows[:limit]

    def delete(self, user_id: str, candidate_id: str) -> bool:
        if not user_id:
            raise ValueError("delete() requires a non-empty user_id (tenant red-line)")
        with self._lock:
            return self._records.pop((user_id, candidate_id), None) is not None

    # ── Test affordances ──────────────────────────────────────────────

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)


__all__ = [
    "CandidateStore",
    "InMemoryCandidateStore",
]
