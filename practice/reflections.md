# Reflections

> Honest after-action thinking on the ontology-mem pipeline as of
> 2026-05-25. What worked, what surprised us, what we're quietly
> worried about, what to lift into open source vs leave behind.
>
> Written in the spirit of "the plan-vs-reality drift is the most
> useful signal a reader can have". Not a marketing summary.

---

## Three things that just worked

### 1. Route-before-store as a forcing function

Before this invariant existed, the extractor wrote hundreds of
items directly into the user-memory store without classification.
The system had become a strict bag-of-strings: fish names, CLI
flags, fashion color trends. Nothing was *wrong* per row; the
system was just incapable of saying "this doesn't belong here".

After the invariant, the same input goes through the relevance
gate. The deterministic rules (period + number → fact; quote shape
→ evidence; preference verb → memory; metric vocab → ontology;
out-of-domain hit → discard) catch the great majority of cases at
zero LLM cost. The LLM-residual fallback only fires when no rule
triggers.

The lesson is not "rules are better than LLMs". It is: **a
deterministic floor under an LLM ceiling produces both
auditability and cost control**. When a routing decision was
wrong, we knew exactly which rule failed and could write a test.
When the LLM was needed, it was a small fast model with a narrow
prompt, and its output was tagged as LLM-assisted so downstream
tooling could weight it appropriately.

Recommended for extraction: keep this pattern. Do not let the
deterministic rules atrophy in favor of "just ask the LLM".

### 2. The append-only action ledger

The ledger trio (actions + object-events + current-state
projection) was added in passing on the same morning, before most
of the ontology-mem plan even landed. It looked at the time like
"audit hygiene". In retrospect it is the load-bearing component
that makes everything else workable.

Concretely, it lets us:

- demote a concept instead of deleting it (the row in the review
  table flips a status; the ledger preserves the entire history)
- answer "who verified this, when, and against what conflict
  verdict?" for any node in the graph
- replay state at any point in the past, even when the current
  review row no longer reflects it
- prove that no canonical write happened outside the review
  pipeline (because the ledger has the record and the graph write
  site is required to call into it)

The lesson: **separate mutable state from append-only history**.
The review table is necessarily mutable — its job is to track a
status machine. But every transition flips into an append-only
ledger that nobody is allowed to edit after the fact. Without that
ledger, "demote, don't delete" is hand-waving. With it, the audit
trail is mechanical.

Recommended for extraction: this pattern is small (a handful of
tables, a few hundred lines) and it changes everything downstream
of it. Include in Phase 2 of open-source extraction.

### 3. Provenance with a retroactive audit script

The architectural insight — "the local graph is the explored
territory, not a copy of the external authority; every concept
carries its `source` provenance" — is clean on paper. The work
that made it land was unglamorous: a retroactive audit script
walked every legacy concept, queried the external authority per
IRI, and applied one of eight source values. The first run healed
the entire pre-invariant concept set in a single pass.

Without this script, the "every concept has non-NULL source"
invariant would have been aspirational. The forward rule (new
concepts must carry source) is necessary but not sufficient:
production already had a backlog of violations on the day the
invariant was ratified.

The lesson: **any new MUST invariant in a production system needs
a one-shot migration script, not just a forward-rule**. The
migration is the proof that the invariant is enforceable. Without
it, the rule is a wishlist.

Recommended for extraction: ship the audit pattern, not just the
forward gate.

---

## Three things that surprised us

### 1. The retired-module zombie

The legacy extractor was retired in mid-May. It is also still in
the source tree, because one constant is still imported by another
module. The startup hook that used to call it is disconnected. It
cannot run. Nobody calls its functions. But it cannot be deleted
because removing the constant requires going to every importer and
migrating.

We expected deprecation to be a flag flip. It turned out to be a
graph problem: one import edge keeps a file half-alive, and the
"half-alive" state is more dangerous than "alive" because nobody
reads dead code carefully.

The lesson: **when retiring a path, plan the deletion as a
separate work item from the disconnection**. The day the
extractor was retired, the issue should have been: (a) disconnect
from runtime, (b) migrate the one import, (c) delete the file. We
did (a) and stopped. (b) and (c) are still pending three weeks
later.

Recommended for extraction: maintain a `RETIRED.md` file in the
repository listing every retired path with its full deletion plan.
Make deletion a tracked task, not "we'll get to it".

### 2. The spec invariant count drifted from 10 to 13

