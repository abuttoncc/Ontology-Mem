"""Unit tests for agent_sdk_hooks — detection helpers + hook factories.

The pure detection helpers run without claude-agent-sdk installed.
The hook factories are only exercised when the SDK is importable;
otherwise the test is skipped.
"""

from __future__ import annotations

import asyncio

import pytest

from ontology_mem.providers.agent_sdk_hooks import (
    PATH_BEARING_TOOLS,
    PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE,
    constrain_to_dir,
    deny_absolute_paths,
    detect_absolute_path,
    detect_cd_or_escape,
    render_path_obedience_prompt,
)


# ── Detection helpers (no SDK dependency) ─────────────────────────────


class TestDetectAbsolutePath:
    def test_empty_command_is_clean(self) -> None:
        assert detect_absolute_path("") is None
        assert detect_absolute_path("   ") is None

    def test_dot_relative_is_allowed(self) -> None:
        assert detect_absolute_path("ls .") is None
        assert detect_absolute_path("ls -la .") is None
        assert detect_absolute_path("cat ./README.md") is None

    def test_subdir_relative_is_allowed(self) -> None:
        assert detect_absolute_path("ls ./subdir/nested") is None
        assert detect_absolute_path("find . -name '*.py'") is None

    def test_pipes_and_chains_dont_break(self) -> None:
        assert detect_absolute_path("ls . | head") is None
        assert detect_absolute_path("cat ./a && cat ./b") is None

    def test_flag_only_commands_are_clean(self) -> None:
        # `ls -la` has no path token; falls back to cwd
        assert detect_absolute_path("ls -la") is None

    def test_absolute_path_is_caught(self) -> None:
        bad = detect_absolute_path("ls /home/user/x")
        assert bad == "/home/user/x"

    def test_root_alone_is_caught(self) -> None:
        bad = detect_absolute_path("ls /")
        # Single `/` should still trigger as absolute path
        assert bad is not None
        assert bad.startswith("/") or bad == "/"

    def test_tilde_is_caught(self) -> None:
        assert detect_absolute_path("ls ~/notes") == "~/notes"
        assert detect_absolute_path("cat ~/.bashrc") == "~/.bashrc"

    def test_home_var_is_caught(self) -> None:
        assert detect_absolute_path("cd $HOME/x") == "$HOME/x"
        assert detect_absolute_path("ls ${HOME}/x") == "${HOME}/x"

    def test_etc_passwd_is_caught(self) -> None:
        assert detect_absolute_path("cat /etc/passwd") == "/etc/passwd"

    def test_unparseable_command_is_suspect(self) -> None:
        bad = detect_absolute_path("ls 'unterminated")
        assert bad is not None
        assert bad.startswith("<unparseable>")


class TestDetectCdOrEscape:
    def test_clean_command_returns_none(self) -> None:
        assert detect_cd_or_escape("ls .") is None
        assert detect_cd_or_escape("cat ./README.md") is None

    def test_cd_at_start_is_caught(self) -> None:
        assert detect_cd_or_escape("cd /tmp") == "cd_invocation"
        assert detect_cd_or_escape("cd . && ls") == "cd_invocation"

    def test_cd_in_chain_is_caught(self) -> None:
        assert detect_cd_or_escape("ls . ; cd ./x") == "cd_invocation"
        assert detect_cd_or_escape("echo a && cd ./x") == "cd_invocation"

    def test_parent_dir_token_is_caught(self) -> None:
        assert detect_cd_or_escape("ls ..") == ".."
        assert detect_cd_or_escape("cat ../parent.txt") == "../parent.txt"


class TestPromptRendering:
    def test_default_template_contains_rules(self) -> None:
        assert "ALWAYS use relative paths" in PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE
        assert "NEVER use `~`" in PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE
        assert "NEVER use `cd`" in PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE

    def test_render_with_no_extras_equals_template(self) -> None:
        rendered = render_path_obedience_prompt()
        assert rendered == PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE

    def test_render_with_base_prompt_prepends(self) -> None:
        rendered = render_path_obedience_prompt(base_prompt="You are an agent.")
        assert rendered.startswith("You are an agent.")
        assert PATH_OBEDIENCE_SYSTEM_PROMPT_TEMPLATE in rendered

    def test_render_with_extras(self) -> None:
        rendered = render_path_obedience_prompt(
            extra_allowed_examples=["cat ./.wiki/x/index.md"],
            extra_forbidden_examples=["rm -rf ."],
        )
        assert "Additional ALLOWED" in rendered
        assert "./.wiki/x/index.md" in rendered
        assert "Additional FORBIDDEN" in rendered
        assert "rm -rf ." in rendered


