"""Direct diagnostic: does DeepSeek honour Anthropic-format thinking-disable?

Sends the same trivial prompt twice via the anthropic SDK against
DeepSeek's Anthropic-compatible endpoint:

1. No thinking field — should follow DeepSeek's default (enabled)
2. extra_body={"thinking": {"type": "disabled"}} — should suppress thinking

Prints the content-block type sequence for each call so we can see
whether ThinkingBlock appears or not.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env", override=False)

API_KEY = os.environ.get("Deepseek_Key") or os.environ.get("DEEPSEEK_API_KEY")
BASE_URL = os.environ.get("Base_Url") or "https://api.deepseek.com/anthropic"
MODEL = os.environ.get("Model") or "deepseek-v4-flash"

from anthropic import Anthropic  # noqa: E402

client = Anthropic(api_key=API_KEY, base_url=BASE_URL, timeout=30.0)

PROMPT = "What is 2+2? Respond with one digit."


def call(extra_body: dict | None = None) -> None:
    label = "thinking_default" if extra_body is None else "thinking_disabled"
    kwargs = {
        "model": MODEL,
        "max_tokens": 200,
        "messages": [{"role": "user", "content": PROMPT}],
    }
    if extra_body is not None:
        kwargs["extra_body"] = extra_body
    resp = client.messages.create(**kwargs)
    block_types = [type(b).__name__ for b in resp.content]
    thinking_block = next(
        (b for b in resp.content if type(b).__name__ == "ThinkingBlock"),
        None,
    )
    text_block = next(
        (b for b in resp.content if type(b).__name__ == "TextBlock"),
        None,
    )
    print(f"=== {label} ===")
    print(f"blocks: {block_types}")
    print(f"usage: in={resp.usage.input_tokens} out={resp.usage.output_tokens}")
    if thinking_block is not None:
        thinking_text = getattr(thinking_block, "thinking", "") or ""
        print(f"thinking ({len(thinking_text)} chars): {thinking_text[:120]!r}{'...' if len(thinking_text) > 120 else ''}")
    if text_block is not None:
        print(f"text: {(text_block.text or '').strip()[:80]!r}")
    print()


if __name__ == "__main__":
    print(f"host=api.deepseek.com  model={MODEL}\n")
    call(extra_body=None)
    call(extra_body={"thinking": {"type": "disabled"}})
