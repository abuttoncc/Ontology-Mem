"""Smoke test for DeepSeekFallback against a real DeepSeek endpoint.

Loads credentials from ``.env`` via python-dotenv; skips if no key is
configured (so it never fails CI). Sends three candidates:

1. A deterministic-wins case — gate decides before LLM is consulted.
2. A no-signal case — gate returns confidence < 0.5, fallback fires.
3. An ambiguous "rrgghhh" case — LLM must produce a valid route.

Prints the verdicts so a human can read the response shape.

Run with:
    python -m pytest tests/integration/test_deepseek_smoke.py -s -v
or:
    python tests/integration/test_deepseek_smoke.py
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Load .env from the project root if present (no echo of key).
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
except ImportError:
    pass


pytestmark = pytest.mark.skipif(
    not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")),
    reason="No ANTHROPIC_API_KEY or DEEPSEEK_API_KEY in environment.",
)


def _build_fallback():
    from ontology_mem.providers.deepseek import DeepSeekFallback

    return DeepSeekFallback()


def test_deterministic_wins_llm_not_called():
    """A clearly-quoted candidate should be classified by the gate."""
    from ontology_mem import Candidate, RelevanceGate

    gate = RelevanceGate()
    fallback = _build_fallback()
    verdict = gate.route(
        Candidate(user_id="u1", title='"a long quoted passage from the filing"'),
        llm_fallback=fallback,
    )
    print(f"\n[deterministic_wins] route={verdict.route.value} "
          f"confidence={verdict.confidence} decided_by={verdict.decided_by}")
    assert verdict.decided_by == "deterministic"


def test_llm_fallback_handles_no_signal():
    """A no-signal candidate should escalate to the LLM and get a verdict."""
    from ontology_mem import Candidate, RelevanceGate

    gate = RelevanceGate()
    fallback = _build_fallback()
    verdict = gate.route(
        Candidate(user_id="u1", title="rrgghhh wargle bargle"),
        llm_fallback=fallback,
    )
    print(f"\n[no_signal] route={verdict.route.value} "
          f"confidence={verdict.confidence} decided_by={verdict.decided_by} "
          f"reasons={verdict.reasons}")
    assert verdict.decided_by in {"llm_assisted", "llm"}


def test_llm_fallback_routes_ambiguous_research_claim():
    """A research-flavoured candidate should get a structured verdict.

    We don't assert the route — providers may disagree on whether
    'preliminary observation in protein folding research' is ontology
    or evidence — but the response must be parseable.
    """
    from ontology_mem import Candidate, CandidateKind, RelevanceGate

    gate = RelevanceGate()
    fallback = _build_fallback()
    verdict = gate.route(
        Candidate(
            user_id="u1",
            title="preliminary observation in protein folding research",
            kind=CandidateKind.UNKNOWN,
        ),
        llm_fallback=fallback,
    )
    print(f"\n[ambiguous_research] route={verdict.route.value} "
          f"confidence={verdict.confidence} decided_by={verdict.decided_by} "
          f"reasons={verdict.reasons}")
    # Just assert structure, not specific routing.
    assert 0.0 <= verdict.confidence <= 1.0
    assert verdict.reasons


if __name__ == "__main__":
    # Direct run — pretty print results without pytest.
    test_deterministic_wins_llm_not_called()
    test_llm_fallback_handles_no_signal()
    test_llm_fallback_routes_ambiguous_research_claim()
