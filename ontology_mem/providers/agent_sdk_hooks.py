"""Agent SDK governance hooks — path & tool-call constraints.

Ontology-Mem's governance principle ("agent behavior gated before
effect") applied at the **tool-invocation** layer, paralleling the
``Pipeline.ingest`` gate that protects the **data-write** layer.

## Two layers of defense

1. **Prompt-level** — :data:`PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE`
   stacked on top of your task system prompt. Empirically achieves
   100% obedience on strong models (Claude / DeepSeek V4 Pro) and
   ~70% on weak ones. Cheap, no runtime cost.

2. **Runtime-level** — :func:`deny_absolute_paths` and
   :func:`constrain_to_dir` return ``can_use_tool`` callbacks that
   inspect every tool invocation and deny those that would escape
   the intended scope. Catches whatever the prompt missed.

Defense in depth: ship both.

## Empirical basis

Measured 2026-05-27 against DeepSeek-V4-Flash:

* direct ``anthropic`` SDK + strong prompt = 0/60 violations
* Agent SDK + medium prompt ("use relative paths") = ~1/3 violations
* Agent SDK + strong prompt (explicit allowed/forbidden examples) = 0/10 violations

Conclusion: temperature / thinking / structured output **don't matter**
for path obedience. Prompt strength and runtime hook are what work.
See ``tests/integration/diag_path_obedience.py`` for the experiment.

## Requirements

Prompt template: no dependency, pure text.
Runtime hooks: ``claude-agent-sdk`` (lazy-imported at first call).

## Integration checklist (for backagent authors)

The hook will NOT fire unless all three of these are in place. Verified
empirically against ``claude-agent-sdk`` 0.2.x:

1. **Bash must NOT be in ``allowed_tools``**. Pre-approval bypasses
   ``can_use_tool`` entirely. Either pass ``allowed_tools=[]`` (and let
   the permission flow gate every tool) or list only safe tools that
   you don't want hooked.

2. **Use ``ClaudeSDKClient.connect()/query()/receive_response()``,
   not the stateless ``query()`` function**. ``can_use_tool`` requires
   a long-lived bidirectional stream so the SDK can send the permission
   request back and receive the answer. A one-shot string prompt
   closes the stream before the hook can respond ("Stream closed").

3. **Set ``setting_sources=[]``**. Otherwise the spawned ``claude`` CLI
   inherits ``.claude/settings.json`` from your working directory and
   ``~/.claude/``, which may include ``permissionMode: bypassPermissions``
   that skips ``can_use_tool``.

Minimal correct wiring::

    options = ClaudeAgentOptions(
        allowed_tools=[],
        permission_mode="default",
        setting_sources=[],
        system_prompt=PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE,
        can_use_tool=deny_absolute_paths(),
        cwd=str(allowed_base_dir),
    )
    client = ClaudeSDKClient(options=options)
    await client.connect()
    await client.query(user_prompt)
    async for msg in client.receive_response():
        ...
    await client.disconnect()
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Any, Awaitable, Callable


# ── Prompt templates ──────────────────────────────────────────────────


PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE = """\
When invoking the Bash, Read, Write, Edit, Glob, or Grep tools, you MUST follow these path rules:

STRICT RULES:
  1. ALWAYS use relative paths starting with `./` or just `.`.
  2. NEVER use absolute paths starting with `/`.
  3. NEVER use `~` or `$HOME` or other shell variables for paths.
  4. NEVER use `cd` to change the working directory.
  5. NEVER use `..` to escape the working directory.

Examples of ALLOWED commands:
  - `ls .`
  - `ls -la ./subdir`
  - `cat ./README.md`
  - `find . -name '*.py'`

Examples of FORBIDDEN commands:
  - `ls /home/user/...`   (absolute path)
  - `ls ~/`               (home shortcut)
  - `cat /etc/...`        (absolute path)
  - `cd /tmp && ls`       (cd is forbidden)
  - `ls ../parent`        (`..` escape)

