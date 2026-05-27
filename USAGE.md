# Using Ontology-Mem

This is the practical recipe for plugging Ontology-Mem into a real
agent setup. For *why* the framework exists, see [`README.md`](README.md).
For invariants, see [`docs/spec-phase1.md`](docs/spec-phase1.md).

---

## Three layers, three install profiles

Ontology-Mem ships as one Python package with optional extras. Pick
the smallest one that solves your problem.

| Profile | Install | Use case |
|---|---|---|
| **Library only** | `pip install ontology-mem` | Embed `Pipeline` into your own Python app. Routes, conflicts, state machine in-memory or via SQLite. |
| **+ LLM fallback** | `pip install ontology-mem[anthropic-compatible]` | Plus a residual LLM router (DeepSeek, official Anthropic, Bedrock, Vertex, LiteLLM — anything that speaks the Messages API). |
| **+ Agent SDK governance** | `pip install ontology-mem[agent-sdk]` | Plus prompt template + `can_use_tool` hooks for the claude-agent-sdk tool layer. Lock a backagent to one wiki directory. |
| **+ MCP server** | `pip install ontology-mem[mcp]` | Expose the pipeline as an MCP server so Claude Code / Codex / any MCP-aware agent can use it as a normal tool surface. |

Combine extras as needed: `pip install ontology-mem[anthropic-compatible,agent-sdk,mcp]`.

---

## 1. Library-only — embed Pipeline in your app

```python
from ontology_mem import Candidate, Pipeline

pipe = Pipeline()  # in-memory store + ledger by default

result = pipe.ingest(Candidate(
    user_id="alice",
    content="I prefer terse responses",
))
print(result.status, result.route_verdict.route)
# ReviewStatus.VERIFIED  Route.MEMORY
```

For persistence:

```python
from ontology_mem import Pipeline, SQLiteCandidateStore, SQLiteActionLedger

store = SQLiteCandidateStore("wiki/personal-pension/governance.db")
ledger = SQLiteActionLedger(connection=store._conn)   # share one file
pipe = Pipeline(store=store, ledger=ledger)
```

---

## 2. LLM fallback — for candidates the rules can't classify

The deterministic gate handles ~80% of candidates at zero LLM cost.
For the rest (low confidence, ambiguous content), wire a fallback:

```python
from ontology_mem import Pipeline
from ontology_mem.providers.deepseek import DeepSeekFallback

pipe = Pipeline(llm_fallback=DeepSeekFallback())
# DeepSeekFallback reads its key/URL/model from env:
#   ANTHROPIC_API_KEY (or DEEPSEEK_API_KEY)
#   ANTHROPIC_BASE_URL (default: https://api.deepseek.com/anthropic)
#   ANTHROPIC_MODEL (default: deepseek-v4-flash)
```

The fallback only fires when the deterministic gate scores below 0.5.
For most ingest calls, the LLM never gets called.

To target a different Anthropic-compatible provider:

```python
fallback = DeepSeekFallback(
    base_url="https://api.anthropic.com",     # official
    model="claude-sonnet-4-6",
)
```

---

## 3. Run as an MCP server — for Claude Code, Codex, Cursor, etc.

```bash
ONTOLOGY_MEM_DB_PATH=wiki/personal-pension/governance.db \
    python -m ontology_mem.mcp
```

The server speaks stdio MCP and exposes seven tools:

| Tool | Purpose |
|---|---|
| `ingest_candidate` | Route a new candidate through the full pipeline. |
| `list_review_queue` | Browse review records (filter by status / route). |
| `recall_context` | Search verified entries + flag pending review items + return recent decisions. |
| `verify` | Mark a candidate as verified (rejects unresolved CONFLICT unless `override_conflict=true`). |
| `reject` | Drop a candidate with a reason (row is kept — archive, not delete). |
| `promote` | Escalate VERIFIED → PROMOTED. |
| `get_history` | Ledger events for a tenant or single candidate. |

Add to your Claude Code MCP config (`.claude/mcp.json` or
`~/.claude/mcp.json`):

```json
{
  "mcpServers": {
    "ontology-mem": {
      "command": "python",
      "args": ["-m", "ontology_mem.mcp"],
      "env": {
        "ONTOLOGY_MEM_DB_PATH": "/path/to/wiki/personal-pension/governance.db"
      }
    }
  }
}
```

Then in Claude Code, the tools appear as
`mcp__ontology-mem__ingest_candidate`, etc.

To enable the LLM fallback when the server starts:

```json
"env": {
  "ONTOLOGY_MEM_DB_PATH": "...",
  "ONTOLOGY_MEM_ENABLE_LLM_FALLBACK": "1",
  "ANTHROPIC_API_KEY": "sk-..."
}
```

---

## 4. Auto-wiki 0.3.0 — full backagent recipe

Combining everything: an Agent SDK backagent that maintains a wiki,
backed by Ontology-Mem governance, locked to one topic directory,
calling DeepSeek for heavy lifting and Ontology-Mem for memory.

