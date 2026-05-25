# Implementation: What's Actually Built

> Inventory as of 2026-05-25. Scope: every component in the parent
> product that supports the ontology-memory pipeline. Counts are
> approximate; paths are abstracted to roles rather than internal
> file names. The point is the design, not the directory layout.

## At a glance

| Layer | What landed |
|---|---|
| Storage — relational | A candidate staging table; fact / evidence / memory / review-decision tables; plus an append-only audit ledger comprising actions, object-events, and a current-state projection. All multi-tenant-strict (NOT NULL user_id). |
| Storage — graph | A canonical ontology with explicit `source` provenance on every node and a small set of external-anchor stubs for referenced FIBO concepts. |
| Storage — vector | An evidence index used for retrieval only; never as canonical truth. |
| Pipeline | route → conflict → review → promote, plus a separate offline "Dream" candidate generator that writes only through the public ingest path. |
| Audit | Append-only ledger mirroring every state transition; the substrate that makes "demote, don't delete" workable. |
| Retrieval | A 5-layer concurrent context bundle (graph → facts → vector → memory → external authority), with per-layer budgets and graceful degradation. |
| Agent integration | A single tool — `inspect_context` — registered in the agent's toolbox. The first dogfood conversation closed the loop end-to-end. |
| Spec | 13 invariants ratified — 9 MUST / 4 SHOULD. Drifted from the planned 10 — see reflections. |
| Tests | About 30 unit tests covering the rule-shaped components (routing and conflict detection); one spec test for action lineage. Several MUST invariants still marked `# unverified` — see "test coverage". |

---

## Pipeline components

### 1. Relevance gate

A 6-way deterministic router with an LLM residual fallback. The
output is a `RouteVerdict` carrying `route`, `confidence`, `reasons`,
and a flag indicating whether the decision came from deterministic
rules or LLM assistance.

Rules cover:

- period marker + numeric value → **fact**
- raw quote / citation shape → **evidence**
- preference verb (我希望 / always / never) → **memory**
- metric vocabulary without period → **ontology**
- methodology / architecture marker → **memory (kind=methodology)**
- out-of-domain lexicon hit → **discard**
- empty candidate → **discard**
- no signal → **needs_review** → LLM fallback fires here

The deterministic confidence floor is 0.5. Below that, a small fast
router model runs once; its verdict is tagged as LLM-assisted for
auditability downstream.

All routing rules have unit-test coverage.

### 2. Conflict detector V2

Five deterministic rules plus a V2 informational layer:

- `same_as_conflict` — A SAME_AS B but graph already has A NOT_SAME_AS B
- `substitute_conflict` — A substitutes B but graph has NOT_SUBSTITUTABLE
- `metric_scope_conflict` — a metric like 净利润 / ROE / EPS asserted
  without a scope qualifier
- `type_mismatch` — kind=concept but the candidate looks like a
  company name
- `ambiguous_unresolved` — the candidate's label *is* an ambiguous
  metric, with no clarifying edge

V2 adds `fibo_checks[]` — external-authority search hits attached
as informational context, not a blocker. The verify endpoint
returns HTTP 409 unless `override_conflict=true`, so promotion past
an unresolved conflict requires explicit intent.

All conflict rules have unit-test coverage.

### 3. Promoter

Three state transitions: `verify_node`, `reject_node`, `promote_node`
(user → team / platform). Every call goes through a safe-record
wrapper that mirrors the operation into the audit ledger before
returning.

The verify path is also where external-authority calibration happens:
for concept-kind candidates, the verifier calls the FIBO label
search against the candidate's label and aliases. A hit writes the
`ALIGNED_TO_FIBO` edge plus the ExternalAnchor stub in the same
transaction; a miss falls through to `source='user_explore'`.

### 4. Dream V1

The offline right-brain. Reads recent conversations and conversation
memos, asks an LLM for ≤5 long-term candidates per run, each
carrying `evidence_refs` and `why_long_term`. Writes only through
the public ingest endpoint — never directly to the graph, fact
store, evidence store, or memory table.

Manual trigger only. The cron schedule is intentionally deferred
(see the reflection on "manual is right, not lazy").

---

## Audit lineage

