"""Tests for the hermes-life-guard plugin (cooperative PR-only guard).

Covers ``plugins/hermes-life-guard/``: the ``pre_tool_call`` hook blocks git
working-state-mutation commands while allowing the scratch-clone -> commit ->
``gh pr create`` flow (including ``checkout -b`` / ``switch -c`` branch
creation), and the bundled manifest passes ``hermes plugins validate``.

The plugin callback RETURNS ``{"action":"block","message":...}`` (the executor
wraps that into the tool result), so we assert at the plugin layer.
"""

import importlib.util
from pathlib import Path

import pytest


PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "hermes-life-guard"


def _load_plugin():
    plugin_dir = PLUGIN_DIR
    spec = importlib.util.spec_from_file_location(
        "hermes_plugins_hermes_life_guard_under_test", plugin_dir / "__init__.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PLUGIN = _load_plugin()


# git working-state-altering verbs (the incident class) — must be BLOCKED.
BLOCKED = [
    "git checkout some-branch",
    "git checkout main",
    "git switch other-branch",
    "git reset --hard HEAD~1",
    "git clean -fd",
    "git stash",
    "git rebase main",
    "git merge feature",
    "git cherry-pick abc123",
    # path-independent: blocked regardless of where it targets
    "cd /srv/app/source && git checkout evil",
    "git -C /srv/app checkout evil",
]

# the sanctioned PR flow + reads + non-git — must be ALLOWED (None).
ALLOWED = [
    "git checkout -b feature/new",   # branch-create (PR-prep) — carve-out
    "git switch -c feature/new",     # branch-create — carve-out
    "git add -A",
    "git commit -m 'msg'",
    "git push origin feature/new",
    "git clone https://github.com/x/y /tmp/scratch",
    "git status",
    "git diff",
    "git log --oneline",
    "git fetch origin",
    "git -c user.name=x commit -m y",  # global -c config flag, not switch -c
    "gh pr create --fill",
    "ls -la && cat README.md",       # non-git
]


@pytest.mark.parametrize("cmd", BLOCKED)
def test_blocks_working_state_git(cmd):
    res = PLUGIN._on_pre_tool_call("terminal", {"command": cmd})
    assert isinstance(res, dict), f"expected block for {cmd!r}, got {res!r}"
    assert res.get("action") == "block"
    assert isinstance(res.get("message"), str) and res["message"]


@pytest.mark.parametrize("cmd", ALLOWED)
def test_allows_pr_flow_and_reads(cmd):
    res = PLUGIN._on_pre_tool_call("terminal", {"command": cmd})
    assert res is None, f"expected allow for {cmd!r}, got {res!r}"


def test_non_terminal_tool_passes_through():
    assert PLUGIN._on_pre_tool_call("read_file", {"path": "/x"}) is None
    # even if a write's content mentions a blocked verb, non-terminal passes
    assert (
        PLUGIN._on_pre_tool_call("write_file", {"path": "/x", "content": "git checkout y"})
        is None
    )


def test_empty_or_missing_command():
    assert PLUGIN._on_pre_tool_call("terminal", {}) is None
    assert PLUGIN._on_pre_tool_call("terminal", None) is None
    assert PLUGIN._on_pre_tool_call("terminal", {"command": ""}) is None


def test_register_wires_pre_tool_call():
    wired = []

    class Ctx:
        def register_hook(self, name, fn):
            wired.append(name)

    PLUGIN.register(Ctx())
    assert "pre_tool_call" in wired


def test_manifest_passes_plugin_validate():
    from hermes_cli.plugin_validate import validate_plugin_dir

    report = validate_plugin_dir(PLUGIN_DIR)
    assert report.ok, report.failures


def test_bundled_manifest_is_opt_in_and_declares_pre_tool_call():
    from hermes_cli.plugins_manifest import parse_manifest_file

    manifest = parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "bundled", "")
    assert manifest is not None
    assert (manifest.name, manifest.kind) == ("hermes-life-guard", "standalone")
    assert list(manifest.provides_hooks) == ["pre_tool_call"]