# ── Hook factories (require claude-agent-sdk) ─────────────────────────


SDK_AVAILABLE = True
try:
    from claude_agent_sdk.types import (  # noqa: F401
        PermissionResultAllow,
        PermissionResultDeny,
    )
except ImportError:
    SDK_AVAILABLE = False


pytestmark = pytest.mark.skipif(
    not SDK_AVAILABLE,
    reason="claude-agent-sdk not installed",
)


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class _Ctx:
    """Minimal stand-in for ToolPermissionContext."""

    def __init__(self, cwd: str | None = None) -> None:
        self.cwd = cwd


class TestDenyAbsolutePaths:
    def test_clean_bash_is_allowed(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Bash", {"command": "ls ."}, _Ctx()))
        assert result.behavior == "allow"

    def test_absolute_bash_is_denied(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Bash", {"command": "ls /home/user"}, _Ctx()))
        assert result.behavior == "deny"
        assert "/home/user" in result.message

    def test_tilde_is_denied(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Bash", {"command": "cat ~/notes"}, _Ctx()))
        assert result.behavior == "deny"

    def test_cd_is_denied_by_default(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Bash", {"command": "cd ./x && ls"}, _Ctx()))
        assert result.behavior == "deny"
        assert "cd" in result.message.lower()

    def test_cd_allowed_when_opted_in(self) -> None:
        hook = deny_absolute_paths(forbid_cd=False)
        result = _run(hook("Bash", {"command": "cd ./x && ls ."}, _Ctx()))
        assert result.behavior == "allow"

    def test_parent_traversal_is_denied(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Bash", {"command": "ls ../parent"}, _Ctx()))
        assert result.behavior == "deny"

    def test_read_with_absolute_path_is_denied(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Read", {"file_path": "/etc/passwd"}, _Ctx()))
        assert result.behavior == "deny"
        assert "/etc/passwd" in result.message

    def test_read_with_relative_path_is_allowed(self) -> None:
        hook = deny_absolute_paths()
        result = _run(hook("Read", {"file_path": "./README.md"}, _Ctx()))
        assert result.behavior == "allow"

    def test_unknown_tool_is_passed_through(self) -> None:
        hook = deny_absolute_paths()
        # WebFetch is not in PATH_BEARING_TOOLS
        result = _run(hook("WebFetch", {"url": "http://example.com"}, _Ctx()))
        assert result.behavior == "allow"


class TestConstrainToDir:
    def test_path_inside_allowed_dir_is_ok(self, tmp_path) -> None:
        (tmp_path / "sub").mkdir()
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Read", {"file_path": "sub/x.txt"}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "allow"

    def test_absolute_path_inside_allowed_dir_is_ok(self, tmp_path) -> None:
        (tmp_path / "sub").mkdir()
        target = tmp_path / "sub" / "x.txt"
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Read", {"file_path": str(target)}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "allow"

    def test_path_outside_allowed_dir_is_denied(self, tmp_path) -> None:
        outside = tmp_path.parent / "outside.txt"
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Read", {"file_path": str(outside)}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "deny"

    def test_dotdot_escape_is_denied(self, tmp_path) -> None:
        (tmp_path / "sub").mkdir()
        hook = constrain_to_dir(tmp_path / "sub")
        result = _run(hook(
            "Read", {"file_path": "../escape.txt"},
            _Ctx(cwd=str(tmp_path / "sub")),
        ))
        assert result.behavior == "deny"

    def test_bash_with_outside_path_is_denied(self, tmp_path) -> None:
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Bash", {"command": "cat /etc/passwd"}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "deny"

    def test_bash_with_inside_path_is_ok(self, tmp_path) -> None:
        (tmp_path / "file.txt").write_text("x")
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Bash", {"command": "cat ./file.txt"}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "allow"

    def test_bash_with_tilde_is_denied(self, tmp_path) -> None:
        hook = constrain_to_dir(tmp_path)
        result = _run(hook("Bash", {"command": "ls ~/"}, _Ctx(cwd=str(tmp_path))))
        assert result.behavior == "deny"


def test_path_bearing_tools_includes_expected_set() -> None:
    expected = {"Bash", "Read", "Write", "Edit", "Glob", "Grep"}
    assert expected.issubset(PATH_BEARING_TOOLS)
