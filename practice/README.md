# Practice

A reflective record of how Ontology-Mem is *actually* implemented in
the parent product as of 2026-05-25 — what got built, where the
plan held, where it drifted, and what the open-source extraction
should lift vs leave behind.

This folder is the bridge between:

- the **closed-source reality** — about two dozen implementation
  modules, a dozen-plus admin endpoints, 13 ratified spec
  invariants, a few hundred concepts in the canonical graph, about
  five weeks of focused work
- the **open-source thinking** — the top-level README of this repo,
  the strategy doc, the academic anchor bank

## Contents

| File | What it covers |
|---|---|
| [`implementation.md`](implementation.md) | Concrete-but-abstracted inventory: storage layers, pipeline stages, the agent tool, tests, spec invariants. Answers "what's actually there?" |
| [`reflections.md`](reflections.md) | Honest reflection: what worked, what surprised us, what we're quietly worried about, what to extract and what to leave. Answers "what did we learn?" |

## Why this folder lives in the open-source repo

1. **Plan-vs-reality drift is the most useful signal** for anyone
   evaluating whether to adopt, fork, or compete with this framework.
2. **Reflection is itself a deliverable.** Articulating "what worked"
   is what separates an intentional framework from an accidental one.
3. **Reproducibility of decisions.** The IP review (see the
   open-source strategy doc) needs a clear inventory of what was
   built, on what timeline, with what test coverage.

## What is deliberately *not* here

- production database URLs, schemas containing tenant data, real
  user IDs, conversation IDs
- deployment topology, hostnames, runbooks
- specific seeded entities, the curated production catalog of
  domain extensions, real-tenant ontology data
- internal module or endpoint paths beyond what is necessary to
  explain the *pattern* being discussed
- specific FIBO MCP credentials, service wiring, vendor coupling

Where a component is named below, it is because the *pattern* is
what matters — not because the implementation should be reused
verbatim in a derivative system.

## Last reviewed

2026-05-25 — first version, written after the V1 pipeline stages
landed in the parent product.
