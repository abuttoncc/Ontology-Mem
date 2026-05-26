"""Storage / authority / ledger Protocols and in-memory implementations.

Also re-exports ``agent_sdk_hooks`` — governance helpers for the
claude-agent-sdk tool-invocation layer. Hooks lazy-import their SDK
dependency, so importing this package does not require the SDK to be
installed.
"""

from . import agent_sdk_hooks
from .agent_sdk_hooks import (
    PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE,
    constrain_to_dir,
    deny_absolute_paths,
    detect_absolute_path,
    detect_cd_or_escape,
    render_path_obedience_prompt,
)
from .authority import AuthorityProvider, DictAuthority, NullAuthority
from .ledger import ActionLedger, InMemoryActionLedger, LedgerEvent
from .sqlite import SQLiteActionLedger, SQLiteCandidateStore
from .store import CandidateStore, InMemoryCandidateStore

__all__ = [
    "ActionLedger",
    "AuthorityProvider",
    "CandidateStore",
    "DictAuthority",
    "InMemoryActionLedger",
    "InMemoryCandidateStore",
    "LedgerEvent",
    "NullAuthority",
    "PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE",
    "SQLiteActionLedger",
    "SQLiteCandidateStore",
    "agent_sdk_hooks",
    "constrain_to_dir",
    "deny_absolute_paths",
    "detect_absolute_path",
    "detect_cd_or_escape",
    "render_path_obedience_prompt",
]
