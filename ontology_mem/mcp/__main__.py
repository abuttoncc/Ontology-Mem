"""``python -m ontology_mem.mcp`` entry point — starts the stdio server."""

from .server import run_stdio


if __name__ == "__main__":  # pragma: no cover
    run_stdio()
