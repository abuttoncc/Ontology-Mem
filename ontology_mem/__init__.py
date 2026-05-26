"""Ontology-Mem — governance for long-term agent memory.

Public surface:

* :class:`Pipeline` — wire everything and call ``ingest(candidate)``.
* :class:`Candidate`, :class:`Route`, :class:`RouteVerdict`,
  :class:`ConflictVerdict`, :class:`ReviewStatus`, :class:`OriginRole`
  — the data shapes you'll use.
* :class:`RelevanceGate`, :class:`ConflictDetector` — bring your own
  lexicons and rules.
* :class:`InMemoryCandidateStore`, :class:`InMemoryActionLedger`,
  :class:`NullAuthority` — defaults usable without external services.

See ``examples/`` and ``docs/spec-phase1.md`` for the contract.
"""

from .core.conflict_detector import (
    AuthorityProvider,
    ConflictDetector,
    Constraint,
    default_detector,
    detect_conflicts,
)
from .core.relevance_gate import (
    LLMFallback,
    RelevanceGate,
    default_gate,
    route_candidate,
)
from .core.review import (
    IllegalTransition,
    TERMINAL_STATUSES,
    allowed_next,
    can_transition,
    transition,
)
from .models import (
    Candidate,
    CandidateKind,
    ConflictVerdict,
    ConflictVerdictLevel,
    Edge,
    OriginRole,
    RecommendedAction,
    ReviewRecord,
    ReviewStatus,
    Route,
    RouteVerdict,
    Severity,
    Violation,
)
from .pipeline import Pipeline
from .providers.authority import DictAuthority, NullAuthority
from .providers.ledger import ActionLedger, InMemoryActionLedger, LedgerEvent
from .providers.sqlite import SQLiteActionLedger, SQLiteCandidateStore
from .providers.store import CandidateStore, InMemoryCandidateStore

__version__ = "0.1.0a0"

__all__ = [
    "ActionLedger",
    "AuthorityProvider",
    "Candidate",
    "CandidateKind",
    "CandidateStore",
    "ConflictDetector",
    "ConflictVerdict",
    "ConflictVerdictLevel",
    "Constraint",
    "DictAuthority",
    "Edge",
    "IllegalTransition",
    "InMemoryActionLedger",
    "InMemoryCandidateStore",
    "LLMFallback",
    "LedgerEvent",
    "NullAuthority",
    "OriginRole",
    "Pipeline",
    "RecommendedAction",
    "RelevanceGate",
    "ReviewRecord",
    "ReviewStatus",
    "Route",
    "RouteVerdict",
    "SQLiteActionLedger",
    "SQLiteCandidateStore",
    "Severity",
    "TERMINAL_STATUSES",
    "Violation",
    "__version__",
    "allowed_next",
    "can_transition",
    "default_detector",
    "default_gate",
    "detect_conflicts",
    "route_candidate",
    "transition",
]
