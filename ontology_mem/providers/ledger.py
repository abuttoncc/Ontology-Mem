"""Append-only action ledger.

The ledger is the substrate that makes "demote, don't delete" workable
(see reflections in the practice docs). The candidate-review row holds
mutable status; every transition writes an immutable :class:`LedgerEvent`.

A ledger event answers four questions, all forensic:

1. **What** changed: ``action`` (e.g. ``"verify"``, ``"reject"``,
   ``"promote"``, ``"route"``, ``"detect_conflicts"``) and the
   from/to status pair.
2. **Why**: ``reason`` plus the verdict payloads.
3. **Who**: ``actor`` (the reviewer or system component).
4. **When**: ``created_at``.

The in-memory adapter is fine for tests and dev. Production adapters
should go to a write-ahead log or a Postgres append-only table.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Protocol, runtime_checkable
import uuid

from ..models import ReviewStatus


@dataclass(frozen=True)
class LedgerEvent:
    """One immutable line in the ledger."""

    action: str
    candidate_id: str
    user_id: str
    actor: str
    from_status: ReviewStatus | None = None
    to_status: ReviewStatus | None = None
    payload: dict = field(default_factory=dict)
    reason: str | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )

    def to_dict(self) -> dict:
        d = asdict(self)
        d["from_status"] = self.from_status.value if self.from_status else None
        d["to_status"] = self.to_status.value if self.to_status else None
        d["created_at"] = self.created_at.isoformat()
        return d


@runtime_checkable
class ActionLedger(Protocol):
    """Append-only ledger contract."""

    def append(self, event: LedgerEvent) -> None:
        """Persist an event. MUST NOT mutate or overwrite prior events."""
        ...

    def history(
        self,
        *,
        user_id: str,
        candidate_id: str | None = None,
        limit: int = 200,
    ) -> list[LedgerEvent]:
        """Return events for a tenant, newest-first."""
        ...


class InMemoryActionLedger:
    """List-backed reference implementation. Single-process only.

    The list is intentionally append-only — there is no public mutate
    or remove method. Tests that need a fresh ledger should construct
    a new instance rather than calling ``clear()``.
    """

    def __init__(self) -> None:
        self._events: list[LedgerEvent] = []
        self._lock = RLock()

    def append(self, event: LedgerEvent) -> None:
        with self._lock:
            self._events.append(event)

    def history(
        self,
        *,
        user_id: str,
        candidate_id: str | None = None,
        limit: int = 200,
    ) -> list[LedgerEvent]:
        if not user_id:
            raise ValueError(
                "history() requires a non-empty user_id (tenant red-line)",
            )
        with self._lock:
            events = [
                e for e in self._events
                if e.user_id == user_id
                and (candidate_id is None or e.candidate_id == candidate_id)
            ]
        events.sort(key=lambda e: e.created_at, reverse=True)
        return events[:limit]

    # ── Affordances for tests / debugging ─────────────────────────────

    def all_events(self) -> list[LedgerEvent]:
        """Return a snapshot of every event in append order.

        Useful for tests asserting full history; production callers
        should use ``history()`` with explicit tenant scoping.
        """
        with self._lock:
            return list(self._events)


__all__ = [
    "ActionLedger",
    "InMemoryActionLedger",
    "LedgerEvent",
]
