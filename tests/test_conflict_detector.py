"""Tests for the deterministic conflict detector + authority Protocol."""

from __future__ import annotations

from ontology_mem import (
    Candidate,
    CandidateKind,
    ConflictDetector,
    ConflictVerdictLevel,
    Edge,
    RecommendedAction,
    Severity,
)
from ontology_mem.providers.authority import DictAuthority


def _c(**kwargs) -> Candidate:
    kwargs.setdefault("user_id", "u1")
    return Candidate(**kwargs)


class TestPassPath:
    def test_no_violations_returns_pass(self) -> None:
        detector = ConflictDetector()
        v = detector.detect(_c(title="net income attributable to parent"))
        assert v.level == ConflictVerdictLevel.PASS
        assert v.recommended_action == RecommendedAction.PROMOTE
        assert v.severity == Severity.LOW
        assert v.violations == []


class TestSameAsConflict:
    def test_candidate_same_as_against_not_same_as_constraint_raises(self) -> None:
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "net income",
            "target_name": "net income attributable to parent",
            "source_aliases": [],
            "target_aliases": [],
            "description": "Group scope differs",
            "id": "c1",
        }]
        cand = _c(
            title="net income attributable to parent",
            edges=[Edge(type="same_as", target="net income")],
        )
        v = ConflictDetector().detect(cand, constraints=constraints)
        assert v.level == ConflictVerdictLevel.CONFLICT
        assert v.recommended_action == RecommendedAction.REJECT
        assert any(x.rule == "same_as_conflict" for x in v.violations)

    def test_is_a_also_triggers_same_as_rule(self) -> None:
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "A",
            "target_name": "B",
            "source_aliases": [],
            "target_aliases": [],
            "id": "c2",
        }]
        cand = _c(title="A", edges=[Edge(type="is_a", target="B")])
        v = ConflictDetector().detect(cand, constraints=constraints)
        assert any(x.rule == "same_as_conflict" for x in v.violations)


class TestSubstituteConflict:
    def test_substitute_against_not_substitutable_raises(self) -> None:
        constraints = [{
            "edge_type": "not_substitutable",
            "source_name": "X",
            "target_name": "Y",
            "source_aliases": [],
            "target_aliases": [],
            "id": "c3",
        }]
        cand = _c(title="X", edges=[Edge(type="substitute_for", target="Y")])
        v = ConflictDetector().detect(cand, constraints=constraints)
        assert v.level == ConflictVerdictLevel.CONFLICT
        assert any(x.rule == "substitute_conflict" for x in v.violations)


class TestMetricScopeConflict:
    def test_ambiguous_metric_without_qualifier_raises(self) -> None:
        v = ConflictDetector().detect(_c(
            title="net income",
            content="how the company reports net income for the quarter",
        ))
        assert v.level == ConflictVerdictLevel.NEEDS_REVIEW
        assert any(x.rule == "metric_scope_conflict" for x in v.violations)

    def test_qualifier_in_content_resolves(self) -> None:
        v = ConflictDetector().detect(_c(
            title="net income",
            content="net income attributable to parent shareholders",
        ))
        rules = {x.rule for x in v.violations}
        assert "metric_scope_conflict" not in rules


class TestTypeMismatch:
    def test_concept_with_org_suffix_is_flagged(self) -> None:
        v = ConflictDetector().detect(_c(
            title="ACME Corp",
            kind=CandidateKind.CONCEPT,
        ))
        assert any(x.rule == "type_mismatch" for x in v.violations)
        assert v.level == ConflictVerdictLevel.NEEDS_REVIEW


class TestAmbiguousUnresolved:
    def test_ambiguous_title_with_no_edges_is_flagged(self) -> None:
        v = ConflictDetector().detect(_c(title="net income"))
        assert any(x.rule == "ambiguous_unresolved" for x in v.violations)

    def test_disambiguating_edge_resolves(self) -> None:
        cand = _c(
            title="net income",
            edges=[Edge(type="applies_to", target="attributable to parent")],
        )
        v = ConflictDetector().detect(cand)
        rules = {x.rule for x in v.violations}
        assert "ambiguous_unresolved" not in rules


class TestAuthorityProvider:
    def test_authority_hits_are_informational_not_blocking(self) -> None:
        authority = DictAuthority({
            "widget": [{
                "uri": "http://example.org/Widget",
                "label": "Widget",
                "definition": "an exemplary thing",
            }],
        })
        v = ConflictDetector().detect(
            _c(title="widget", kind=CandidateKind.CONCEPT),
            authority=authority,
        )
        assert v.level == ConflictVerdictLevel.PASS
        assert v.violations == []
        assert v.authority_hits and v.authority_hits[0]["uri"] == "http://example.org/Widget"

    def test_authority_failure_is_swallowed(self) -> None:
        class _Boom:
            def search_label(self, term: str, limit: int = 2) -> list[dict]:
                raise RuntimeError("authority offline")

        v = ConflictDetector().detect(
            _c(title="widget", kind=CandidateKind.CONCEPT),
            authority=_Boom(),
        )
        assert v.level == ConflictVerdictLevel.PASS
        assert v.authority_hits == []


class TestAggregation:
    def test_high_severity_dominates_medium(self) -> None:
        constraints = [{
            "edge_type": "not_same_as",
            "source_name": "A",
            "target_name": "B",
            "source_aliases": [],
            "target_aliases": [],
            "id": "x",
        }]
        # Title "A" trips same_as_conflict (HIGH); content carries the
        # ambiguous metric "net income" with no qualifier (MEDIUM).
        cand = _c(
            title="A",
            kind=CandidateKind.CONCEPT,
            edges=[Edge(type="same_as", target="B")],
            content="A reports net income across product lines",
        )
        v = ConflictDetector().detect(cand, constraints=constraints)
        rules = {x.rule for x in v.violations}
        assert "same_as_conflict" in rules
        assert "metric_scope_conflict" in rules
        assert v.severity == Severity.HIGH
        assert v.level == ConflictVerdictLevel.CONFLICT
