"""External ontology authority Protocol.

The framework treats an authority as a calibrator, not a gatekeeper.
Hits are attached to a ConflictVerdict's ``authority_hits`` purely as
informational context for a reviewer; they never raise a violation
by themselves.

Concrete adapters (FIBO MCP / Wikidata SPARQL / SKOS file) are out of
scope for the core package. Recipes can ship adapters under
``ontology_mem.recipes``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class AuthorityProvider(Protocol):
    """See ``ontology_mem.core.conflict_detector.AuthorityProvider``.

    Re-exported here for the public ``ontology_mem.providers`` surface.
    """

    def search_label(self, term: str, limit: int = 2) -> list[dict]:
        ...


class NullAuthority:
    """No-op authority for tests and offline use."""

    def search_label(self, term: str, limit: int = 2) -> list[dict]:
        del term, limit
        return []


class DictAuthority:
    """Tiny in-memory authority. Useful for unit tests.

    ``data`` maps a search term (lower-cased substring) to a list of
    hit dicts. The matcher is a case-insensitive substring scan.
    """

    def __init__(self, data: dict[str, list[dict]]) -> None:
        self._data = {k.lower(): v for k, v in data.items()}

    def search_label(self, term: str, limit: int = 2) -> list[dict]:
        term_low = (term or "").strip().lower()
        if not term_low:
            return []
        out: list[dict] = []
        for key, hits in self._data.items():
            if key in term_low or term_low in key:
                out.extend(hits)
                if len(out) >= limit:
                    break
        return out[:limit]


__all__ = [
    "AuthorityProvider",
    "DictAuthority",
    "NullAuthority",
]
