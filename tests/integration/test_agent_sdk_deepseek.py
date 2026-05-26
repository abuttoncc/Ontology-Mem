"""Smoke test for claude-agent-sdk pointed at DeepSeek's Anthropic-compatible endpoint.

What this validates:
- Agent SDK accepts ANTHROPIC_BASE_URL pointing at a third-party endpoint
- DeepSeek implements Messages API well enough for the SDK's built-in
  tools (Bash, Glob) to round-trip — i.e. the tool_use / tool_result
  protocol is wire-compatible
- A simple multi-turn agent loop completes without protocol errors

What this does NOT validate (still open questions):
- Whether sub-agents / hooks / MCP integration behave the same
- Whether streaming event shape (content_block_delta etc.) is fully compatible
- Whether DeepSeek's model follows the Claude tool-use instruction style
  closely enough for complex tasks

Run with:  python tests/integration/test_agent_sdk_deepseek.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# Load .env BEFORE importing the SDK so the subprocess inherits env vars.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _setup_env() -> tuple[str, str]:
    """Translate user's .env names into ANTHROPIC_* canonical vars.

    Returns the model name and the (redacted) base URL host for logging.
    """
    key = (
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or os.environ.get("Deepseek_Key")
    )
    base_url = (
        os.environ.get("ANTHROPIC_BASE_URL")
        or os.environ.get("DEEPSEEK_BASE_URL")
        or os.environ.get("Base_Url")
        or "https://api.deepseek.com/anthropic"
    )
    model = (
        os.environ.get("ANTHROPIC_MODEL")
        or os.environ.get("DEEPSEEK_MODEL")
        or os.environ.get("Model")
        or "deepseek-v4-flash"
    )
    if not key:
        raise SystemExit("No API key found in env or .env")

    os.environ["ANTHROPIC_API_KEY"] = key
    os.environ["ANTHROPIC_BASE_URL"] = base_url
    # Some SDKs/proxies also check these; harmless if unused.
    os.environ.setdefault("ANTHROPIC_AUTH_TOKEN", key)

    # Just the host, for log output (no key leakage).
    host = base_url.split("//", 1)[-1].split("/", 1)[0]
    return model, host


async def main() -> int:
    model, host = _setup_env()
    print(f"→ host={host}")
    print(f"→ model={model}")
    print()

    # Import AFTER env setup so the SDK reads our overrides.
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ResultMessage,
        SystemMessage,
        TextBlock,
        ToolUseBlock,
        query,
    )

    options = ClaudeAgentOptions(
        allowed_tools=["Bash", "Glob"],
        model=model,
        max_turns=4,
        # Thinking enabled by default on DeepSeek V4 — let the model
        # think; we just consume the resulting text/tool_use blocks.
        system_prompt=(
            "You are a concise assistant. Use tools when needed. "
            "When invoking Bash, always use relative paths "
            "(e.g. `ls .` not `ls /some/path`). "
            "Answer briefly."
        ),
        # Constrain cwd to project root so the SDK doesn't default to $HOME.
        cwd=str(PROJECT_ROOT),
    )

    print("=== Query: list top-level files ===")
    saw_tool_use = False
    saw_final_text = False
    exit_code = 0
    try:
        async for msg in query(
            prompt=(
                "List the top-level files and directories in the current "
                "working directory. Use the Bash tool with `ls`, then "
                "summarise in one line."
            ),
            options=options,
        ):
            cls = type(msg).__name__
            if isinstance(msg, SystemMessage):
                print(f"[{cls}] subtype={msg.subtype}")
            elif isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        text = (block.text or "").strip()
                        if text:
                            saw_final_text = True
                            print(f"[assistant text] {text[:300]}")
                    elif isinstance(block, ToolUseBlock):
                        saw_tool_use = True
                        cmd_preview = block.input.get("command", "") if isinstance(block.input, dict) else ""
                        print(f"[tool_use] {block.name}: {cmd_preview!r}")
                    else:
                        print(f"[assistant block] {type(block).__name__}")
            elif isinstance(msg, ResultMessage):
                print(f"[result] is_error={msg.is_error} duration={msg.duration_ms}ms cost={msg.total_cost_usd}")
                if msg.is_error:
                    exit_code = 1
            else:
                print(f"[{cls}] {msg}")
    except Exception as e:
        print(f"!! exception: {type(e).__name__}: {e}")
        return 2

    print()
    print(f"saw_tool_use={saw_tool_use}  saw_final_text={saw_final_text}")
    return exit_code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
