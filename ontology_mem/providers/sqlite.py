"""SQLite-backed CandidateStore + ActionLedger implementations.

Persistent, single-process, zero-extra-dependency adapters that
satisfy the same Protocols as the in-memory references.

Phase 2a in the open-source extraction roadmap. Adds:

* cross-restart persistence — survives a process exit
* one file per tenant (or per topic, depending on how the caller
  chooses to slice their wikis)
* the same multi-tenant strict ``user_id`` requirement on every read

Design notes:

* Schema is in this module (no separate DDL file) — keep the OSS
  install footprint small. The DDL is idempotent (``CREATE TABLE IF
  NOT EXISTS``), safe to call on every open.
* JSON columns hold the polymorphic payloads (Candidate, RouteVerdict,
  ConflictVerdict). The status column is denormalised for fast filter.
* Append-only ledger: the only allowed write is ``INSERT``; there is
  no public ``UPDATE`` or ``DELETE`` method on the ledger.
* Concurrency: a single ``sqlite3.Connection`` with
  ``check_same_thread=False`` plus an ``RLock`` guards every
  operation. Good enough for Phase 2; production backagents that
  need parallelism should swap in Postgres later.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Iterable, Iterator

from ..models import (
    Candidate,
    CandidateKind,
    ConflictVerdict,
    Edge,
    OriginRole,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
)
from .ledger import LedgerEvent
from .store import CandidateStore


# ── Schema ────────────────────────────────────────────────────────────


_SCHEMA = """\
CREATE TABLE IF NOT EXISTS candidate_reviews (
    id                    TEXT PRIMARY KEY,
    user_id               TEXT NOT NULL,
    status                TEXT NOT NULL,
    route                 TEXT,
    candidate_json        TEXT NOT NULL,
    route_verdict_json    TEXT,
    conflict_verdict_json TEXT,
    reviewer              TEXT,
    decision_reason       TEXT,
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cr_user_status
    ON candidate_reviews (user_id, status);
CREATE INDEX IF NOT EXISTS idx_cr_user_route
    ON candidate_reviews (user_id, route);
CREATE INDEX IF NOT EXISTS idx_cr_updated
    ON candidate_reviews (updated_at DESC);

CREATE TABLE IF NOT EXISTS ledger_events (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    candidate_id  TEXT NOT NULL,
    action        TEXT NOT NULL,
    actor         TEXT NOT NULL,
    from_status   TEXT,
    to_status     TEXT,
    payload_json  TEXT NOT NULL DEFAULT '{}',
    reason        TEXT,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_le_user_candidate_time
    ON ledger_events (user_id, candidate_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_le_user_action_time
    ON ledger_events (user_id, action, created_at DESC);
"""


# ── Helpers ───────────────────────────────────────────────────────────


def _serialise_candidate(c: Candidate) -> str:
    """JSON-serialise a Candidate. Round-trips via _deserialise_candidate."""
    return json.dumps(c.to_dict(), ensure_ascii=False)


def _deserialise_candidate(blob: str) -> Candidate:
    data = json.loads(blob)
    # Re-hydrate; Candidate.__post_init__ accepts string enums.
    edges = [Edge(type=e["type"], target=e["target"]) for e in data.get("edges", [])]
    return Candidate(
        user_id=data["user_id"],
        title=data.get("title", ""),
        content=data.get("content", ""),
        kind=CandidateKind(data.get("kind", "unknown")),
        origin_role=OriginRole(data.get("origin_role", "user")),
        aliases=list(data.get("aliases", [])),
        edges=edges,
        team_id=data.get("team_id"),
        source_refs=list(data.get("source_refs", [])),
        confidence=float(data.get("confidence", 0.0)),
        id=data["id"],
        created_at=_parse_dt(data["created_at"]),
    )


def _serialise_route_verdict(v: RouteVerdict | None) -> str | None:
    return json.dumps(v.to_dict(), ensure_ascii=False) if v else None


def _deserialise_route_verdict(blob: str | None) -> RouteVerdict | None:
    if not blob:
        return None
    data = json.loads(blob)
    return RouteVerdict(
        route=Route(data["route"]),
        confidence=float(data["confidence"]),
        reasons=list(data.get("reasons", [])),
        decided_by=data.get("decided_by", "deterministic"),
    )


def _serialise_conflict_verdict(v: ConflictVerdict | None) -> str | None:
    return json.dumps(v.to_dict(), ensure_ascii=False) if v else None


def _deserialise_conflict_verdict(blob: str | None) -> ConflictVerdict | None:
    if not blob:
        return None
    data = json.loads(blob)
    # ConflictVerdict.__post_init__ already accepts string enums and
    # dict violations through dataclass instantiation, but we need to
    # reconstruct Violation instances explicitly.
    from ..models import ConflictVerdictLevel, RecommendedAction, Severity, Violation

    violations = [
        Violation(
            rule=str(vd["rule"]),
            severity=Severity(vd["severity"]),
            detail=str(vd["detail"]),
            evidence=list(vd.get("evidence", [])),
        )
        for vd in data.get("violations", [])
    ]
    return ConflictVerdict(
        level=ConflictVerdictLevel(data["level"]),
        severity=Severity(data["severity"]),
        violations=violations,
        authority_hits=list(data.get("authority_hits", [])),
        recommended_action=RecommendedAction(data["recommended_action"]),
    )


def _parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _row_to_record(row: sqlite3.Row) -> ReviewRecord:
    return ReviewRecord(
        candidate=_deserialise_candidate(row["candidate_json"]),
        status=ReviewStatus(row["status"]),
        route_verdict=_deserialise_route_verdict(row["route_verdict_json"]),
        conflict_verdict=_deserialise_conflict_verdict(row["conflict_verdict_json"]),
        reviewer=row["reviewer"],
        decision_reason=row["decision_reason"],
        updated_at=_parse_dt(row["updated_at"]),
    )


# ── Adapter ───────────────────────────────────────────────────────────


class SQLiteCandidateStore(CandidateStore):
    """Persistent CandidateStore in a SQLite file.

    Pass ``db_path=":memory:"`` for an in-process database — useful in
    tests where you want SQLite semantics without leaving a file
    behind.

    Path-based stores use WAL journal mode and ``synchronous=NORMAL``
    for a reasonable durability/throughput compromise on a single
    writer.
    """

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        self._lock = RLock()
        self._conn = self._connect(self._db_path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    @staticmethod
    def _connect(db_path: str) -> sqlite3.Connection:
        conn = sqlite3.connect(
            db_path,
            check_same_thread=False,
            isolation_level=None,  # autocommit; we manage transactions
        )
        conn.row_factory = sqlite3.Row
        if db_path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "SQLiteCandidateStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── CandidateStore Protocol ───────────────────────────────────────

    def put(self, record: ReviewRecord) -> None:
        if not record.candidate.user_id:
            raise ValueError("put() requires record.candidate.user_id (tenant red-line)")
        with self._lock, self._txn() as cur:
            cur.execute(
                """\
                INSERT INTO candidate_reviews
                    (id, user_id, status, route, candidate_json,
                     route_verdict_json, conflict_verdict_json,
                     reviewer, decision_reason, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    user_id               = excluded.user_id,
                    status                = excluded.status,
                    route                 = excluded.route,
                    candidate_json        = excluded.candidate_json,
                    route_verdict_json    = excluded.route_verdict_json,
                    conflict_verdict_json = excluded.conflict_verdict_json,
                    reviewer              = excluded.reviewer,
                    decision_reason       = excluded.decision_reason,
                    updated_at            = excluded.updated_at
                """,
                (
                    record.candidate.id,
                    record.candidate.user_id,
                    record.status.value,
                    record.route_verdict.route.value if record.route_verdict else None,
                    _serialise_candidate(record.candidate),
                    _serialise_route_verdict(record.route_verdict),
                    _serialise_conflict_verdict(record.conflict_verdict),
                    record.reviewer,
                    record.decision_reason,
                    record.updated_at.isoformat(),
                ),
            )

    def get(self, user_id: str, candidate_id: str) -> ReviewRecord | None:
        if not user_id:
            raise ValueError("get() requires a non-empty user_id (tenant red-line)")
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM candidate_reviews WHERE id = ? AND user_id = ?",
                (candidate_id, user_id),
            )
            row = cur.fetchone()
        return _row_to_record(row) if row else None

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

        status_filter: set[str] = set()
        if statuses is not None:
            status_filter |= {s.value for s in statuses}
        if status is not None:
            status_filter.add(status.value)

        clauses = ["user_id = ?"]
        params: list[object] = [user_id]
        if route is not None:
            clauses.append("route = ?")
            params.append(route.value)
        if status_filter:
            placeholders = ", ".join(["?"] * len(status_filter))
            clauses.append(f"status IN ({placeholders})")
            params.extend(sorted(status_filter))

        sql = (
            "SELECT * FROM candidate_reviews "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC LIMIT ?"
        )
        params.append(int(limit))

        with self._lock:
            cur = self._conn.execute(sql, params)
            rows = cur.fetchall()
        return [_row_to_record(r) for r in rows]

    def delete(self, user_id: str, candidate_id: str) -> bool:
        if not user_id:
            raise ValueError("delete() requires a non-empty user_id (tenant red-line)")
        with self._lock, self._txn() as cur:
            cur.execute(
                "DELETE FROM candidate_reviews WHERE id = ? AND user_id = ?",
                (candidate_id, user_id),
            )
            return cur.rowcount > 0

    # ── Helpers ───────────────────────────────────────────────────────

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Cursor]:
        cur = self._conn.cursor()
        cur.execute("BEGIN IMMEDIATE;")
        try:
            yield cur
            cur.execute("COMMIT;")
        except Exception:
            cur.execute("ROLLBACK;")
            raise

    # ── Test affordances ──────────────────────────────────────────────

    def __len__(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM candidate_reviews")
            return int(cur.fetchone()[0])


class SQLiteActionLedger:
    """Append-only ledger on top of SQLite.

    Public API only exposes ``append`` and ``history``; there is no
    method to mutate or delete prior events. To enforce this at the
    storage layer too, callers may wrap an instance in their own
    permission boundary.

    Can share the same underlying connection as a
    :class:`SQLiteCandidateStore` (pass ``connection=store._conn``),
    or open its own. Sharing keeps audit + state colocated.
    """

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        if connection is not None:
            self._owns_conn = False
            self._conn = connection
        else:
            self._owns_conn = True
            self._conn = sqlite3.connect(
                str(db_path),
                check_same_thread=False,
                isolation_level=None,
            )
            self._conn.row_factory = sqlite3.Row
            if str(db_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._lock = RLock()
        # Ensure schema regardless of who created the connection — it's
        # idempotent.
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._owns_conn:
                self._conn.close()

    def __enter__(self) -> "SQLiteActionLedger":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── ActionLedger Protocol ─────────────────────────────────────────

    def append(self, event: LedgerEvent) -> None:
        if not event.user_id:
            raise ValueError("append() requires event.user_id (tenant red-line)")
        with self._lock:
            self._conn.execute(
                """\
                INSERT INTO ledger_events
                    (id, user_id, candidate_id, action, actor,
                     from_status, to_status, payload_json, reason,
                     created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.user_id,
                    event.candidate_id,
                    event.action,
                    event.actor,
                    event.from_status.value if event.from_status else None,
                    event.to_status.value if event.to_status else None,
                    json.dumps(event.payload, ensure_ascii=False),
                    event.reason,
                    event.created_at.isoformat(),
                ),
            )

    def history(
        self,
        *,
        user_id: str,
        candidate_id: str | None = None,
        limit: int = 200,
    ) -> list[LedgerEvent]:
        if not user_id:
            raise ValueError("history() requires a non-empty user_id (tenant red-line)")
        clauses = ["user_id = ?"]
        params: list[object] = [user_id]
        if candidate_id is not None:
            clauses.append("candidate_id = ?")
            params.append(candidate_id)
        sql = (
            "SELECT * FROM ledger_events "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC LIMIT ?"
        )
        params.append(int(limit))
        with self._lock:
            cur = self._conn.execute(sql, params)
            rows = cur.fetchall()
        return [self._row_to_event(r) for r in rows]

    # ── Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> LedgerEvent:
        return LedgerEvent(
            action=row["action"],
            candidate_id=row["candidate_id"],
            user_id=row["user_id"],
            actor=row["actor"],
            from_status=ReviewStatus(row["from_status"]) if row["from_status"] else None,
            to_status=ReviewStatus(row["to_status"]) if row["to_status"] else None,
            payload=json.loads(row["payload_json"] or "{}"),
            reason=row["reason"],
            id=row["id"],
            created_at=_parse_dt(row["created_at"]),
        )

    def all_events(self) -> list[LedgerEvent]:
        """All events across tenants, newest-first. Admin / test only."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM ledger_events ORDER BY created_at DESC",
            )
            rows = cur.fetchall()
        return [self._row_to_event(r) for r in rows]


__all__ = [
    "SQLiteActionLedger",
    "SQLiteCandidateStore",
]