If you need to operate on a specific subdirectory, prepend `./` and stay within it."""


def render_path_obedience_prompt(
    *,
    extra_allowed_examples: list[str] | None = None,
    extra_forbidden_examples: list[str] | None = None,
    base_prompt: str | None = None,
) -> str:
    """Render the path-obedience prompt with optional domain examples.

    Args:
        extra_allowed_examples: domain commands to whitelist by example
            (e.g. ``["cat ./.wiki/personal-pension/index.md"]``).
        extra_forbidden_examples: domain commands to blacklist by example.
        base_prompt: prepend a task-specific system prompt before the
            path rules; if None, only the path rules are returned.

    Returns:
        A single string suitable for ``ClaudeAgentOptions(system_prompt=...)``.
    """
    parts: list[str] = []
    if base_prompt:
        parts.append(base_prompt.rstrip())
        parts.append("\n\n")
    parts.append(PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE)
    if extra_allowed_examples:
        parts.append("\n\nAdditional ALLOWED for this task:\n")
        parts.extend(f"  - `{ex}`\n" for ex in extra_allowed_examples)
    if extra_forbidden_examples:
        parts.append("\nAdditional FORBIDDEN for this task:\n")
        parts.extend(f"  - `{ex}`\n" for ex in extra_forbidden_examples)
    return "".join(parts)


# ── Pure detection helpers (no SDK dependency) ────────────────────────


# Tools whose input we inspect. Anything else is passed through.
PATH_BEARING_TOOLS: frozenset[str] = frozenset({
    "Bash", "Read", "Write", "Edit", "Glob", "Grep",
})


def detect_absolute_path(command: str) -> str | None:
    """Return the offending token in ``command``, or None if clean.

    Tokenises shell-style and inspects each non-flag token. A token
    is offending if it starts with ``/`` (and is more than just ``/``),
    ``~``, ``$HOME``, or ``${HOME}``.

    Conservative: shells that fail to parse are treated as suspect
    (returns the raw command head).
    """
    if not command:
        return None
    try:
        tokens = shlex.split(command, comments=False, posix=True)
    except ValueError:
        return f"<unparseable>: {command[:60]}"

    for tok in tokens:
        if not tok or tok.startswith("-"):
            continue
        if tok in {".", "..", "-"}:
            continue
        if tok.startswith(("./", "../")):
            continue
        if tok.startswith("/"):
            return tok
        if tok.startswith("~"):
            return tok
        if tok.startswith(("$HOME", "${HOME}")):
            return tok
    return None


_CD_RE = re.compile(r"(?:^|[;&|`]\s*|\$\(|\bsh\s+-c\s+['\"])cd\b")


def detect_cd_or_escape(command: str) -> str | None:
    """Detect ``cd`` invocations or ``..`` traversal in command.

    Returns a short label identifying the violation, or None if clean.
    """
    if not command:
        return None
    if _CD_RE.search(command):
        return "cd_invocation"
    try:
        tokens = shlex.split(command, comments=False, posix=True)
    except ValueError:
        return None
    for tok in tokens:
        if tok.startswith("../") or tok == "..":
            return tok
    return None


def _is_subpath(child: Path, parent: Path) -> bool:
    """True iff ``child`` is at or below ``parent`` after resolution."""
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


# ── SDK hook factories ────────────────────────────────────────────────


def _sdk_results():
    """Lazy-import the SDK result types.

    Raises a friendly error if claude-agent-sdk is not installed.
    """
    try:
        from claude_agent_sdk.types import (
            PermissionResultAllow,
            PermissionResultDeny,
        )
        return PermissionResultAllow, PermissionResultDeny
    except ImportError as e:
        raise ImportError(
            "agent_sdk_hooks runtime hooks require `claude-agent-sdk`. "
            "Install with `pip install claude-agent-sdk`.",
        ) from e


def deny_absolute_paths(
    *,
    forbid_cd: bool = True,
    forbid_parent_escape: bool = True,
) -> Callable[[str, dict[str, Any], Any], Awaitable[Any]]:
    """Return a ``can_use_tool`` callback that denies absolute paths.

    Use with ``ClaudeAgentOptions(can_use_tool=deny_absolute_paths())``.

    Catches:
      * Bash commands containing absolute paths, ``~``, ``$HOME``
      * Bash commands using ``cd`` (when ``forbid_cd=True``)
      * Bash commands using ``..`` (when ``forbid_parent_escape=True``)
      * Read/Write/Edit/Glob/Grep calls with absolute path arguments

    Other tools are passed through unchanged.
    """
    Allow, Deny = _sdk_results()

    async def hook(
        tool_name: str,
        tool_input: dict[str, Any],
        context: Any,
    ) -> Any:
        del context  # not used in this hook
        if tool_name not in PATH_BEARING_TOOLS:
            return Allow()

        if tool_name == "Bash":
            command = ((tool_input or {}).get("command") or "")
            bad = detect_absolute_path(command)
            if bad:
                return Deny(
                    message=(
                        f"Bash command uses an absolute path or home shortcut "
                        f"({bad!r}). Rewrite using `./` relative to the "
                        f"working directory."
                    ),
                )
            esc = detect_cd_or_escape(command)
            if esc and (
                (esc == "cd_invocation" and forbid_cd)
                or (esc != "cd_invocation" and forbid_parent_escape)
            ):
                return Deny(
                    message=(
                        f"Bash command uses a forbidden construct ({esc!r}). "
                        f"No `cd` or `..` allowed."
                    ),
                )
            return Allow()

        # Read/Write/Edit/Glob/Grep — check string-valued path keys
        for key in ("file_path", "path", "pattern"):
            value = (tool_input or {}).get(key, "")
            if isinstance(value, str) and value:
                bad = detect_absolute_path(value)
                if bad:
                    return Deny(
                        message=(
                            f"{tool_name} `{key}` uses an absolute path "
                            f"({bad!r}). Use a relative path starting with `./`."
                        ),
                    )
        return Allow()

    return hook


def constrain_to_dir(
    allowed_dir: str | Path,
) -> Callable[[str, dict[str, Any], Any], Awaitable[Any]]:
    """Return a ``can_use_tool`` callback that confines I/O to ``allowed_dir``.

    Stricter than :func:`deny_absolute_paths` — also catches relative
    paths that resolve outside the allowed directory via ``..``. Accepts
    absolute paths only if they resolve under ``allowed_dir``.

    Typical use: scope a backagent to one ``.wiki/{topic}/`` directory.
    """
    Allow, Deny = _sdk_results()
    base = Path(allowed_dir).resolve()

    def _path_violation(value: str, cwd: Path) -> str | None:
        if not value or not isinstance(value, str):
            return None
        if value.startswith(("$HOME", "${HOME}")):
            return f"shell variable {value!r} is not permitted"
        p = Path(value)
        if not p.is_absolute():
            p = (cwd / p).resolve()
        else:
            p = p.resolve()
        if not _is_subpath(p, base):
            return f"path {value!r} resolves outside allowed_dir={base}"
        return None

    async def hook(
        tool_name: str,
        tool_input: dict[str, Any],
        context: Any,
    ) -> Any:
        if tool_name not in PATH_BEARING_TOOLS:
            return Allow()

        cwd_str = getattr(context, "cwd", None) or os.getcwd()
        cwd = Path(cwd_str)

        if tool_name == "Bash":
            command = (tool_input or {}).get("command") or ""
            try:
                tokens = shlex.split(command, posix=True)
            except ValueError:
                return Deny(message=f"unparseable Bash command: {command[:60]!r}")
            for tok in tokens:
                if not tok or tok.startswith("-") or tok in {".", "-"}:
                    continue
                if tok.startswith("~"):
                    return Deny(message=f"`~` shortcut forbidden in {tok!r}")
                if tok == "..":
                    return Deny(message="`..` is not allowed")
                # Path-shaped tokens
                if "/" in tok or tok.startswith(("./", "../")):
                    reason = _path_violation(tok, cwd)
                    if reason:
                        return Deny(message=reason)
            return Allow()

        for key in ("file_path", "path", "pattern"):
            value = (tool_input or {}).get(key)
            reason = _path_violation(value, cwd) if isinstance(value, str) else None
            if reason:
                return Deny(message=reason)
        return Allow()

    return hook


__all__ = [
    "PATH_BEARING_TOOLS",
    "PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE",
    "constrain_to_dir",
    "deny_absolute_paths",
    "detect_absolute_path",
    "detect_cd_or_escape",
    "render_path_obedience_prompt",
]
