"""A live cron text send carries ``is_cron: True`` next to its ``job_id``.

Adapters that treat operator-less cron output differently (no approval step,
no interactive reply tag) can key on an explicit flag instead of inferring it
from ``job_id``. Media metadata is unchanged.
"""
import cron.scheduler_delivery as sd
from gateway.config import GatewayConfig, Platform
from gateway.platforms.base import SendResult


class _Native:
    def fronts_platform(self, _platform):
        return False

    async def send(self, chat_id, content, metadata=None):
        return SendResult(success=True, message_id="m1")


def test_live_cron_text_send_is_marked_cron():
    t = sd._prepare_target_delivery(
        {"id": "job-1", "origin": {"platform": "telegram", "chat_id": "-1001"}},
        {"platform": "telegram", "chat_id": "-1001"},
        adapters={Platform.TELEGRAM: _Native()}, loop=None, config=GatewayConfig(),
        notify_delivery=True, mirror_enabled=False, mirror_text="", delivery_errors=[])
    assert t is not None

    _thread, route_metadata, media_metadata = sd._live_route_metadata(t)

    assert route_metadata["job_id"] == "job-1"
    assert route_metadata["is_cron"] is True
    assert "is_cron" not in media_metadata
