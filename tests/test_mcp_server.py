"""Tests for the Ontology-Mem MCP server.

Exercises each tool through ``mcp.call_tool`` (the same code path the
JSON-RPC transport uses) against an in-memory Pipeline. No actual
transport is involved; this is in-process round-trip testing.

Tests intentionally do NOT cover the lifespan of a real stdio server
— that path is verified by ``mcp.run(transport='stdio')`` itself.
"""

from __future__ import annotations

import json

import pytest

from ontology_mem import Pipeline
from ontology_mem.mcp.server import build_server


def _result_dict(call_result) -> dict | list:
    """Extract the structured return from a FastMCP call_tool result.

    FastMCP returns ``(content_list, structured_dict)``. For tools
    that return a list, the structured dict wraps the value as
    ``{"result": [...]}`` per JSON-RPC convention. Unwrap that here.
    """
    structured = None
    if isinstance(call_result, tuple) and len(call_result) >= 2:
        structured = call_result[1]
    elif hasattr(call_result, "structured_content"):
        structured = call_result.structured_content
    elif hasattr(call_result, "structuredContent"):
        structured = call_result.structuredContent

    if structured is not None:
        # FastMCP wraps non-dict returns in {"result": ...}; unwrap.
        if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
            return structured["result"]
        return structured

    # Fall back to text content (e.g. list of TextContent blocks).
    content = call_result[0] if isinstance(call_result, tuple) else call_result
    content = getattr(content, "content", None) or content
    if isinstance(content, list) and content:
        first = content[0]
        text = getattr(first, "text", None)
        if text is not None:
            return json.loads(text)
    raise AssertionError(f"unexpected call_tool result shape: {call_result!r}")


@pytest.fixture
def server():
    pipe = Pipeline()  # in-memory store + ledger
    return build_server(pipe), pipe


async def _call(server, name: str, **args):
    return _result_dict(await server.call_tool(name, args))


@pytest.mark.asyncio
async def test_tool_inventory(server) -> None:
    srv, _ = server
    tools = await srv.list_tools()
    names = {t.name for t in tools}
    assert names == {
        "ingest_candidate",
        "list_review_queue",
        "recall_context",
        "verify",
        "reject",
        "promote",
        "get_history",
    }


@pytest.mark.asyncio
async def test_ingest_returns_verified_for_user_preference(server) -> None:
    srv, _ = server
    result = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        content="I prefer terse responses",
    )
    assert result["status"] == "verified"
    assert result["route_verdict"]["route"] == "memory"


@pytest.mark.asyncio
async def test_ingest_agent_origin_blocks_auto_route(server) -> None:
    srv, _ = server
    result = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        content="I prefer terse responses",
        origin_role="agent",
    )
    # Agent-origin candidates can't auto-route to memory; gate
    # downgrades them to needs_review.
    assert result["status"] == "needs_review"


@pytest.mark.asyncio
async def test_ingest_then_list_review_queue(server) -> None:
    srv, _ = server
    await _call(srv, "ingest_candidate", user_id="alice", content="I prefer terse responses")
    await _call(srv, "ingest_candidate", user_id="alice", title="net income", kind="concept")
    rows = await _call(srv, "list_review_queue", user_id="alice")
    assert len(rows) == 2
    assert {r["candidate"]["user_id"] for r in rows} == {"alice"}


@pytest.mark.asyncio
async def test_list_review_queue_filters_by_status(server) -> None:
    srv, _ = server
    await _call(srv, "ingest_candidate", user_id="alice", content="I prefer terse responses")
    await _call(srv, "ingest_candidate", user_id="alice", title="net income", kind="concept")
    verified = await _call(srv, "list_review_queue", user_id="alice", status="verified")
    cc = await _call(srv, "list_review_queue", user_id="alice", status="conflict_checked")
    assert all(r["status"] == "verified" for r in verified)
    assert all(r["status"] == "conflict_checked" for r in cc)
    assert verified, "memory-route candidate should auto-verify"
    assert cc, "ontology-route candidate should land in conflict_checked"


@pytest.mark.asyncio
async def test_recall_context_returns_three_layers(server) -> None:
    srv, _ = server
    await _call(srv, "ingest_candidate", user_id="alice", content="I prefer terse responses")
    await _call(srv, "ingest_candidate", user_id="alice", title="net income", kind="concept")
    bundle = await _call(srv, "recall_context", user_id="alice", query="terse")
    assert bundle["query"] == "terse"
    assert "verified" in bundle and "needs_review" in bundle
    assert "recent_decisions" in bundle
    assert bundle["verified_count"] == 1
    # The matched candidate should be in 'verified'
    titles = [r["candidate"]["content"] for r in bundle["verified"]]
    assert any("terse" in (t or "").lower() for t in titles)


