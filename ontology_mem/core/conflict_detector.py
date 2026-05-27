"""Conflict Detector — deterministic gate between candidate and canonical knowledge.

This module is the "write-time guardrail" in the ontology pipeline.
It runs only on candidates the relevance gate routed to ``ontology``:

    candidate (ontology route)
      -> detect()                <- THIS MODULE
      -> verdict attached to the review row
      -> a candidate with verdict.level == CONFLICT cannot transition
         to VERIFIED unless an admin explicitly overrides.

## Five rules

1. ``same_as_conflict`` — candidate asserts A ≡ B (or A is_a B, alias_of)
   but a registered constraint says A NOT_SAME_AS B.
2. ``substitute_conflict`` — candidate says A substitutes B but a
   constraint says A NOT_SUBSTITUTABLE for B.
3. ``metric_scope_conflict`` — candidate uses an ambiguous metric label
   (the ``ambiguous_terms`` registry) without a scope qualifier.
4. ``type_mismatch`` — ``kind=concept`` but the surface text looks like
   an entity (company / org / brand suffix).
5. ``ambiguous_unresolved`` — the candidate's ``title`` *is* an
   ambiguous term with no disambiguating edge.

## AuthorityProvider

The detector takes an optional ``authority`` (an external ontology
service — FIBO / SKOS / Wikidata / domain-specific). The authority is
*informational*, not a blocker: hits are attached as
``ConflictVerdict.authority_hits`` so a reviewer sees "this label
matches an external concept" alongside the local violations. The
authority NEVER causes a violation by itself — this is the README's
"calibrator, not gatekeeper" stance.

Failure mode of the authority is best-effort: if the call raises,
the detector returns the verdict without authority hits and the
review is unaffected.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, Protocol, runtime_checkable

from ..models import (
    Candidate,
    CandidateKind,
    ConflictVerdict,
    ConflictVerdictLevel,
    RecommendedAction,
    Severity,
    Violation,
    severity_rank,
)

logger = logging.getLogger("ontology_mem.conflict_detector")


# ── Constraint model ──────────────────────────────────────────────────


# Constraint edge types: things the platform says are *not* allowed
# elsewhere in the graph. Candidates that contradict any of these
# raise a violation.
CONSTRAINT_EDGE_TYPES: frozenset[str] = frozenset({
    "not_same_as",
    "not_substitutable",
    "hierarchically_distinct",
    "contradicts",
    "not_applies_to",
})

# Candidate edges that claim equivalence — paired against ``not_same_as``.
EQUIVALENCE_EDGE_TYPES: frozenset[str] = frozenset({
    "same_as",
    "is_a",
    "alias_of",
})

# Candidate edges that claim substitutability — paired against ``not_substitutable``.
SUBSTITUTE_EDGE_TYPES: frozenset[str] = frozenset({
    "substitute_for",
    "replaces",
    "interchangeable_with",
})


class Constraint(dict):
    """A platform constraint loaded from the registry.

    Plain dict for now — recipes can add fields without breaking the
    contract. The fields used by the rules are:

    * ``edge_type`` — one of :data:`CONSTRAINT_EDGE_TYPES`
    * ``source_name`` — the constraint's source endpoint name
    * ``target_name`` — the constraint's target endpoint name
    * ``source_aliases`` — list of alternate names for source
    * ``target_aliases`` — list of alternate names for target
    * ``description`` — human-readable
    * ``id`` — stable identifier, for evidence references
    """


# Toy default. Real recipes pass their own via
# ``ConflictDetector(ambiguous_terms=...)``. Keys are surface forms;
# values are the qualifiers that disambiguate them.
DEFAULT_AMBIGUOUS_TERMS: dict[str, tuple[str, ...]] = {
    "net income": ("attributable", "consolidated", "non-gaap", "adjusted"),
    "cash flow": ("operating", "investing", "financing", "free", "fcf", "ocf"),
    "roe": ("weighted", "diluted", "ttm", "trailing"),
    "eps": ("basic", "diluted", "ttm", "adjusted"),
}

# Toy entity-suffix detector. Recipes override.
DEFAULT_ENTITY_SUFFIX_PATTERN = re.compile(
    r"\b(?:Inc|Corp|Ltd|LLC|Co|Limited|Holdings|Group)\b\.?",
    flags=re.IGNORECASE,
)


# ── Authority provider Protocol ───────────────────────────────────────


@runtime_checkable
class AuthorityProvider(Protocol):
    """Pluggable external ontology authority (FIBO / SKOS / Wikidata).

    Hits are attached as informational context, not blocking
    violations. Production wiring belongs to the consumer; the
    interface here is intentionally tiny.
    """

    def search_label(self, term: str, limit: int = 2) -> list[dict]:
        """Return up to ``limit`` candidates from the authority.

        Each hit MUST be a dict with at least ``uri`` and ``label``.
        ``definition`` is recommended. Implementations should swallow
        their own transient failures and return ``[]`` on error.
        """
        ...


# ── Helpers ──────────────────────────────────────────────────────────


def _names_overlap(
    candidate_names: Iterable[str],
    constraint_name: str,
    constraint_aliases: Iterable[str],
) -> bool:
    """Case-insensitive overlap with substring fallback.

    The substring fallback catches "归母净利润" vs constraint "净利润".
    It's intentionally lossy; the verdict is reviewed by a human.
    """
    cand_norm = {n.strip().lower() for n in candidate_names if n}
    if not cand_norm:
        return False
    surf = (constraint_name or "").strip().lower()
    alias_norm = {a.strip().lower() for a in constraint_aliases if a}
    if surf and surf in cand_norm:
        return True
    if alias_norm & cand_norm:
        return True
    for n in cand_norm:
        if surf and (n in surf or surf in n):
            return True
        for a in alias_norm:
            if n and a and (n in a or a in n):
                return True
    return False


# ── Rules ─────────────────────────────────────────────────────────────


def _rule_same_as_conflict(
    candidate: Candidate,
    constraints: list[Constraint],
) -> list[Violation]:
    out: list[Violation] = []
    cand_names = candidate.names
    for edge in candidate.edges:
        if edge.type.lower() not in EQUIVALENCE_EDGE_TYPES:
            continue
        target = edge.target.strip()
        if not target:
            continue
        for c in constraints:
            if c.get("edge_type") != "not_same_as":
                continue
            src_match = _names_overlap(
                cand_names, c.get("source_name", ""), c.get("source_aliases", []),
            )
            tgt_match = _names_overlap(
                {target}, c.get("target_name", ""), c.get("target_aliases", []),
            )
            rev_src = _names_overlap(
                {target}, c.get("source_name", ""), c.get("source_aliases", []),
            )
            rev_tgt = _names_overlap(
                cand_names, c.get("target_name", ""), c.get("target_aliases", []),
            )
            if (src_match and tgt_match) or (rev_src and rev_tgt):
                out.append(Violation(
                    rule="same_as_conflict",
                    severity=Severity.HIGH,
                    detail=(
                        f"candidate asserts equivalence "
                        f"{candidate.title!r} ~ {target!r} (edge {edge.type!r}), "
                        f"but constraint registry has not_same_as: "
                        f"{c.get('source_name')!r} != {c.get('target_name')!r}"
                        + (f" ({c.get('description')})" if c.get("description") else "")
                    ),
                    evidence=[{
                        "source": "constraint_registry",
                        "constraint_id": c.get("id"),
                    }],
                ))
    return out


def _rule_substitute_conflict(
    candidate: Candidate,
    constraints: list[Constraint],
) -> list[Violation]:
    out: list[Violation] = []
    cand_names = candidate.names
    for edge in candidate.edges:
        if edge.type.lower() not in SUBSTITUTE_EDGE_TYPES:
            continue
        target = edge.target.strip()
        if not target:
            continue
        for c in constraints:
            if c.get("edge_type") != "not_substitutable":
                continue
            src_match = _names_overlap(
                cand_names, c.get("source_name", ""), c.get("source_aliases", []),
            )
            tgt_match = _names_overlap(
                {target}, c.get("target_name", ""), c.get("target_aliases", []),
            )
            rev_src = _names_overlap(
                {target}, c.get("source_name", ""), c.get("source_aliases", []),
            )
            rev_tgt = _names_overlap(
                cand_names, c.get("target_name", ""), c.get("target_aliases", []),
            )
            if (src_match and tgt_match) or (rev_src and rev_tgt):
                out.append(Violation(
                    rule="substitute_conflict",
                    severity=Severity.HIGH,
                    detail=(
                        f"candidate substitutes {candidate.title!r} for {target!r} "
                        f"(edge {edge.type!r}), but registry has not_substitutable."
                    ),
                    evidence=[{
                        "source": "constraint_registry",
                        "constraint_id": c.get("id"),
                    }],
                ))
    return out


def _rule_metric_scope_conflict(
    candidate: Candidate,
    ambiguous_terms: dict[str, tuple[str, ...]],
) -> list[Violation]:
    if candidate.kind not in {
        CandidateKind.CONCEPT,
        CandidateKind.METRIC,
        CandidateKind.CLAIM,
        CandidateKind.UNKNOWN,
    }:
        return []
    haystack = " ".join([
        candidate.title,
        candidate.content[:200],
        *candidate.aliases,
    ]).strip().lower()
    if not haystack:
        return []
    out: list[Violation] = []
    for term, qualifiers in ambiguous_terms.items():
        if term.lower() not in haystack:
            continue
        if any(q.lower() in haystack for q in qualifiers):
            continue
        out.append(Violation(
            rule="metric_scope_conflict",
            severity=Severity.MEDIUM,
            detail=(
                f"candidate contains ambiguous metric {term!r} with no "
                f"scope qualifier (expected one of: "
                f"{', '.join(qualifiers[:4])}{'…' if len(qualifiers) > 4 else ''})"
            ),
            evidence=[{"source": "ambiguous_terms", "term": term}],
        ))
    return out


def _rule_type_mismatch(
    candidate: Candidate,
    entity_suffix_pattern: re.Pattern,
) -> list[Violation]:
    haystack = " ".join([candidate.title, *candidate.aliases])
    has_entity_suffix = bool(entity_suffix_pattern.search(haystack))
    out: list[Violation] = []
    if candidate.kind == CandidateKind.CONCEPT and has_entity_suffix:
        out.append(Violation(
            rule="type_mismatch",
            severity=Severity.MEDIUM,
            detail=(
                f"candidate kind=concept but title/aliases carry an entity "
                f"suffix (likely organisation): {candidate.title!r}. "
                f"This is probably kind=entity."
            ),
            evidence=[{"source": "entity_suffix_pattern"}],
        ))
    if candidate.kind == CandidateKind.METRIC and has_entity_suffix:
        out.append(Violation(
            rule="type_mismatch",
            severity=Severity.MEDIUM,
            detail=(
                f"candidate kind=metric but title carries an entity suffix: "
                f"{candidate.title!r}. Metrics are indicators, not orgs."
            ),
            evidence=[{"source": "entity_suffix_pattern"}],
        ))
    return out


def _rule_ambiguous_unresolved(
    candidate: Candidate,
    ambiguous_terms: dict[str, tuple[str, ...]],
) -> list[Violation]:
    if not candidate.title:
        return []
    key_lower = candidate.title.strip().lower()
    out: list[Violation] = []
    for term, qualifiers in ambiguous_terms.items():
        if key_lower != term.lower():
            continue
        edge_targets = " ".join(e.target for e in candidate.edges).lower()
        if any(q.lower() in edge_targets for q in qualifiers):
            continue
        out.append(Violation(
            rule="ambiguous_unresolved",
            severity=Severity.MEDIUM,
            detail=(
                f"candidate title {candidate.title!r} is exactly an "
                f"ambiguous term with no disambiguating edge (e.g. "
                f"applies_to -> {qualifiers[0]!r})"
            ),
            evidence=[{"source": "ambiguous_terms", "term": term}],
        ))
    return out


# ── Aggregator ────────────────────────────────────────────────────────


_LEVEL_BY_MAX_SEVERITY: dict[Severity, ConflictVerdictLevel] = {
    Severity.HIGH: ConflictVerdictLevel.CONFLICT,
    Severity.MEDIUM: ConflictVerdictLevel.NEEDS_REVIEW,
    Severity.LOW: ConflictVerdictLevel.WARN,
}

_ACTION_BY_LEVEL: dict[ConflictVerdictLevel, RecommendedAction] = {
    ConflictVerdictLevel.PASS: RecommendedAction.PROMOTE,
    ConflictVerdictLevel.WARN: RecommendedAction.REVIEW,
    ConflictVerdictLevel.NEEDS_REVIEW: RecommendedAction.REVIEW,
    ConflictVerdictLevel.CONFLICT: RecommendedAction.REJECT,
}


def _aggregate(violations: list[Violation]) -> ConflictVerdict:
    if not violations:
        return ConflictVerdict(
            level=ConflictVerdictLevel.PASS,
            severity=Severity.LOW,
            recommended_action=RecommendedAction.PROMOTE,
        )
    max_sev = max(
        (v.severity for v in violations),
        key=severity_rank,
    )
    level = _LEVEL_BY_MAX_SEVERITY[max_sev]
    return ConflictVerdict(
        level=level,
        severity=max_sev,
        violations=violations,
        recommended_action=_ACTION_BY_LEVEL[level],
    )


# ── Detector ──────────────────────────────────────────────────────────


class ConflictDetector:
    """Bundle of rules + the ambiguous-term registry + entity-suffix regex.

    Stateless apart from configuration. Reuse one instance across
    requests; or construct per recipe with a domain-specific lexicon.
    """

    def __init__(
        self,
        *,
        ambiguous_terms: dict[str, tuple[str, ...]] | None = None,
        entity_suffix_pattern: re.Pattern | None = None,
    ) -> None:
        self._ambiguous_terms = (
            DEFAULT_AMBIGUOUS_TERMS if ambiguous_terms is None else ambiguous_terms
        )
        self._entity_suffix_pattern = (
            DEFAULT_ENTITY_SUFFIX_PATTERN
            if entity_suffix_pattern is None
            else entity_suffix_pattern
        )

    def detect(
        self,
        candidate: Candidate,
        *,
        constraints: list[Constraint] | None = None,
        authority: AuthorityProvider | None = None,
    ) -> ConflictVerdict:
        """Run all rules. Returns a single aggregated verdict.

        ``constraints`` is the platform constraint snapshot. Pass an
        empty list for candidate-only rules (metric_scope, type_mismatch,
        ambiguous_unresolved). The authority, if provided, contributes
        only informational ``authority_hits``.
        """
        constraints = constraints or []

        violations: list[Violation] = []
        violations.extend(_rule_same_as_conflict(candidate, constraints))
        violations.extend(_rule_substitute_conflict(candidate, constraints))
        violations.extend(
            _rule_metric_scope_conflict(candidate, self._ambiguous_terms),
        )
        violations.extend(
            _rule_type_mismatch(candidate, self._entity_suffix_pattern),
        )
        violations.extend(
            _rule_ambiguous_unresolved(candidate, self._ambiguous_terms),
        )

        verdict = _aggregate(violations)
        verdict.authority_hits = self._authority_hits(candidate, authority)
        return verdict

    def _authority_hits(
        self,
        candidate: Candidate,
        authority: AuthorityProvider | None,
    ) -> list[dict]:
        if authority is None:
            return []
        probes: list[str] = []
        if candidate.title:
            probes.append(candidate.title)
        for a in candidate.aliases[:2]:
            if a:
                probes.append(a)
        hits: list[dict] = []
        for term in probes[:2]:
            try:
                results = authority.search_label(term, limit=2)
            except Exception as e:
                logger.warning("authority.search_label failed: %s", e)
                continue
            for h in results:
                hits.append({
                    "probe": term,
                    "uri": h.get("uri"),
                    "label": h.get("label"),
                    "definition": (h.get("definition") or "")[:200],
                    "note": "informational — review whether candidate aligns",
                })
            if hits:
                break
        return hits


# Module-level default.
default_detector = ConflictDetector()


def detect_conflicts(
    candidate: Candidate,
    *,
    constraints: list[Constraint] | None = None,
    authority: AuthorityProvider | None = None,
) -> ConflictVerdict:
    """Convenience wrapper around :class:`ConflictDetector.detect`."""
    return default_detector.detect(
        candidate, constraints=constraints, authority=authority,
    )


__all__ = [
    "AuthorityProvider",
    "CONSTRAINT_EDGE_TYPES",
    "ConflictDetector",
    "Constraint",
    "DEFAULT_AMBIGUOUS_TERMS",
    "DEFAULT_ENTITY_SUFFIX_PATTERN",
    "EQUIVALENCE_EDGE_TYPES",
    "SUBSTITUTE_EDGE_TYPES",
    "default_detector",
    "detect_conflicts",
]
