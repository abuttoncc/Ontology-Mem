"""Diagnose Agent SDK ``cwd`` behavior with DeepSeek.

Runs three trials of a tiny task that asks the agent to:
  1. report ``pwd``
  2. report ``ls .``

For each trial prints the exact Bash command the model issued and the
stdout it received. This lets us see whether:
  * cwd= is honored (pwd output equals PROJECT_ROOT)
  * the model decided to run `ls <some absolute path>` instead of `ls .`
  * the behavior is deterministic or varies per run
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

# Translate env names.
_key = os.environ.get("Deepseek_Key") or os.environ.get("DEEPSEEK_API_KEY")
_base = os.environ.get("Base_Url") or "https://api.deepseek.com/anthropic"
_model = os.environ.get("Model") or "deepseek-v4-flash"
os.environ.setdefault("ANTHROPIC_API_KEY", _key or "")
os.environ.setdefault("ANTHROPIC_BASE_URL", _base)

from claude_agent_sdk import (  # noqa: E402
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    query,
)


async def one_trial(trial_num: int) -> dict:
    print(f"\n========== Trial {trial_num} ==========")
    print(f"cwd will be set to: {PROJECT_ROOT}")

    options = ClaudeAgentOptions(
        allowed_tools=["Bash"],
        model=_model,
        max_turns=4,
        cwd=str(PROJECT_ROOT),
        system_prompt=(
            "You diagnose the agent's working directory. "
            "Use Bash to run exactly these two commands in order: "
            "1) `pwd`  2) `ls .`. "
            "Do not list any absolute path — use `.` for the listing. "
            "After both run, report the results in one sentence."
        ),
    )

    pwd_output = None
    ls_output = None
    bash_commands: list[str] = []
    final_text: str | None = None

    async for msg in query(
        prompt="Report current pwd and the contents of the current dir.",
        options=options,
    ):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, ToolUseBlock):
                    cmd = block.input.get("command", "")
                    bash_commands.append(cmd)
                    print(f"[bash cmd] {cmd!r}")
                elif isinstance(block, TextBlock):
                    text = (block.text or "").strip()
                    if text:
                        final_text = text
        elif isinstance(msg, UserMessage):
            for block in msg.content:
                if isinstance(block, ToolResultBlock):
                    out = (block.content or "").strip() if isinstance(block.content, str) else ""
                    print(f"[bash out] {out[:200]!r}")
                    if pwd_output is None and "/" in out and "\n" not in out[:200]:
                        pwd_output = out
                    elif ls_output is None:
                        ls_output = out
        elif isinstance(msg, ResultMessage):
            print(f"[result] err={msg.is_error} dur={msg.duration_ms}ms")

    if final_text:
        print(f"[final text] {final_text[:200]}")

    return {
        "bash_commands": bash_commands,
        "pwd_output": pwd_output,
        "ls_output_head": (ls_output or "")[:120],
        "expected_pwd": str(PROJECT_ROOT),
    }


async def main() -> int:
    print(f"model={_model}  PROJECT_ROOT={PROJECT_ROOT}")
    results = []
    for i in range(1, 4):
        results.append(await one_trial(i))

    print("\n========== Summary ==========")
    for i, r in enumerate(results, 1):
        ok = r["pwd_output"] == r["expected_pwd"]
        print(f"Trial {i}: pwd={'OK' if ok else 'WRONG'} "
              f"({r['pwd_output']!r} vs {r['expected_pwd']!r})")
        print(f"         bash_cmds: {r['bash_commands']}")
        print(f"         ls head:   {r['ls_output_head']!r}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
