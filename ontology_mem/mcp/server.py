"""MCP server exposing the Ontology-Mem pipeline.

Seven tools, ordered roughly by frequency of use:

  ingest_candidate    — main entry; runs the full route/conflict/state pipeline
  list_review_queue   — browse pending review items
  recall_context      — keyword search across verified entries (plus surfaces
                        the queue counts that share the search terms)
  verify              — promote a candidate to VERIFIED
  reject              — drop a candidate with a reason (kept in store)
  promote             — escalate VERIFIED → PROMOTED
  get_history         — ledger history for a tenant or specific candidate

All tools take ``user_id`` as their first argument — there is no
admin-scope global path on the MCP surface.

The server is built around a process-global :class:`Pipeline` opened
against a SQLite path. The same DB file can be opened by other
ontology-mem callers (the SQLite WAL journal lets multiple readers
coexist with one writer).
"""

from __future__ import annotations

import logging
import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..models import (
    Candidate,
    CandidateKind,
    Edge,
    OriginRole,
    ReviewStatus,
    Route,
)
from ..pipeline import Pipeline
from ..providers.sqlite import SQLiteActionLedger, SQLiteCandidateStore

logger = logging.getLogger("ontology_mem.mcp")


# ── Pipeline construction ────────────────────────────────────────────


def _build_pipeline_from_env() -> Pipeline:
    """Open SQLite store + ledger from env vars and wire a Pipeline.

    Optionally attaches a DeepSeek LLM fallback when
    ``ONTOLOGY_MEM_ENABLE_LLM_FALLBACK=1`` and an API key is set in
    the environment (any of the names recognised by
    :func:`DeepSeekFallback`).
    """
    db_path = os.environ.get("ONTOLOGY_MEM_DB_PATH", "ontology_mem.db")
    actor = os.environ.get("ONTOLOGY_MEM_ACTOR", "ontology_mem_mcp")

    store = SQLiteCandidateStore(db_path)
    # Sharing the connection keeps audit + state in one file with
    # one writer — the natural single-tenant single-topic layout.
    ledger = SQLiteActionLedger(connection=store._conn)

    llm_fallback = None
    if os.environ.get("ONTOLOGY_MEM_ENABLE_LLM_FALLBACK", "").strip() == "1":
        try:
            from ..providers.deepseek import DeepSeekFallback

            llm_fallback = DeepSeekFallback()
            logger.info("LLM fallback attached (DeepSeekFallback)")
        except (ImportError, ValueError) as e:
            logger.warning("LLM fallback requested but not available: %s", e)

    return Pipeline(
        store=store,
        ledger=ledger,
        llm_fallback=llm_fallback,
        actor=actor,
    )


# ── FastMCP server ───────────────────────────────────────────────────


