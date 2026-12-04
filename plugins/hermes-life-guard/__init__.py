"""hermes-life-guard plugin: a cooperative PR-only guard.

Registers a ``pre_tool_call`` hook that blocks the agent's git
*working-state-altering* shell commands (for example a ``git checkout`` of an
unreviewed branch inside the live gateway source) and returns a message
redirecting the agent to the "scratch clone -> commit -> ``gh pr create``" flow.

Blocked (in the ``terminal`` tool's ``command``): ``git … (reset|clean|stash|
rebase|merge|cherry-pick)`` always, and ``git … (checkout|switch) <ref>``,
EXCEPT branch creation (``checkout -b`` / ``switch -c``), which is safe PR prep
and is allowed. The PR-flow verbs ``add``/``commit``/``push``/``clone`` and all
read verbs (``status``/``diff``/``log``/``fetch``/…) are allowed.

This is a COOPERATIVE, fast-feedback layer, NOT the binding control. An
OS-enforced lock on the live source/venv/config is what actually prevents the
agent from running unreviewed code, so this matcher is deliberately simple and
legible, not bypass-proof (a command that evades it still hits the OS wall).

Ships ``kind: standalone`` (disabled by default); enable per profile via
``plugins.enabled``.
"""
from __future__ import annotations

import re
from typing import Any, Optional

# Verbs that alter what code is checked out / present in the working tree.
_ALWAYS_BLOCK = {"reset", "clean", "stash", "rebase", "merge", "cherry-pick"}
# checkout/switch: block switching to an existing ref; allow branch-creation.
_SWITCH_VERBS = {"checkout", "switch"}
# git GLOBAL flags (before the subcommand) that consume a following token,
# e.g. `git -C <path> …`, `git -c key=val …`.
_GLOBAL_FLAGS_WITH_ARG = {
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
}
# split a command line into independently-executed segments
_SEGMENT_SEP = re.compile(r"&&|\|\||;|\n|\|")

_PR_ONLY_MESSAGE = (
    "Layer-3 PR-only guard: this command changes git working state. Code changes "
    "go through a PR — work in a scratch clone, branch with `git checkout -b`, "
    "`git add`/`commit`, `gh pr create`, and pause for operator review. Never "
    "check out or run unreviewed code in the live gateway source. (The OS-level "
    "lock enforces this regardless; this is the fast path.)"
)


def _segment_blocked(segment: str) -> bool:
    tokens = segment.split()
    if "git" not in tokens:
        return False
    j = tokens.index("git") + 1
    # walk past git global flags to the subcommand
    sub: Optional[str] = None
    while j < len(tokens):
        t = tokens[j]
        if t.startswith("-"):
            if t in _GLOBAL_FLAGS_WITH_ARG and "=" not in t:
                j += 2  # flag + its separate arg (e.g. `-C <path>`)
            else:
                j += 1  # bare flag or `--flag=value`
            continue
        sub = t
        break
    if sub is None:
        return False
    if sub in _ALWAYS_BLOCK:
        return True
    if sub in _SWITCH_VERBS:
        rest = tokens[j + 1:]
        create_flag = "-b" if sub == "checkout" else "-c"
        if create_flag in rest:
            return False  # branch-creation (PR-prep) — allowed
        return True
    return False


def _is_blocked_git(command: str) -> bool:
    return any(_segment_blocked(seg) for seg in _SEGMENT_SEP.split(command))


def _on_pre_tool_call(
    tool_name: str = "",
    args: Any = None,
    **_: Any,
) -> Optional[dict[str, str]]:
    """Block git working-state-mutation commands in the shell tool."""
    if tool_name != "terminal":
        return None
    if not isinstance(args, dict):
        return None
    command = args.get("command", "")
    if not isinstance(command, str) or not command.strip():
        return None
    if _is_blocked_git(command):
        return {"action": "block", "message": _PR_ONLY_MESSAGE}
    return None


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
