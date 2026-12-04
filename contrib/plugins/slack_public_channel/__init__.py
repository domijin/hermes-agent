"""Slack public-channel UX as a user platform plugin.

Registers the platform name ``slack`` with ``PublicChannelSlackAdapter`` (a subclass of the
bundled ``SlackAdapter``) and the two approval-button handlers. Everything else in the
registration (send-target syntax, YAML bridge, standalone sender, dashboard card, ...) comes
from the bundled plugin's own ``register``, so it stays identical to upstream.

Install as a user plugin (``$HERMES_HOME/plugins/slack_public_channel/``) and list
``slack-public-channel`` in ``plugins.enabled``. Do not ship it under ``plugins/platforms/``:
two bundled plugins registering ``slack`` would be resolved by lookup order.
"""

from __future__ import annotations

from typing import Any

from .adapter import (
    APPROVE_ACTION_ID,
    DENY_ACTION_ID,
    PublicChannelSlackAdapter,
    handle_send_approval_action,
)


class _SubclassFactoryContext:
    """Forwards to the real plugin context, swapping the ``slack`` adapter factory."""

    def __init__(self, ctx: Any):
        self._ctx = ctx

    def register_platform(self, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("name") == "slack":
            kwargs["adapter_factory"] = PublicChannelSlackAdapter
        return self._ctx.register_platform(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)


def register(ctx: Any) -> None:
    from plugins.platforms.slack.adapter import register as upstream_register

    upstream_register(_SubclassFactoryContext(ctx))
    ctx.register_slack_action_handler(APPROVE_ACTION_ID, handle_send_approval_action)
    ctx.register_slack_action_handler(DENY_ACTION_ID, handle_send_approval_action)