def build_server(pipeline: Pipeline | None = None) -> FastMCP:
    """Construct the MCP server, registering all seven tools.

    Tests pass in a custom ``pipeline`` to use an in-memory store and
    a controlled ledger. Production callers pass ``None`` to use the
    env-configured SQLite pipeline.
    """
    pipe = pipeline if pipeline is not None else _build_pipeline_from_env()
    mcp = FastMCP(
        "ontology-mem",
        instructions=(
            "Ontology-Mem governance layer. Use these tools to route, "
            "review, and promote knowledge candidates before they "
            "become part of an agent's long-term memory. "
            "Every operation is tenant-scoped via user_id — there is "
            "no admin-global path on this surface."
        ),
    )

    # ── ingest_candidate ─────────────────────────────────────────────

    @mcp.tool()
    def ingest_candidate(
        user_id: str,
        content: str = "",
        title: str = "",
        kind: str = "unknown",
        origin_role: str = "user",
        aliases: list[str] | None = None,
        edges: list[dict[str, str]] | None = None,
        team_id: str | None = None,
        confidence: float = 0.0,
    ) -> dict[str, Any]:
        """Route a new candidate through the governance pipeline.

        Args:
            user_id: tenant id (required, non-empty).
            content: free-form body of the candidate.
            title: short label / surface form.
            kind: one of concept | entity | metric | claim | relation | note | unknown.
            origin_role: one of user | agent | extractor | system. Agent-coined
                candidates are downgraded from memory/fact routes to needs_review.
            aliases: alternate surface forms.
            edges: list of ``{"type": ..., "target": ...}`` dicts.
            team_id: optional team scope.
            confidence: optional self-reported confidence (0..1).

        Returns the final ReviewRecord as a dict (status, route, verdicts, etc.).
        """
        candidate = Candidate(
            user_id=user_id,
            title=title,
            content=content,
            kind=CandidateKind(kind),
            origin_role=OriginRole(origin_role),
            aliases=list(aliases or []),
            edges=[Edge(type=e["type"], target=e["target"]) for e in (edges or [])],
            team_id=team_id,
            confidence=float(confidence),
        )
        record = pipe.ingest(candidate)
        return record.to_dict()

    # ── list_review_queue ────────────────────────────────────────────

    @mcp.tool()
    def list_review_queue(
        user_id: str,
        status: str | None = None,
        route: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List review records for a tenant, newest-first.

        Args:
            user_id: tenant id (required).
            status: filter by review status (proposed | routed |
                conflict_checked | needs_review | verified | rejected |
                promoted | superseded | demoted).
            route: filter by route (ontology | fact | evidence | memory |
                needs_review | discard).
            limit: max records to return (default 50).
        """
        records = pipe.store.list(
            user_id,
            status=ReviewStatus(status) if status else None,
            route=Route(route) if route else None,
            limit=limit,
        )
        return [r.to_dict() for r in records]

    # ── recall_context ───────────────────────────────────────────────

    @mcp.tool()
    def recall_context(
        user_id: str,
        query: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search verified+promoted entries by surface-text overlap with ``query``.

        Returns a bundle with three layers:

        * ``verified``   — ReviewRecord dicts for verified/promoted candidates
                           whose surface text overlaps ``query``.
        * ``needs_review`` — record dicts for items currently in needs_review.
                             Lets the agent flag "there's a pending answer".
        * ``recent_decisions`` — last few ledger events involving any matched
                                  candidate, so the agent can quote
                                  "you decided X on date Y".

        Search is case-insensitive substring over title + content + aliases.
        Phase 2 keeps it simple; future versions may add embeddings or
        graph-walks. ``limit`` caps each layer independently.
        """
        query_lower = (query or "").strip().lower()
        verified_records = pipe.store.list(
            user_id,
            statuses=[ReviewStatus.VERIFIED, ReviewStatus.PROMOTED],
            limit=500,  # we'll re-filter and cap below
        )
        pending_records = pipe.store.list(
            user_id,
            statuses=[ReviewStatus.NEEDS_REVIEW, ReviewStatus.CONFLICT_CHECKED],
            limit=500,
        )

        def _matches(r) -> bool:
            if not query_lower:
                return True
            hay = r.candidate.surface_text.lower()
            return query_lower in hay

        verified_hits = [r for r in verified_records if _matches(r)][:limit]
        pending_hits = [r for r in pending_records if _matches(r)][:limit]

        # Recent ledger events for any of the matched candidates.
        recent_decisions: list[dict[str, Any]] = []
        seen_ids = {r.candidate.id for r in verified_hits + pending_hits}
        for cid in list(seen_ids)[:limit]:
            events = pipe.ledger.history(user_id=user_id, candidate_id=cid, limit=5)
            recent_decisions.extend(e.to_dict() for e in events)

        return {
            "query": query,
            "verified_count": len(verified_hits),
            "pending_count": len(pending_hits),
            "verified": [r.to_dict() for r in verified_hits],
            "needs_review": [r.to_dict() for r in pending_hits],
            "recent_decisions": recent_decisions[: limit * 2],
        }

    # ── verify ───────────────────────────────────────────────────────

    @mcp.tool()
    def verify(
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str = "",
        override_conflict: bool = False,
    ) -> dict[str, Any]:
        """Promote a candidate's status to VERIFIED.

        Refuses to verify a candidate whose conflict_verdict is at the
        CONFLICT level unless ``override_conflict=True``. Mirrors the
        parent product's HTTP 409 override pattern.
        """
        record = pipe.verify(
            user_id=user_id,
            candidate_id=candidate_id,
            reviewer=reviewer,
            reason=reason or None,
            override_conflict=override_conflict,
        )
        return record.to_dict()

    # ── reject ───────────────────────────────────────────────────────

    @mcp.tool()
    def reject(
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str,
    ) -> dict[str, Any]:
        """Reject a candidate with a reason. Row is kept (archive, not delete)."""
        record = pipe.reject(
            user_id=user_id,
            candidate_id=candidate_id,
            reviewer=reviewer,
            reason=reason,
        )
        return record.to_dict()

    # ── promote ──────────────────────────────────────────────────────

    @mcp.tool()
    def promote(
        user_id: str,
        candidate_id: str,
        reviewer: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Escalate a VERIFIED candidate to PROMOTED scope.

        In the OSS framework, ``promoted`` indicates the candidate is
        part of the canonical layer. Downstream consumers can choose
        to surface only promoted records in their default recall view.
        """
        record = pipe.promote(
            user_id=user_id,
            candidate_id=candidate_id,
            reviewer=reviewer,
            reason=reason or None,
        )
        return record.to_dict()

    # ── get_history ──────────────────────────────────────────────────

    @mcp.tool()
    def get_history(
        user_id: str,
        candidate_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return ledger events for a tenant, newest-first.

        Optionally filter to a single ``candidate_id`` to see the full
        lifecycle of one row.
        """
        events = pipe.ledger.history(
            user_id=user_id,
            candidate_id=candidate_id,
            limit=limit,
        )
        return [e.to_dict() for e in events]

    return mcp


# ── Entry points ─────────────────────────────────────────────────────


def run_stdio() -> None:
    """Run the server over stdio. Called by ``python -m ontology_mem.mcp``."""
    server = build_server()
    server.run(transport="stdio")


__all__ = ["build_server", "run_stdio"]
