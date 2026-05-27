"""Core data models.

The shapes here are the public API of Ontology-Mem. A consumer who only
imports ``ontology_mem.models`` has enough to construct a candidate,
inspect a verdict, and reason about review state without depending on
any provider implementation.

Design choices worth flagging because they differ from "just another
memory library":

* ``Candidate.origin_role`` distinguishes ``user``-stated content from
  ``agent``-inferred content from ``extractor``/``system`` content.
  Only ``user``-stated candidates may auto-route past review for the
  ``memory`` and ``fact`` routes. Agent-coined content always lands
  in ``needs_review`` regardless of how confident the gate is. This is
  the single non-obvious differentiator versus Mem0 / Letta / Zep.

* Every read path is multi-tenant by carrying a non-empty ``user_id``.
  This is enforced at the ``Candidate`` constructor — there is no
  "default tenant" escape hatch.

* Verdicts are dataclasses with ``to_dict()`` so they round-trip
  through JSON and stay debuggable in logs and audit ledgers.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class Route(str, Enum):
    """The six storage destinations a candidate can be routed to.

    The taxonomy is the framework. Adding routes here is a breaking
    change; the goal is to keep the set stable across recipes.
    """

    ONTOLOGY = "ontology"
    FACT = "fact"
    EVIDENCE = "evidence"
    MEMORY = "memory"
    NEEDS_REVIEW = "needs_review"
    DISCARD = "discard"


class OriginRole(str, Enum):
    """Who produced this candidate.

    The routing policy treats user-stated content differently from
    agent-coined content — only the former may auto-route past review
    on the ``memory`` and ``fact`` routes. Agent-coined content always
    parks in ``needs_review`` so a human (or rule) decides.
    """

    USER = "user"            # user typed it or explicitly accepted it
    AGENT = "agent"           # LLM-coined paraphrase or inference
    EXTRACTOR = "extractor"   # batch / pipeline tool output
    SYSTEM = "system"          # platform-managed (Dream, retroactive audit)


class CandidateKind(str, Enum):
    """Coarse shape of the candidate. Used by deterministic rules."""

    CONCEPT = "concept"
    ENTITY = "entity"
    METRIC = "metric"
    CLAIM = "claim"
    RELATION = "relation"
    NOTE = "note"
    UNKNOWN = "unknown"


class ReviewStatus(str, Enum):
    """The review state machine vertices.

    Valid transitions are encoded in ``ontology_mem.core.review``.
    """

    PROPOSED = "proposed"
    ROUTED = "routed"
    CONFLICT_CHECKED = "conflict_checked"
    NEEDS_REVIEW = "needs_review"
    VERIFIED = "verified"
    REJECTED = "rejected"
    PROMOTED = "promoted"
    SUPERSEDED = "superseded"
    DEMOTED = "demoted"


@dataclass
class Edge:
    """A directional assertion the candidate makes about other names."""

    type: str
    target: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Candidate:
    """One piece of content nominated for storage.

    The single required ingredient is ``user_id`` — there is no
    cross-tenant escape hatch in Ontology-Mem. Everything else has
    sensible defaults so unit tests and recipes can construct
    candidates inline.
    """

    user_id: str
    title: str = ""
    content: str = ""
    kind: CandidateKind = CandidateKind.UNKNOWN
    origin_role: OriginRole = OriginRole.USER
    aliases: list[str] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    team_id: str | None = None
    source_refs: list[dict] = field(default_factory=list)
    confidence: float = 0.0
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    created_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )

    def __post_init__(self) -> None:
        if not self.user_id:
            raise ValueError(
                "Candidate.user_id is required — Ontology-Mem has no "
                "cross-tenant escape hatch. Pass an explicit user_id "
                "(use 'system' only for platform-owned data).",
            )
        # Tolerate string inputs for the enum-shaped fields so callers
        # can pass plain JSON. Reject anything unknown loudly.
        if isinstance(self.kind, str):
            self.kind = CandidateKind(self.kind)
        if isinstance(self.origin_role, str):
            self.origin_role = OriginRole(self.origin_role)
        normalised_edges: list[Edge] = []
        for e in self.edges:
            if isinstance(e, Edge):
                normalised_edges.append(e)
            elif isinstance(e, dict):
                normalised_edges.append(
                    Edge(type=str(e.get("type", "")), target=str(e.get("target", ""))),
                )
            else:
                raise TypeError(f"unsupported edge entry: {e!r}")
        self.edges = normalised_edges

    @property
    def surface_text(self) -> str:
        """All text fields concatenated — what deterministic rules read."""
        return " ".join(
            [self.title, self.content, *self.aliases],
        ).strip()

    @property
    def names(self) -> set[str]:
        """Every surface form the candidate is known by."""
        out: set[str] = set()
        if self.title:
            out.add(self.title)
        for a in self.aliases:
            if a:
                out.add(a)
        if self.content:
            out.add(self.content[:40])
        return out

    def to_dict(self) -> dict:
        d = asdict(self)
        d["kind"] = self.kind.value
        d["origin_role"] = self.origin_role.value
        d["edges"] = [e.to_dict() for e in self.edges]
        d["created_at"] = self.created_at.isoformat()
        return d


# ── Verdicts ──────────────────────────────────────────────────────────


@dataclass
class RouteVerdict:
    """Where the gate thinks the candidate belongs, and why."""

    route: Route
    confidence: float
    reasons: list[str] = field(default_factory=list)
    decided_by: str = "deterministic"   # "deterministic" | "llm" | "llm_assisted"

    def __post_init__(self) -> None:
        if isinstance(self.route, str):
            self.route = Route(self.route)
        # Clamp confidence so callers can't accidentally pass 1.5 or -3.
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["route"] = self.route.value
        return d


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_SEVERITY_RANK: dict[Severity, int] = {
    Severity.LOW: 0,
    Severity.MEDIUM: 1,
    Severity.HIGH: 2,
}


def severity_rank(s: Severity) -> int:
    return _SEVERITY_RANK[s]


class ConflictVerdictLevel(str, Enum):
    PASS = "pass"
    WARN = "warn"
    NEEDS_REVIEW = "needs_review"
    CONFLICT = "conflict"


class RecommendedAction(str, Enum):
    PROMOTE = "promote"
    REVIEW = "review"
    SPLIT = "split"
    MERGE = "merge"
    REJECT = "reject"


@dataclass
class Violation:
    """One rule's complaint about a candidate."""

    rule: str
    severity: Severity
    detail: str
    evidence: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if isinstance(self.severity, str):
            self.severity = Severity(self.severity)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class ConflictVerdict:
    """Aggregated output of the conflict detector."""

    level: ConflictVerdictLevel
    severity: Severity
    violations: list[Violation] = field(default_factory=list)
    authority_hits: list[dict] = field(default_factory=list)
    recommended_action: RecommendedAction = RecommendedAction.REVIEW

    def __post_init__(self) -> None:
        if isinstance(self.level, str):
            self.level = ConflictVerdictLevel(self.level)
        if isinstance(self.severity, str):
            self.severity = Severity(self.severity)
        if isinstance(self.recommended_action, str):
            self.recommended_action = RecommendedAction(self.recommended_action)

    def to_dict(self) -> dict:
        return {
            "level": self.level.value,
            "severity": self.severity.value,
            "violations": [v.to_dict() for v in self.violations],
            "authority_hits": self.authority_hits,
            "recommended_action": self.recommended_action.value,
        }


