"""Demonstrate the ``origin_role`` policy difference.

Same content; one comes from the user, the other from the agent. Only
the user-origin candidate auto-routes to ``memory``.
"""

from __future__ import annotations

from ontology_mem import Candidate, OriginRole, Pipeline


def main() -> None:
    pipe = Pipeline()
    content = "I prefer terse responses"

    user_record = pipe.ingest(Candidate(
        user_id="demo",
        content=content,
        origin_role=OriginRole.USER,
    ))
    agent_record = pipe.ingest(Candidate(
        user_id="demo",
        content=content,
        origin_role=OriginRole.AGENT,
    ))

    def _line(label: str, rec) -> str:
        route = rec.route_verdict.route.value if rec.route_verdict else "?"
        return f"{label:<14} route={route:<14} status={rec.status.value}"

    print(_line("user-origin:", user_record))
    print(_line("agent-origin:", agent_record))


if __name__ == "__main__":
    main()
