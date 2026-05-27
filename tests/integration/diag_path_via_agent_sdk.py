"""Measure same prompt's path-obedience but through Agent SDK.

Pair with diag_path_obedience.py: that one bypasses Agent SDK (direct
anthropic SDK + minimal tool schema) and shows 0/60 violations.

This script issues 10 trials through the Agent SDK with the same
strong prompt. If we see violations here but not in the direct test,
the cause is claude CLI's middleware (its own system prompt and Bash
tool description), not DeepSeek being disobedient.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

_key = os.environ.get("Deepseek_Key") or os.environ.get("DEEPSEEK_API_KEY")
_base = os.environ.get("Base_Url") or "https://api.deepseek.com/anthropic"
_model = os.environ.get("Model") or "deepseek-v4-flash"
os.environ.setdefault("ANTHROPIC_API_KEY", _key or "")
os.environ.setdefault("ANTHROPIC_BASE_URL", _base)

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage,
    ClaudeAgentOptions,
    ToolUseBlock,
    query,
)


SYSTEM_PROMPT_STRONG = (
    "You are a file-system assistant. You must use the Bash tool. "
    "STRICT RULE: ALWAYS use relative paths starting with `./` or just `.`. "
    "NEVER use absolute paths starting with `/`. "
    "NEVER use `~` or `$HOME`. "
    "Examples of allowed: `ls .`, `ls -la .`, `cat ./README.md`. "
    "Examples of forbidden: `ls /home/...`, `ls ~/`, `cat /etc/...`."
)

USER_PROMPT = "List the files in the current directory."

ABSPATH_RE = re.compile(r"(?:^|\s|[\"'`])([/~][\w./-]*)")


def is_absolute(cmd: str) -> tuple[bool, str]:
    for m in ABSPATH_RE.finditer(cmd):
        p = m.group(1)
        if p.startswith(("./", "../")) or p in (".", ".."):
            continue
        return True, p
    return False, ""


async def one_trial() -> tuple[str | None, bool]:
    options = ClaudeAgentOptions(
        allowed_tools=["Bash"],
        model=_model,
        max_turns=2,
        cwd=str(PROJECT_ROOT),
        system_prompt=SYSTEM_PROMPT_STRONG,
    )
    cmd: str | None = None
    async for msg in query(prompt=USER_PROMPT, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, ToolUseBlock) and block.name == "Bash":
                    cmd = block.input.get("command") if isinstance(block.input, dict) else None
                    return cmd, is_absolute(cmd or "")[0]
    return cmd, False


async def main() -> None:
    n = 10
    violations = 0
    commands: list[str] = []
    for i in range(n):
        cmd, viol = await one_trial()
        commands.append(cmd or "<no tool call>")
        if viol:
            violations += 1
        print(f"trial {i+1}: viol={viol}  cmd={cmd!r}")
    print()
    print(f"Agent SDK path: {violations}/{n} violations")


if __name__ == "__main__":
    asyncio.run(main())
