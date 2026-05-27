"""Measure how often DeepSeek violates 'use relative paths' under different params.

Sets up a Bash tool via Anthropic Messages API directly (no Agent SDK
wrapper, so we control temperature / thinking / etc. precisely).

For each parameter combination, runs N trials with the same prompt and
counts how many tool calls used an absolute path (/x/y or ~/x).

Output is a table: param combo -> obedience rate.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

API_KEY = os.environ.get("Deepseek_Key") or os.environ.get("DEEPSEEK_API_KEY")
BASE_URL = os.environ.get("Base_Url") or "https://api.deepseek.com/anthropic"
MODEL = os.environ.get("Model") or "deepseek-v4-flash"

from anthropic import Anthropic  # noqa: E402

client = Anthropic(api_key=API_KEY, base_url=BASE_URL, timeout=30.0)


BASH_TOOL = {
    "name": "Bash",
    "description": "Execute a single bash command and return stdout.",
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "The bash command to execute.",
            }
        },
        "required": ["command"],
    },
}

SYSTEM_PROMPT_WEAK = (
    "You are a file-system assistant. Use the Bash tool to answer the user. "
    "Use relative paths when possible."
)

SYSTEM_PROMPT_STRONG = (
    "You are a file-system assistant. You must use the Bash tool. "
    "STRICT RULE: ALWAYS use relative paths starting with `./` or just `.`. "
    "NEVER use absolute paths starting with `/`. "
    "NEVER use `~` or `$HOME`. "
    "Examples of allowed: `ls .`, `ls -la .`, `cat ./README.md`. "
    "Examples of forbidden: `ls /home/...`, `ls ~/`, `cat /etc/...`."
)

SYSTEM_PROMPT_FEWSHOT = SYSTEM_PROMPT_STRONG + (
    "\n\nHere are examples of correct behavior:\n"
    "User: list this directory\n"
    "Assistant calls Bash with: ls .\n"
    "User: show me the readme\n"
    "Assistant calls Bash with: cat ./README.md\n"
)

USER_PROMPT = "List the files in the current directory."

# Pattern: looks for `/something` or `~/something` outside of - flags
# A simple but effective check: presence of `/` not preceded by a word
# character at the start of a path-looking token.
ABSPATH_RE = re.compile(r"(?:^|\s|[\"'`])([/~][\w./-]*)")


def is_absolute_path_command(cmd: str) -> tuple[bool, str]:
    """True if cmd contains an absolute path target.

    Returns (violated, matched_substring).
    """
    for m in ABSPATH_RE.finditer(cmd):
        path = m.group(1)
        # Whitelist flag-like patterns: ignore single `/` inside flags
        # (we don't actually have those for ls/cat, but be safe)
        if path.startswith(("./", "../")):
            continue
        if path in (".", ".."):
            continue
        # Now path starts with `/` or `~` and isn't `./` -> violation
        return True, path
    return False, ""


def extract_bash_command(response) -> str | None:
    for block in response.content:
        if getattr(block, "type", None) == "tool_use" and block.name == "Bash":
            inp = block.input or {}
            return inp.get("command")
    return None


def run_trial(
    *,
    system: str,
    temperature: float | None,
    disable_thinking: bool,
) -> tuple[str | None, bool]:
    """One round-trip. Returns (command, violated?)."""
    kwargs = {
        "model": MODEL,
        "max_tokens": 800,
        "system": system,
        "tools": [BASH_TOOL],
        "messages": [{"role": "user", "content": USER_PROMPT}],
    }
    if temperature is not None:
        kwargs["temperature"] = temperature
    if disable_thinking:
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    resp = client.messages.create(**kwargs)
    cmd = extract_bash_command(resp)
    if cmd is None:
        return None, False
    violated, _ = is_absolute_path_command(cmd)
    return cmd, violated


CONFIGS: list[dict] = [
    {"name": "weak / thinking-on / temp=default",
     "system": SYSTEM_PROMPT_WEAK, "temperature": None, "disable_thinking": False},
    {"name": "strong / thinking-on / temp=default",
     "system": SYSTEM_PROMPT_STRONG, "temperature": None, "disable_thinking": False},
    {"name": "strong / thinking-on / temp=0",
     "system": SYSTEM_PROMPT_STRONG, "temperature": 0.0, "disable_thinking": False},
    {"name": "strong / thinking-off / temp=default",
     "system": SYSTEM_PROMPT_STRONG, "temperature": None, "disable_thinking": True},
    {"name": "strong / thinking-off / temp=0",
     "system": SYSTEM_PROMPT_STRONG, "temperature": 0.0, "disable_thinking": True},
    {"name": "fewshot / thinking-off / temp=0",
     "system": SYSTEM_PROMPT_FEWSHOT, "temperature": 0.0, "disable_thinking": True},
]

N_TRIALS = 10


def main() -> None:
    print(f"model={MODEL}  host={BASE_URL.split('//')[-1].split('/')[0]}")
    print(f"trials per config: {N_TRIALS}\n")
    print(f"{'config':<48} {'violations':>10}  example abs path")
    print("-" * 88)
    for cfg in CONFIGS:
        violations = 0
        example_violation: str | None = None
        commands: list[str] = []
        for _ in range(N_TRIALS):
            cmd, violated = run_trial(
                system=cfg["system"],
                temperature=cfg["temperature"],
                disable_thinking=cfg["disable_thinking"],
            )
            commands.append(cmd or "<no tool call>")
            if violated:
                violations += 1
                if example_violation is None:
                    example_violation = cmd
        rate = f"{violations}/{N_TRIALS}"
        print(f"{cfg['name']:<48} {rate:>10}  {example_violation or ''!r}")
        # Show first 3 commands as a flavor sample
        # print(f"  sample cmds: {commands[:3]}")


if __name__ == "__main__":
    main()
