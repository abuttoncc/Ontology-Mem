"""Core pipeline stages: relevance gate, conflict detector, review state machine."""

from .conflict_detector import (
    AuthorityProvider,
    ConflictDetector,
    Constraint,
    default_detector,
    detect_conflicts,
)
from .relevance_gate import (
    LLMFallback,
    RelevanceGate,
    default_gate,
    route_candidate,
)
from .review import (
    IllegalTransition,
    TERMINAL_STATUSES,
    allowed_next,
    auto_verifiable,
    can_transition,
    next_status_after_conflict,
    next_status_after_routing,
    transition,
)

__all__ = [
    "AuthorityProvider",
    "ConflictDetector",
    "Constraint",
    "IllegalTransition",
    "LLMFallback",
    "RelevanceGate",
    "TERMINAL_STATUSES",
    "allowed_next",
    "auto_verifiable",
    "can_transition",
    "default_detector",
    "default_gate",
    "detect_conflicts",
    "next_status_after_conflict",
    "next_status_after_routing",
    "route_candidate",
    "transition",
]
