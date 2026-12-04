"""Loader guarantee for the ``slack_public_channel`` user plugin.

Copied into an empty ``HERMES_HOME`` and enabled in ``plugins.enabled``, the plugin must make
``platform_registry.create_adapter("slack", ...)`` build its subclass whatever order platform
names are looked up in. Not enabled, the bundled ``SlackAdapter`` is built. Each case runs in a
fresh interpreter so registry and module state cannot leak between cases.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("slack_bolt")

_REPO = Path(__file__).resolve().parents[2]
_PLUGIN_SRC = _REPO / "contrib" / "plugins" / "slack_public_channel"
_MANIFEST_NAME = "slack-public-channel"

_CHILD = textwrap.dedent("""
    import json, logging, sys
    logging.disable(logging.CRITICAL)
    from hermes_cli.plugins import discover_plugins
    discover_plugins(force=True)
    from gateway.config import PlatformConfig
    from gateway.platform_registry import platform_registry
    out = {}
    for name in sys.argv[1:]:
        if name == "*all*":
            platform_registry.all_entries()  # resolve every deferred bundled loader first
            continue
        adapter = platform_registry.create_adapter(name, PlatformConfig(enabled=True, token="x"))
        out[name] = [c.__name__ for c in type(adapter).__mro__] if adapter is not None else None
    print(json.dumps(out))
""")

# "slack" first, "slack" after another bundled platform, and "slack" after every deferred
# bundled loader (including the bundled slack one) has been resolved.
_LOOKUP_ORDERS = [("slack", "telegram"), ("telegram", "slack"), ("*all*", "slack")]


def _run(tmp_path: Path, *, enable: bool, order: tuple[str, ...]) -> dict:
    home = tmp_path / "home"
    shutil.copytree(_PLUGIN_SRC, home / "plugins" / "slack_public_channel",
                    ignore=shutil.ignore_patterns("__pycache__"))
    if enable:
        (home / "config.yaml").write_text(f"plugins:\n  enabled:\n    - {_MANIFEST_NAME}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SLACK_", "HERMES_"))}
    env["HERMES_HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, *order],
        cwd=_REPO, env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("order", _LOOKUP_ORDERS, ids=lambda o: "-".join(o))
def test_enabled_plugin_wins_slack_in_any_lookup_order(tmp_path, order):
    mro = _run(tmp_path, enable=True, order=order)["slack"]
    assert mro is not None
    assert mro[0] == "PublicChannelSlackAdapter"
    assert "SlackAdapter" in mro


@pytest.mark.parametrize("order", _LOOKUP_ORDERS, ids=lambda o: "-".join(o))
def test_not_enabled_keeps_upstream_adapter(tmp_path, order):
    mro = _run(tmp_path, enable=False, order=order)["slack"]
    assert mro is not None
    assert mro[0] == "SlackAdapter"
