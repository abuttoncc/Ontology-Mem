"""MCP server that exposes the Ontology-Mem pipeline as MCP tools.

Phase 2b of the OSS extraction. With this module, any MCP-aware
agent (Claude Code, Codex, Cursor, …) can ingest candidates, browse
the review queue, and run reviewer actions against a shared
Ontology-Mem SQLite store without writing any glue.

Run via::

    python -m ontology_mem.mcp                  # stdio transport
    ONTOLOGY_MEM_DB_PATH=wiki/topic/gov.db \\
        python -m ontology_mem.mcp

Configuration is via environment variables:

* ``ONTOLOGY_MEM_DB_PATH`` — SQLite file path (default ``ontology_mem.db``)
* ``ONTOLOGY_MEM_ACTOR``   — actor name written into the ledger
  (default ``ontology_mem_mcp``)
* ``ONTOLOGY_MEM_ENABLE_LLM_FALLBACK`` — ``1`` to attach
  :class:`~ontology_mem.providers.deepseek.DeepSeekFallback` when its
  credentials are present in the environment. Default off.
"""

from .server import build_server, run_stdio

__all__ = ["build_server", "run_stdio"]