Three relational tables form an append-only event ledger that
predates the ontology-mem plan but became its load-bearing audit
substrate:

- an **actions** table — one typed row per operation (verify /
  promote / reject / demote / supersede)
- an **object-events** table — per-object state-change events
- a denormalised **current-state** projection

The recording call is invoked from inside every promoter state
transition. The candidate-review table tracks *what's pending*; the
ledger tracks *what happened*. They are wired together but kept
distinct on purpose — the review table is mutable, the ledger is
append-only.

This separation is what makes "demote, don't delete" workable: the
review row flips a status, but the ledger has the complete history
of every prior state.

---

## Context assembler

Five layers, gathered concurrently with per-layer budgets:

| Layer | Budget | What it returns |
|---|---|---|
| Graph | ~200 ms | entities + concepts + constraints |
| Facts | ~200 ms | rows matching entity / metric / period |
| Vector | ~300 ms | evidence chunks (substring search today; cosine planned) |
| Memory | ~100 ms | three-kind memory hits |
| External authority | ~1.5 s (after graph settles) | anchor URIs |

Any layer that fails inside its budget contributes a warning to
the bundle and the bundle returns whatever else succeeded. The
agent sees the gap and decides what to do next.

The graph-first ordering is a MUST invariant in the spec. The
reason is empirical: vector recall surfaces text that *looks*
relevant but cannot distinguish 净利润 from 归母净利润. Only the
structured graph can.

---

## External authority integration

Two operational modes, both **best-effort** — failure never blocks:

1. **Verify-time calibration.** The promoter calls the external
   label-search before merging a concept-kind candidate. A hit
   writes an `ALIGNED_TO_FIBO` edge plus an `ExternalAnchor` stub
   node holding the external URI; a miss writes `source='user_explore'`.

2. **Retroactive audit.** A dedicated admin endpoint walks every
   node missing `source`, queries the authority per IRI, and
   applies one of eight provenance values. The first run on
   2026-05-25 healed the legacy concept set — roughly 60% turned
   out to map to validated authority concepts, the remainder split
   between local-market extensions, generic primitives, and a
   handful of stale-IRI nodes flagged for human review.

The local graph is therefore not "a copy of the authority" — it is
the **explored map** of every concept the system has ever
referenced, each with provenance. The external authority is the
calibration on the side; the local graph holds only the local
record.

---

## Admin workflow surface

The admin UI is the day-to-day human interface to the pipeline.
The role-shaped endpoint set, ordered roughly by frequency of use:

| Role | Purpose |
|---|---|
| List review queue | Pending candidates, optionally enriched with external-authority match suggestions |
| Verify | Promote to verified — 409 unless conflicts cleared |
| Reject | Reject with reason |
| Trigger Dream | Manually run the offline consolidation agent |
| Run authority audit | Retroactive provenance migration |
| Ingest (public) | The single ingestion entry point — Dream, manual, and future L1 detection all use it |
| Read context bundle | Inspect the assembler output for debugging |
| List ontology by scope | Per-user, per-team, or platform-level views |
| Promote across scopes | Move a verified node from user-scope to team or platform |

All admin endpoints sit behind the same auth and tenant guard as
the rest of the product.

---

## Agent integration

A single agent tool — `inspect_context` — is registered in the
agent's toolbox. It takes an `intent` plus optional `entity`,
`metric`, and `period` arguments and returns the context bundle.

The first dogfood conversation closed the loop end-to-end:

1. User asked a question about a listed-company entity's recent
   quarterly metric.
2. Agent called `inspect_context(intent="answer with sources",
   entity=…, metric=…, period=…)`.
3. Bundle returned: entity identity (ticker, industry, aliases),
   one fact-observation row matching the quarter, taxonomy edges
   placing the entity inside an industry concept.
4. Agent answered using the structured fields, citing the source.

No fabrication. The loop closes.

This is one tool, but its existence is the entire reason the
pipeline exists. Everything else in the system is upstream support
for "the agent can answer with grounded facts".

---

## Spec invariants (ratified 2026-05-25)

The current spec carries 13 invariants across 9 MUST and 4 SHOULD
categories. They are grouped here by what they protect:

**Pipeline integrity (3):**

- `MUST-route-before-store` — no direct writes to fact / evidence /
  memory / graph; everything goes through the gate.