@pytest.mark.asyncio
async def test_verify_refuses_conflict_without_override(server) -> None:
    srv, pipe = server
    # Ingest an ontology candidate with a conflict.
    ingested = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        title="A",
        kind="concept",
        edges=[{"type": "same_as", "target": "B"}],
        content="ROE comparisons across A and B",
    )
    cid = ingested["candidate"]["id"]
    # Manually inject a constraint so the conflict detector trips —
    # easier to set up via the pipeline directly than via MCP.
    constraints = [{
        "edge_type": "not_same_as",
        "source_name": "A",
        "target_name": "B",
        "source_aliases": [],
        "target_aliases": [],
        "id": "c1",
    }]
    # Re-ingest with constraints to set a conflict verdict (the first
    # ingest used no constraints, so we directly verify the override
    # path with a fresh tenant).
    pipe2 = Pipeline()
    srv2 = build_server(pipe2)
    # Use ingest via Pipeline directly to attach constraints.
    from ontology_mem import Candidate, CandidateKind, Edge as EdgeModel

    rec = pipe2.ingest(
        Candidate(
            user_id="alice",
            title="A",
            kind=CandidateKind.CONCEPT,
            edges=[EdgeModel(type="same_as", target="B")],
            content="ROE comparisons across A and B",
        ),
        constraints=constraints,
    )
    cid2 = rec.candidate.id

    # Without override — must fail.
    with pytest.raises(Exception):  # IllegalTransition or wrapper
        await _call(
            srv2,
            "verify",
            user_id="alice",
            candidate_id=cid2,
            reviewer="admin",
        )

    # With override — must succeed.
    result = await _call(
        srv2,
        "verify",
        user_id="alice",
        candidate_id=cid2,
        reviewer="admin",
        override_conflict=True,
    )
    assert result["status"] == "verified"


@pytest.mark.asyncio
async def test_reject_keeps_row_and_records_reason(server) -> None:
    srv, _ = server
    ingested = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        title="net income",
        kind="concept",
    )
    cid = ingested["candidate"]["id"]
    rejected = await _call(
        srv,
        "reject",
        user_id="alice",
        candidate_id=cid,
        reviewer="admin",
        reason="duplicate of #42",
    )
    assert rejected["status"] == "rejected"
    assert rejected["decision_reason"] == "duplicate of #42"
    # Row is kept in the store
    rows = await _call(srv, "list_review_queue", user_id="alice", status="rejected")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_promote_after_verify(server) -> None:
    srv, _ = server
    ingested = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        content="I prefer terse responses",
    )
    cid = ingested["candidate"]["id"]
    promoted = await _call(srv, "promote", user_id="alice", candidate_id=cid, reviewer="admin")
    assert promoted["status"] == "promoted"


@pytest.mark.asyncio
async def test_get_history_returns_ledger_events(server) -> None:
    srv, _ = server
    ingested = await _call(
        srv,
        "ingest_candidate",
        user_id="alice",
        content="I prefer terse responses",
    )
    cid = ingested["candidate"]["id"]
    events = await _call(srv, "get_history", user_id="alice", candidate_id=cid)
    assert len(events) >= 2
    actions = {e["action"] for e in events}
    assert "ingest" in actions
    assert "route" in actions


@pytest.mark.asyncio
async def test_tenant_isolation_across_users(server) -> None:
    srv, _ = server
    a = await _call(srv, "ingest_candidate", user_id="alice", content="I prefer terse responses")
    b = await _call(srv, "ingest_candidate", user_id="bob", content="I want long-form responses")
    alice_rows = await _call(srv, "list_review_queue", user_id="alice")
    bob_rows = await _call(srv, "list_review_queue", user_id="bob")
    assert {r["candidate"]["user_id"] for r in alice_rows} == {"alice"}
    assert {r["candidate"]["user_id"] for r in bob_rows} == {"bob"}
    # Recall from alice's perspective doesn't see bob's data.
    alice_bundle = await _call(srv, "recall_context", user_id="alice", query="long-form")
    assert alice_bundle["verified_count"] == 0
