"""End-to-end Ontology-Mem ingest in 30 lines.

Run this with ``python examples/minimal_pipeline.py`` from the
repository root after ``pip install -e .``.

The example walks through every route the gate can produce, prints
the verdict the pipeline assigns, and then shows the resulting ledger
history for one of the candidates.
"""

from __future__ import annotations

from pprint import pprint

from ontology_mem import (
    Candidate,
    CandidateKind,
    Edge,
    Pipeline,
)


def main() -> None:
    pipe = Pipeline()

    candidates = [
        Candidate(
            user_id="demo",
            title="net income",
            kind=CandidateKind.CONCEPT,
        ),
        Candidate(
            user_id="demo",
            title="ACME 2026Q1 revenue 1502 USD",
        ),
        Candidate(
            user_id="demo",
            content="I prefer terse responses",
        ),
        Candidate(
            user_id="demo",
            title='"This is a long quoted passage from the prospectus."',
        ),
        Candidate(
            user_id="demo",
            title="weather forecast for tomorrow",
        ),
    ]

    print("=== Ingest results ===")
    for cand in candidates:
        result = pipe.ingest(cand)
        route = result.route_verdict.route.value if result.route_verdict else "?"
        print(f"{route:<14} status={result.status.value:<18} title={cand.title!r}")

    last_candidate_id = candidates[2].id  # the memory candidate
    print()
    print(f"=== Ledger history for candidate {last_candidate_id} ===")
    for event in pipe.ledger.history(user_id="demo", candidate_id=last_candidate_id):
        pprint(event.to_dict())


if __name__ == "__main__":
    main()