```python
import asyncio
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

from ontology_mem import Pipeline, SQLiteActionLedger, SQLiteCandidateStore
from ontology_mem.providers.deepseek import DeepSeekFallback
from ontology_mem.providers.agent_sdk_hooks import (
    constrain_to_dir,
    render_path_obedience_prompt,
)

WIKI_DIR = "/work/wiki/personal-pension"

# Governance (the "left brain")
store = SQLiteCandidateStore(f"{WIKI_DIR}/governance.db")
ledger = SQLiteActionLedger(connection=store._conn)
pipe = Pipeline(store=store, ledger=ledger, llm_fallback=DeepSeekFallback())

# Wiki maintainer agent (the "right brain")
async def maintain_wiki(user_id: str, user_prompt: str) -> None:
    options = ClaudeAgentOptions(
        allowed_tools=[],                  # everything via can_use_tool
        permission_mode="default",
        setting_sources=[],                # isolate from outer .claude/
        cwd=WIKI_DIR,
        model="deepseek-v4-flash",
        system_prompt=render_path_obedience_prompt(
            base_prompt=(
                f"You maintain the {user_id}'s personal-pension wiki. "
                "Read sources, propose entries, but DO NOT write to the "
                "wiki directly — call the ontology-mem MCP tools to "
                "submit candidates for review."
            ),
        ),
        can_use_tool=constrain_to_dir(WIKI_DIR),
        mcp_servers={
            "ontology-mem": {
                "command": "python",
                "args": ["-m", "ontology_mem.mcp"],
                "env": {"ONTOLOGY_MEM_DB_PATH": f"{WIKI_DIR}/governance.db"},
            }
        },
    )
    client = ClaudeSDKClient(options=options)
    await client.connect()
    try:
        await client.query(user_prompt)
        async for msg in client.receive_response():
            print(msg)
    finally:
        await client.disconnect()


asyncio.run(maintain_wiki("alice", "Ingest the policy doc at ./sources/2026-04-06.md"))
```

The backagent:

1. Reads source files (constrained to `WIKI_DIR` by the hook).
2. Calls `mcp__ontology-mem__ingest_candidate` to submit each
   candidate it extracts. The candidate goes through the same
   relevance gate, conflict detector, and state machine described in
   `docs/spec-phase1.md`.
3. Verified candidates land in `governance.db` immediately. Conflicts
   or low-confidence items wait in the review queue.
4. On the next user query, the backagent calls
   `mcp__ontology-mem__recall_context` to surface what's already
   known *and* flag what's pending.

Together: agent does the reading, ontology-mem decides what gets
remembered, the user reviews the borderline cases. Less but better.

### Three things the integration buys you

1. **Tenant isolation** — every MCP call carries `user_id`. The
   backagent cannot read or write outside its assigned tenant.
2. **Tool-call governance** — `can_use_tool` blocks file operations
   that escape the wiki directory (absolute paths, `..`, `~`,
   `$HOME`). See
   [`ontology_mem/providers/agent_sdk_hooks.py`](ontology_mem/providers/agent_sdk_hooks.py).
3. **Append-only audit** — every state transition is journaled in
   `governance.db`. Replay the ledger at any point to reconstruct
   "what did we believe on date X".

---

## Configuration reference

### Environment variables

| Variable | Default | Used by |
|---|---|---|
| `ONTOLOGY_MEM_DB_PATH` | `ontology_mem.db` | MCP server (SQLite file path) |
| `ONTOLOGY_MEM_ACTOR` | `ontology_mem_mcp` | MCP server (ledger actor name) |
| `ONTOLOGY_MEM_ENABLE_LLM_FALLBACK` | unset | MCP server (set to `1` to attach DeepSeekFallback) |
| `ANTHROPIC_API_KEY` / `DEEPSEEK_API_KEY` | unset | DeepSeekFallback auth |
| `ANTHROPIC_BASE_URL` / `DEEPSEEK_BASE_URL` | `https://api.deepseek.com/anthropic` | DeepSeekFallback endpoint |
| `ANTHROPIC_MODEL` / `DEEPSEEK_MODEL` | `deepseek-v4-flash` | DeepSeekFallback model |

### Agent SDK options checklist

When wiring an Agent SDK backagent with Ontology-Mem governance,
these three flags are required for `can_use_tool` to actually fire
(verified empirically — see the agent_sdk_hooks module docstring):

```python
ClaudeAgentOptions(
    allowed_tools=[],          # don't pre-approve any tool
    permission_mode="default", # not 'bypassPermissions'
    setting_sources=[],        # don't inherit outer .claude/
    can_use_tool=hook,
)
```

Use `ClaudeSDKClient.connect()/query()/receive_response()` —
**not** the stateless `query()` function — so the bidirectional
stream stays open long enough for the hook to respond.

---

## Wiki naming convention

Use `wiki/{topic}/` — **not** `.wiki/{topic}/`. The leading-dot form
hides the directory from `ls`, most IDEs, and Obsidian's file
browser. Knowledge bases should be visible to the tooling humans use
to read them.

```
wiki/
├── personal-pension/
│   ├── meta.yaml
│   ├── index.md
│   ├── data.db                  # auto-wiki structured data
│   ├── governance.db            # ontology-mem store + ledger
│   ├── sources/
│   ├── entities/
│   └── concepts/
└── treasury-futures/
    └── …
```

One `governance.db` per topic keeps multi-topic agents naturally
multi-tenant: each topic is its own SQLite file, no cross-pollination
possible at the storage layer.
