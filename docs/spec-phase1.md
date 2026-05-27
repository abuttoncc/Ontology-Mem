# Spec — Phase 1 (Core library)

**Status**: pre-ratification draft (matches `ontology-mem 0.1.0a0`)
**Owners**: Ontology-Mem authors
**Source of truth**:
  - `ontology_mem/models.py` — data shapes
  - `ontology_mem/core/relevance_gate.py` — routing rules
  - `ontology_mem/core/conflict_detector.py` — constraint rules
  - `ontology_mem/core/review.py` — state machine
  - `ontology_mem/pipeline.py` — orchestrator
  - `tests/` — every MUST below is covered by at least one test
**Last reviewed**: 2026-05-26

## Scope

This spec governs the public contract of `ontology-mem 0.1.x` —
specifically, the in-memory reference implementation plus the
Protocols that adapters must satisfy. It covers:

- the six-route taxonomy: `ontology | fact | evidence | memory |
  needs_review | discard`
- the `Candidate.origin_role` field and the policy that downgrades
  agent-coined content
- the `Pipeline.ingest` entry point — the single route-before-store
  enforcement surface
- the conflict-detection gate for `ontology`-route candidates
- the review state machine and its legal transitions
- the append-only `ActionLedger` Protocol

**Out of scope** (Phase 2 and later):

- the curated domain lexicon ("recipes")
- pluggable embeddings / vector retrieval
- the missed-lookup log + hit-rate dashboard (P0-1 in the parent
  product backlog)
- counterexample tests as a promotion gate (P1-2)
- Dream candidate generator
- adapters for Postgres / Neo4j / pgvector

## Invariants

### MUST-route-before-store

Every candidate that enters storage MUST first transit
`Pipeline.ingest`. There is no public path that writes a
`ReviewRecord` to the store without first calling the relevance gate.

The in-memory store enforces nothing at the data layer — production
adapters MAY add a `CHECK route IS NOT NULL` or equivalent. Phase 2
of the library will add a sandboxed mode that wraps the store in a
guard that refuses writes from outside the pipeline.

**Tests**: `tests/test_pipeline.py::TestRouteBeforeStore`.

### MUST-multitenant-user-id

Every `Candidate` carries a non-empty `user_id`. The constructor
raises `ValueError` on the empty string. Every store and ledger
method that performs a read or list MUST take a `user_id` and use
it as the primary scope key.

There is no global read path. There is no cross-tenant escape hatch.

**Tests**: `tests/test_pipeline.py::TestMultiTenantIsolation`.

### MUST-ontology-route-passes-conflict-detector

A candidate with `route == ONTOLOGY` MUST have its `conflict_verdict`
populated before its review status leaves `ROUTED`. The pipeline
enforces this by calling `ConflictDetector.detect` directly after
the gate when the gate routes to `ONTOLOGY`.

Verification of an ontology candidate while its
`conflict_verdict.level == CONFLICT` is refused by `Pipeline.verify`
unless the caller passes `override_conflict=True`, which is the
machine-readable analogue of "admin clicked the override button".

**Tests**: `tests/test_pipeline.py::TestOntologyMustPassConflictDetector`,
`tests/test_pipeline.py::TestVerifyOverrides`.

### MUST-NOT-promote-time-bound-numbers-to-ontology

A candidate carrying a period marker (e.g. `2026Q1`, `2026-05-26`,
`FY26`) together with a numeric value MUST route to `fact`, not
`ontology`. The relevance gate's `_has_period_and_number` rule
fires before the metric-vocabulary rule, so the ordering inside
`deterministic_route` is load-bearing.

**Tests**: `tests/test_relevance_gate.py::TestDeterministicRules::test_metric_with_period_prefers_fact`.

### MUST-agent-origin-blocks-auto-memory-and-fact

A candidate with `origin_role == AGENT` MUST NOT auto-route to
`memory` or `fact`. The deterministic rule's verdict is replaced
with `NEEDS_REVIEW` (decided_by is preserved for audit).

Rationale: recursive use of agent-paraphrased content as evidence
collapses the long tail of the distribution (Shumailov et al., Nature
2024). User-stated content and extractor-produced structured data
remain free to auto-route.

**Tests**: `tests/test_relevance_gate.py::TestOriginRolePolicy`,
`tests/test_pipeline.py::TestAgentOriginIntegration`.

### MUST-ledger-is-append-only

`ActionLedger.append` MUST never overwrite a prior event. The
in-memory adapter has no mutate method on its event list. Production
adapters MUST use a storage backend that preserves this property
(write-ahead log, append-only Postgres table, immutable object
storage).

The ledger is the substrate that makes "archive don't delete"
workable: a status flip in the store is paired with an immutable
event row in the ledger, so the full history is always reconstructable
from the event stream.

**Tests**: `tests/test_pipeline.py::TestLedgerAppendOnly`.

## SHOULD invariants

### SHOULD-archive-not-delete

`Pipeline.reject` and `Pipeline.demote` MUST keep the row in the
store and only flip its status. `CandidateStore.delete` exists for
test convenience; production adapters SHOULD make it a no-op or
remove it entirely.

**Tests**: `tests/test_pipeline.py::TestArchiveNotDelete`.

### SHOULD-deterministic-confidence-floor-at-0.5

The relevance gate's deterministic returns at `confidence < 0.5`
are eligible for LLM escalation when an `LLMFallback` is provided.
Returns at `confidence >= 0.5` SHOULD be committed deterministically.

This is a soft floor — recipes can override via
`RelevanceGate(confidence_floor=...)`. Moving it MUST be audited
because every percentage point shifts the cost / accuracy tradeoff.

### SHOULD-authority-is-calibrator-not-gatekeeper

The `AuthorityProvider` interface returns hits attached as
`ConflictVerdict.authority_hits`. No authority hit by itself
raises a violation. Failure of the authority MUST be swallowed by
the detector and reported as `authority_hits = []` so the verdict
still lands.

Recipes MAY add per-rule authority checks, but the base detector
treats the authority as informational.

**Tests**: `tests/test_conflict_detector.py::TestAuthorityProvider`.

## State machine

The legal transitions, encoded in `ontology_mem.core.review._ALLOWED`:

```
proposed
  ├─> routed
  └─> rejected

routed
  ├─> conflict_checked     (ontology only)
  ├─> needs_review
  ├─> verified              (non-ontology + high deterministic confidence)
  └─> rejected              (route == discard)

conflict_checked
  ├─> needs_review
  ├─> verified
  └─> rejected

needs_review
  ├─> verified
  └─> rejected

verified
  ├─> promoted
  ├─> rejected
  └─> superseded

promoted
  ├─> superseded
  └─> demoted

rejected
  └─> superseded

superseded
  (terminal)

demoted
  └─> superseded
```

Any other pair raises `IllegalTransition`.

## Change log

| Date       | Change |
|------------|--------|
| 2026-05-26 | Initial draft. Six routes, eight gate rules, five conflict rules, nine review statuses. |
