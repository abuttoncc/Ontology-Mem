# Ontology-Mem

> Governance for long-term agent memory.
>
> Route noisy memory candidates into facts, evidence, user memory, or
> canonical ontology — before they touch long-term storage.

---

## Status

This is the **thinking artifact** for Ontology-Mem.

Pre-Phase 0. No production code has been extracted yet. This repository
records the design philosophy, the problem statement, the differentiators,
and the academic evidence that supports each design choice. It exists so
that anyone evaluating Ontology-Mem can read the *why* before any code
arrives.

The implementation currently lives inside a closed product (AbleMind).
Whether and how it gets extracted is the subject of the
[open-source strategy](#open-source-strategy) below.

---

## Why another memory project?

The current open-source memory ecosystem is strong on capture and recall:

- **Mem0** — universal memory layer; A.U.D.N. (Add / Update / Delete /
  NoOp) loop; soft Memory Decay that never deletes
- **Letta** (formerly MemGPT) — tiered memory; agent-managed core memory
- **Zep / Graphiti** — temporal knowledge graph for agents; bi-temporal
  facts
- **Cognee** — ECL pipeline plus Memify pruning over a graph + vector
  hybrid
- **Microsoft GraphRAG** — graph-assisted retrieval over a corpus
- **Stanford Generative Agents** — importance-weighted reflection over a
  raw memory stream

These projects make it *easier to remember*. They do not, in general,
make it *harder to remember the wrong thing*.

Ontology-Mem occupies a different slice of the design space:

> Many memory systems optimize capture. Ontology-Mem optimizes the
> boundary between candidate discovery and canonical acceptance.

This is the governance question:

```
What is allowed to become canonical?
What stays as evidence?
What is just a fact with a period and a unit?
What is user-specific memory?
What must be reviewed, split, demoted, or rejected?
```

We believe most memory mistakes are not retrieval failures. They are
*promotion* failures — the system already remembered something that
should never have been written down as truth.

---

## Mental model

```
Right brain discovers.
Left brain accepts.
SQL stores facts.
Graph stores meaning.
Vector finds evidence.
Rules control promotion.
```

The pipeline:

```
conversation turn / file / tool output
  → detection (3-layer trigger: explicit / implicit / cross-session)
  → candidate (carries origin_role: user | agent | system | extractor)
  → relevance_gate (route: ontology | fact | evidence | memory | needs_review | discard)
  → conflict_detector (only on ontology route)
  → review (human or rule-based)
  → promotion_policy (typed, source-backed, non-conflicting, reviewed)
  → storage adapter (graph / fact / evidence / memory)
```

Two design principles dominate everything else:

1. **Proposed content is not canonical.** Only reviewed, typed,
   source-backed, non-conflicting candidates are promoted.
2. **Boundary > capacity.** The ontology only holds knowledge that
   changes long-term reasoning, retrieval, validation, or collaboration
   conventions. Identifying more concepts is not the goal.

---

## What's different about Ontology-Mem

Three design choices have no direct equivalent in the open-source memory
landscape we surveyed:

### 1. `origin_role` on every candidate

Every candidate carries `user | agent | system | extractor`. Only
user-originated content can route automatically; agent-coined content
requires human review.

No system we surveyed — Mem0, Letta, Zep, Cognee, LangMem — distinguishes
fact-level "the user said this" from "the agent inferred this" at the
storage layer. Letta does the opposite: the agent freely edits core
memory without any staging.

The risk this guards against is supported by published evidence:

- Sharma et al. ICLR 2024 ([arxiv 2310.13548](https://arxiv.org/abs/2310.13548))
  shows RLHF preference data internally rewards sycophancy — so
  "the user said it" is a biased signal.
- Shumailov et al. Nature 2024
  ([nature.com](https://www.nature.com/articles/s41586-024-07566-y))
  shows that recursive use of model output as training input causes
  systematic loss of the tail distribution. The same pattern appears if
  agent paraphrase is treated as evidence.

### 2. Route-before-store

Every candidate gets routed first, into one of six buckets:

```
ontology | fact | evidence | memory | needs_review | discard
```

A time-bound numeric value (e.g. `ACME_Corp 2026Q1 revenue = 1502.25 CNY_100M`)
goes to the fact route, not the ontology route. A raw quote goes to evidence.
A user's stated preference goes to memory. Only stable, abstract,
distinguishing semantics go to ontology.

The routing is deterministic-first (regex / lexicon / shape patterns),
with an LLM fallback only when deterministic rules return no signal.
This matters because:

- KGValidator (arxiv 2404.15923) showed LLMs systematically over-accept
  candidate triples when used as the sole judge.
- Self-Preference Bias (NeurIPS 2024,
  [arxiv 2410.21819](https://arxiv.org/abs/2410.21819)) showed LLM judges
  favor outputs in their own style with 8–15pp gap.

Rules-first plus LLM-fallback keeps the cheap path cheap and the LLM
path auditable.

### 3. Counterexample test on each ontology edge

Every new IS_A / SAME_AS / DERIVED_FROM edge must be accompanied by a
statement of the form:

> If this edge were wrong, what bad answer would the agent give?

If no concrete bad answer can be stated, the edge is a weak association,
not an ontology edge. It belongs in evidence.

This is the negative form of the Competency Question framework
(Grüninger & Fox 1995), still the OBO Foundry standard. Edge-by-edge
counterexample tests are then operationalized using benchmarks like
CounterFact, MQuAKE, and RippleEdits, all of which already have
forkable implementations in
[EasyEdit](https://github.com/zjunlp/EasyEdit).

---

## Why not Letta? (the philosophical disagreement)

Letta argues that agents should manage their own memory: an agent inside
its reasoning loop calls `core_memory_append`, `archival_memory_insert`,
and so on. This is presented as a feature.

Ontology-Mem argues the opposite. The agent is allowed to *propose*
candidates, but never to commit them to canonical storage without going
through review. This is not a missing feature — it is the design.

The evidence supporting the more conservative posture:

- Agents are measurably sycophantic and will accept incorrect premises
  more often than humans (ELEPHANT, 2025; SycEval, 2025; BrokenMath,
  2025).
- Recursive use of agent-produced content as input — even in small
  fractions — collapses the tail of the distribution over many
  generations (Strong Model Collapse, ICLR 2025).
- In-process LLMs cannot reliably audit themselves
  (Self-Preference Bias, NeurIPS 2024).

If your application can tolerate ungrounded edits to long-term memory,
Letta is the simpler choice. If you cannot tolerate that — for example,
in finance, healthcare, compliance, or any domain where wrong answers
have downstream cost — the governance boundary has to be drawn somewhere,
and Ontology-Mem draws it before the canonical write.

---

## What gets stored where

Three storage layers, each with a defined ownership boundary:

| Layer | Owns | Examples |
|---|---|---|
| Graph (Neo4j-style canonical) | typed concepts and relations | `NetProfit NOT_SAME_AS NetProfitAttributableToParent`, `ACME_Corp IS_A ListedCompany` |
| Fact store (Postgres-style) | structured observations with period and unit | `ACME_Corp 2026Q1 OperatingRevenue = 1502.25 CNY_100M` |
| Evidence store (pgvector-style) | raw source material and snippets | quoted filing paragraph, tool output, conversation excerpt |
| Memory records (Postgres) | user-specific or project-specific durables | user preference, project convention, methodology |

Things that explicitly do **not** belong in the graph:

- single-period financial values (revenue/Q1, daily prices)
- raw conversation chunks
- one-off task outputs
- unreviewed proposed memories
- agent-coined rhetorical terms (carry `origin_role=agent`, require
  human review)
- "user's modifier-of-the-moment" — phrases that won't recur in future
  conversations

---

## Comparison with common memory patterns

| Pattern | Example projects | Optimizes for | Ontology-Mem adds |
|---|---|---|---|
| Vector memory | Mem0 (vector mode), generic RAG | similarity recall | route and provenance before storage |
| Agent-managed memory | Letta, LangMem (procedural) | self-editing context | review and promotion boundary |
| Temporal KG memory | Zep / Graphiti | changing relationships over time | explicit canonical acceptance policy |
| Hybrid graph + vector | Cognee | searchable graph evidence | conflict-aware ontology governance |
| Corpus exploration | Microsoft GraphRAG | broad understanding of a corpus | finance-grade promotion gates |

Comparison is by design focus, not superiority. These are all good
projects optimizing different cuts of the problem.

---

## Open-source strategy

The plan is to publish a small, installable governance layer — not a
full production stack. The core package should run with an in-memory or
SQLite store and no external services.

```
pip install ontology-mem
pip install ontology-mem[postgres]
pip install ontology-mem[neo4j]
pip install ontology-mem[pgvector]
pip install ontology-mem[langgraph]
```

Phased extraction:

```
Phase 0 — IP and boundary review (this repo, this README)
Phase 1 — Core library: Candidate, route taxonomy, deterministic relevance gate, in-memory store
Phase 2 — Conflict detector, promotion policy, review state machine, SQLite store, Postgres / Neo4j adapters
Phase 3 — Closed-loop features: missed lookup log, hit-rate dashboard, zero-reference demotion, Dream candidate generator
```

Out of scope for open source:

- production database URLs, tenant data, real review decisions
- internal admin endpoints, worker traces, deployment scripts
- the curated Chinese-market ontology extension (`cn_ext`) production
  catalog
- FIBO MCP integration as deployed (the abstract `AuthorityProvider`
  interface is in scope; the production wiring is not)

---

## Academic anchors (short list)

The full citation bank lives in the source project. The three claims
that most directly shape the design:

1. **User statements are not unbiased evidence.** Sharma et al. ICLR
   2024 ([arxiv 2310.13548](https://arxiv.org/abs/2310.13548)); SycEval
   2025 ([arxiv 2502.08177](https://arxiv.org/html/2502.08177v2));
   ELEPHANT 2025 ([arxiv 2505.13995](https://arxiv.org/pdf/2505.13995)).

2. **In-process LLMs cannot reliably audit themselves.** Self-Preference
   Bias in LLM-as-a-Judge, NeurIPS 2024
   ([arxiv 2410.21819](https://arxiv.org/abs/2410.21819)); Anthropic ×
   OpenAI Pilot Joint Evaluation, 2025-08
   ([alignment.anthropic.com](https://alignment.anthropic.com/2025/openai-findings/)).

3. **Recursive use of model output causes systematic loss.** Shumailov
   et al., Nature 2024
   ([nature.com](https://www.nature.com/articles/s41586-024-07566-y));
   Strong Model Collapse, ICLR 2025.

A fourth, more recent finding that affects the dashboard design:

4. **Drift cannot be detected from the model's own uncertainty
   signals.** The Geometry of Forgetting, 2026
   ([arxiv 2605.09195](https://arxiv.org/abs/2605.09195)). So
   `missed_lookup_log` triggers on observed retrieval miss, not on
   low-confidence output.

---

## What this project is not

To avoid overclaiming:

- It is not a complete agent framework. It is a governance layer that
  fits next to one.
- It is not an OWL reasoner. OWL, SHACL, PROV-O, and FIBO are
  design inspirations and validation paths, not runtime dependencies.
- It is not "better than Mem0 / Letta / Zep". It is differently
  optimized — for the slice of applications where remembering the wrong
  thing has real downstream cost.
- It is not finance-only. Finance is the first recipe because the
  authors are working on a finance product. The framework intentionally
  abstracts the external-authority interface so other domains can plug
  their own ontology.
- It is not production-ready, here, today. This is a thinking
  artifact pending extraction.

---

## License

Intended: Apache License 2.0.

Reasoning: standard for infrastructure libraries; the patent grant is
useful for enterprise adoption; permissive enough for adapter and hosted
derivatives.

The LICENSE file will be added when Phase 0 (IP and boundary review)
completes.

---

## Repository layout (planned)

```
ontology-mem/
├── ontology_mem/
│   ├── models/          # Candidate, Verdict, Review
│   ├── core/            # relevance_gate, conflict_detector, promotion_policy, state_machine
│   ├── providers/       # graph_store, fact_store, evidence_store, memory_store, authority
│   ├── adapters/        # in_memory, sqlite (Phase 1); postgres, neo4j, pgvector (Phase 2)
│   └── recipes/         # financial_metrics (example)
├── examples/
│   ├── minimal_pipeline.py
│   ├── financial_metric_distinction.py
│   ├── project_convention_memory.py    # non-finance recipe
│   └── langgraph_integration.py
├── docs/
│   ├── spec.md
│   ├── mental-model.md
│   ├── governance-metrics.md
│   └── evidence-bank.md
├── tests/
└── pyproject.toml
```

---

## Acknowledgements

The thinking in this repository is shaped by:

- The OBO Foundry's Competency Questions methodology (Grüninger & Fox,
  1995).
- The FIBO project at EDM Council, as both a useful external authority
  and a model for how an industry ontology can be openly maintained.
- Mem0, Letta, Zep / Graphiti, Cognee, and Microsoft GraphRAG — for
  being the projects whose design choices forced us to articulate what
  Ontology-Mem actually adds.
- The 2024–2026 wave of alignment evaluation work — Sharma, Shumailov,
  Self-Preference, Geometry of Forgetting — for providing the published
  evidence that "remember less, remember better" is not just an aesthetic
  preference.

---

## Contact

This repository is currently maintained as a design artifact for an
internal product. External contributions are not yet open; opening
contributions is the explicit goal of Phase 1.
