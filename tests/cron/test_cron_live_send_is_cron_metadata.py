"""A live cron text send is marked by its ``job_id``; the legacy ``is_cron`` flag is no longer set.

Adapters that treat operator-less cron output differently (no approval step, no interactive
reply tag) read ``metadata["job_id"]``, which upstream sets on live cron text sends only.
Media metadata carries neither marker.
"""
import pytest

import cron.scheduler_delivery as sd
from gateway.config import GatewayConfig, Platform
from gateway.platforms.base import SendResult


class _Native:
    def fronts_platform(self, _platform):
        return False

    async def send(self, chat_id, content, metadata=None):
        return SendResult(success=True, message_id="m1")


def _target(origin_extra=None):
    t = sd._prepare_target_delivery(
        {"id": "job-1", "origin": {"platform": "telegram", "chat_id": "-1001"}},
        {"platform": "telegram", "chat_id": "-1001", **(origin_extra or {})},
        adapters={Platform.TELEGRAM: _Native()}, loop=None, config=GatewayConfig(),
        notify_delivery=True, mirror_enabled=False, mirror_text="", delivery_errors=[])
    assert t is not None
    return t


@pytest.mark.parametrize("origin_extra", [None, {"thread_id": "17585"}])
def test_live_cron_text_send_carries_job_id_and_not_is_cron(origin_extra):
    _thread, route_metadata, media_metadata = sd._live_route_metadata(_target(origin_extra))

    assert route_metadata["job_id"] == "job-1"
    assert "is_cron" not in route_metadata
    assert "job_id" not in media_metadata
    assert "is_cron" not in media_metadata