The plan announced 10 invariants. The ratified spec has 13. The
three new ones (validate-via-authority-at-verify,
entity-is-a-taxonomy, archive-not-delete) all emerged from
implementing the verify and calibration stages.

This was uncomfortable at first — it felt like spec creep. On
reflection, it is the healthiest kind of drift: the new invariants
encode facts the build discovered, not opinions someone added
later.

- The verify-time authority check arose because the verify
  endpoint was already calling the authority inline; the question
  was whether to make it MUST or SHOULD. The "best-effort, don't
  block on failure" decision became a SHOULD.
- The entity-is-a-taxonomy SHOULD emerged from seeding the first
  set of entities with IS_A edges to industry concepts. The
  pattern was useful enough to encode, but the edge-write
  primitive returns silent-false when the target concept doesn't
  exist yet — so "exception language" was necessary.
- Archive-not-delete came from the practical realization that
  Dream's V2 feedback loop depends on having rejection-reason
  history available for at least 90 days.

The lesson: **expect invariant count to grow during build, not
shrink**. The shape of a useful spec is `MUST ∪ SHOULD ∪
MUST-NOT`, and you discover items in all three categories as you
implement. Allocate explicit time after each stage to add the
invariants the build produced, before the patterns ossify into
"how we've always done it".

Recommended for extraction: a `change-log` section on every spec
that says what landed and what new invariants the build produced.
Ours has one. It is the most-read part of the spec.

### 3. Dream V1 manual trigger is correct, not lazy

The plan flags cron for P2. We have not implemented it. The Dream
agent runs only when an admin POSTs to the manual-trigger
endpoint.

Three months ago I would have called this technical debt. Today I
think it is design.

The reason: every Dream run produces 0–5 candidates that enter the
review queue. With a small user base and a two-week review SLA,
the queue's capacity is limited. A cron job that runs nightly
would either overwhelm the queue (operators stop reviewing,
candidates rot) or need its own back-pressure logic (which is more
code than the cron saved).

The manual trigger has built-in back-pressure: an operator runs
Dream when the queue is empty enough to absorb new candidates.
They run it *because they have capacity*. This is a feedback loop
the system gets for free by not having a cron.

The lesson: **default-off, manual-trigger is a legitimate design
choice for any system whose output requires human attention**.
Convert to cron only when the consumer has been measured and
proven to keep up. Until then, "manual is right, not lazy" is the
safer posture.

We will reconsider this when the user base grows by an order of
magnitude.

---

## Three things we're quietly worried about

### 1. Tenant isolation has no integration test

The multi-tenancy MUST is the most safety-critical invariant in
the spec. A cross-tenant read or write is the kind of incident
that ends a SaaS. Every public table has the column. Every access
path is *supposed* to filter on it.

The spec marks this invariant `# unverified`.

The implementation may be correct. We have not proved it. A test
that creates two users, ingests candidates as each, and asserts
that each user's `inspect_context` cannot see the other's data —
does not exist. We have a deliberate code review habit for this,
but reviewing is not the same as testing.

This is the highest-priority hole in the test coverage. It
belongs above any new feature.

### 2. The context-assembler hit-rate is unmeasured

The pipeline is built to make `inspect_context` reliable. The
first dogfood conversation showed it working. But we have no
operational metric for:

- how often `inspect_context` returns a non-empty bundle
- how often it returns the *correct* bundle for the agent's intent
- how often the agent's answer cites the bundle vs ignores it
- what terms cause repeated misses

This is exactly what the P0-1 work (missed-lookup log + hit-rate
dashboard) is supposed to fix. Until it lands, we are flying
without the gauge that tells us whether the system we built
actually helps the agent.

The discomfort is not abstract: every concept we promote into the
graph is a bet that some future query will benefit. If hit-rate
is 5%, most of those bets are losing.

### 3. The context-bundle endpoint location is under-spec'd

While mapping the implementation, we couldn't directly find the
handler for the context-bundle read endpoint. It is presumably
wired up through one of the config routers, but the exact
location requires following a router decorator chain. This
matters because the spec references the endpoint as an enforcement
surface for the graph-first ordering invariant, and an
enforcement surface that nobody can find is a weak enforcement.

The fix is documentation, not code. But the discovery suggests
something subtler: **the team's mental map of the codebase is
ahead of the team's written map of the codebase**. Anyone joining
fresh would lose a half day to "where exactly does that endpoint
live?". For an open-source release, that is a quickstart killer.

---

## What to lift into open source