# ── Stored review record ──────────────────────────────────────────────


@dataclass
class ReviewRecord:
    """A candidate plus everything the pipeline has decided about it.

    This is the row a store impl persists. The candidate stays
    immutable; verdicts and status accrete as the pipeline runs.
    """

    candidate: Candidate
    status: ReviewStatus = ReviewStatus.PROPOSED
    route_verdict: RouteVerdict | None = None
    conflict_verdict: ConflictVerdict | None = None
    reviewer: str | None = None
    decision_reason: str | None = None
    updated_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc),
    )

    def __post_init__(self) -> None:
        if isinstance(self.status, str):
            self.status = ReviewStatus(self.status)

    def to_dict(self) -> dict:
        return {
            "candidate": self.candidate.to_dict(),
            "status": self.status.value,
            "route_verdict": self.route_verdict.to_dict() if self.route_verdict else None,
            "conflict_verdict": self.conflict_verdict.to_dict() if self.conflict_verdict else None,
            "reviewer": self.reviewer,
            "decision_reason": self.decision_reason,
            "updated_at": self.updated_at.isoformat(),
        }


__all__ = [
    "Candidate",
    "CandidateKind",
    "ConflictVerdict",
    "ConflictVerdictLevel",
    "Edge",
    "OriginRole",
    "RecommendedAction",
    "ReviewRecord",
    "ReviewStatus",
    "Route",
    "RouteVerdict",
    "Severity",
    "Violation",
    "severity_rank",
]