- `MUST-NOT-bypass-review` — Dream specifically must use the public
  ingest endpoint, not a private path.
- `MUST-ontology-route-passes-conflict-detector` — 409 unless
  override_conflict is set.

**Multi-tenancy (1):**

- `MUST-multitenant-user-id` — every public table has NOT NULL
  user_id; every SELECT / UPDATE / DELETE filters on it.

**Storage discipline (3):**

- `MUST-NOT-promote-time-bound-numbers-to-ontology` — period +
  number goes to facts.
- `MUST-NOT-store-time-bound-on-entity-node` — graph Entity
  properties are an identity whitelist; quarterly revenue is not
  on it.
- `MUST-context-bundle-graph-first` — context-assembler ordering
  is fixed.

**Provenance (2):**

- `MUST-record-external-logical-path` — every concept has non-NULL
  source from an enumerated set of 8 values.
- `MUST-aligned-to-anchor-edge-for-validated` — a validated source
  implies an outgoing alignment edge to an ExternalAnchor stub.

**Calibration (1):**

- `SHOULD-external-authority-as-calibrator-only` — not in routing;
  only in verify and conflict-detector V2 enrichment.

**Operational guarantees (3 SHOULD):**

- `SHOULD-validate-via-authority-at-verify` — the promoter should
  call the label search before merging concept-kind candidates.
- `SHOULD-entity-is-a-taxonomy` — entity nodes should have at
  least one IS_A edge to a domain concept.
- `SHOULD-archive-not-delete` — discard / reject keeps the row
  with status + reason for ≥90 days.

**Why 13 and not the planned 10:** the original plan announced 10.
As the verify and calibration stages landed, three implementation
realities forced new invariants: external calibration belongs at
verify time (not in routing); entity taxonomy edges are useful but
not always present at creation; discard rows need a retention
window because Dream V2's feedback loop depends on them. The drift
is healthy — it represents truth from the build, not opinion creep.

---

## Test coverage

| Component | Status |
|---|---|
| Relevance gate | Comprehensive unit coverage on every rule path |
| Conflict detector | Comprehensive unit coverage on every rule |
| Action lineage | One spec test exists, covering the "promoter records every action" invariant |
| Tenant isolation | `# unverified` in spec — the safety-critical case is uncovered |
| Bypass-review (Dream) | `# unverified` — Dream V1 calls the ingest endpoint in-process but no assertion enforces it |
| Context-bundle graph-first | `# unverified` — needs an integration test against a real graph store |
| Promotion external calibration | Covered by manual review only; no automated check |
| Archive-not-delete TTL | The retention column is not yet enforced at the database level |

The pattern: rule-shaped invariants are well-tested (deterministic
inputs, deterministic outputs). Workflow- and integration-shaped
invariants are not. See reflections.

---

## What's intentionally absent (P0–P3 backlog)

| Component | Plan reference | Status |
|---|---|---|
| Missed-lookup log table | P0-1 | Not implemented |
| Context hit-rate dashboard | P0-1 | Not implemented |
| `origin_role` field on candidates | P0-2 | Not implemented |
| 30-day zero-reference auto-demote | P0-2 | Not implemented |
| Explicit-pattern Layer-1 extractor middleware | P0-3 | Not implemented |
| `label_clash` conflict rule | P1-1 | Not implemented |
| Counterexample test on new edges | P1-2 | Not implemented |
| `reusable_count >= 2` promotion threshold | P1-3 | Not implemented |
| Dream counterfactual simulator | P2-1 | Not implemented |
| External monthly audit of local-market extensions | P3 | Not implemented |

This is the work that the next four to ten weeks should target.
See the external-evidence and source-map research notes for
ready-made tools that can shorten the path here.

---

## What was retired

The pre-V1 extraction pipeline. Retired in mid-May 2026 after it
produced hundreds of unrouted items in the user-memory store —
half of them out-of-domain trivia. The route-before-store invariant
was ratified specifically to make a recurrence impossible.

The retired module is still in the source tree because one
constant is still imported by another module. Removing that import
is on the cleanup backlog. This deprecation pattern — leaving dead
files alive because of one import edge — is its own lesson; see
reflections.