These are the patterns that earned their place in the framework.
The pieces below should make it into Phase 1 or Phase 2 of the
extraction.

| Pattern | Why it's worth lifting |
|---|---|
| Candidate model with `origin_role` | The single non-obvious field that differentiates Ontology-Mem from every other agent memory system |
| Route taxonomy (6 routes) | The taxonomy is the framework; everything else is implementation |
| Deterministic relevance gate with LLM fallback | Auditability + cost control; do not collapse to LLM-only |
| 5-rule conflict detector with extension hooks | The rule shape (same_as / substitute / scope / type / ambiguous) is reusable across domains |
| Candidate review state machine | proposed → routed → conflict_checked → needs_review / verified / rejected → promoted → superseded / demoted; small, testable |
| Append-only action ledger | The audit substrate that makes demotion safe |
| 5-layer concurrent context bundle | Per-layer budgets + warnings; graceful degradation |
| Provenance on every node + retroactive audit | The migration pattern, not just the forward rule |
| In-process Dream that writes only candidates | The boundary that prevents the right-brain from writing canonical |
| The `inspect_context` agent tool | One tool, one contract — the whole point of the pipeline |

---

## What to leave behind

These are product-specific. They should not appear in the
open-source extraction.

| Component | Why it stays internal |
|---|---|
| The product's auth integration | Auth backend is a deployment choice; the framework should be auth-agnostic |
| Specific admin URL paths | Product-coupled; the framework should expose Python methods plus an example router, not a fixed URL surface |
| Seeded domain entities | Specific to the product's curated taxonomy; the framework ships with toy data |
| The local-market ontology extension catalog | Domain-specific *and* tenant-specific |
| External-authority service wiring as currently deployed | The interface is in scope; the specific vendor wiring is not |
| Deployment topology assumptions | Single-cluster graph and single-cluster relational assumptions need to be made configurable |
| The conversation-memo storage path | Tightly coupled to the product's conversation model; should be an interface, not a hardcoded path |

---

## Open questions for the post-V1 horizon

1. **`origin_role=agent` candidates** — when (if ever) should they
   auto-promote? The current direction is "never without human
   review". But for sufficiently boring inferences (entity
   disambiguation, alias collapse), is there a class that can
   bypass review safely?

2. **Cross-tenant promotion** — the cross-scope promotion service
   exists but is not yet bridged to the candidate-review table.
   The user → team → platform path predates the spec.
   Rationalising it is a Phase 3 item.

3. **Bi-temporal queries** — `valid_from / valid_to / SUPERSEDED_BY`
   are written but no query path walks them. Until they do, the
   bi-temporal model is a write-only artifact. Worth implementing
   only when an admin needs to ask "what did we believe last
   month?".

4. **Embedding pipeline** — the vector layer of the context
   assembler uses substring search today. Upgrading to real
   cosine retrieval needs an embedding job for new evidence
   chunks. Open question whether to use a small local model or an
   API embedding service.

5. **Reject-reason taxonomy for Dream feedback** — V1 stores
   free-text decision reasons. Dream V2 wants structured codes
   (not-long-term / fact-not-ontology / duplicate / label-clash /
   conflict / no-source / agent-rhetoric / out-of-domain /
   too-ambiguous). The codes exist on the design side but are not
   yet enforced on reject. Cheap to add; high-leverage for Dream
   V2's prompt feedback loop.

6. **Dream cadence past an order-of-magnitude growth in users** —
   see "manual is right, not lazy" above. The question is when,
   not whether, to introduce throttled cron.

---

## A note on what this reflection is not

This is not self-congratulation. The ontology-mem pipeline is V1.
It has measurable holes (tenant test gap, hit-rate gap, endpoint
discoverability gap). The reason for writing reflections this
early is that the patterns are still recoverable as design choices
rather than crystallizing as accidents.

It is also not a defense of the architecture against the
open-source alternatives. Mem0, Letta, Zep / Graphiti, Cognee,
and Microsoft GraphRAG are all well-engineered. They optimize for
different cuts of the problem. The reason Ontology-Mem exists is
not that those projects are wrong — it is that "boundary >
capacity" is a different cut, and the cut benefits from explicit
handling.

If the open-source extraction succeeds, the test will not be how
similar the resulting framework feels to Mem0 (it won't) or how
much production code we open-source (we shouldn't — Phase 1
should be small and focused). The test will be whether a
downstream user can install it, plug it into their own agent, and
**notice that their agent stopped remembering wrong things**.

That is the success criterion. Everything else is plumbing.
