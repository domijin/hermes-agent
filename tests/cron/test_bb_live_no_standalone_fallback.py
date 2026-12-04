"""BlueBubbles: a failed live-adapter send must NOT fall back to the standalone sender.

BlueBubbles can answer with an error (e.g. HTTP 500) after the message was already delivered, so a
standalone retry double-sends. The failure is recorded as a delivery error instead. Other
platforms keep the upstream live -> standalone fallback.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from unittest.mock import MagicMock, patch

from cron.scheduler import _deliver_result
from gateway.config import Platform, PlatformConfig

GUID = "any;-;+15550001111"


class _SendResult:
    def __init__(self, success=True, message_id=None, error=None):
        self.success = success
        self.message_id = message_id
        self.error = error
        self.raw_response = None


def _job(platform="bluebubbles", chat_id=GUID):
    return {"id": "job0example", "name": "digest", "deliver": f"{platform}:{chat_id}"}


def _run(job, platform, send_result=None, send_exc=None):
    loop = MagicMock()
    loop.is_running.return_value = True

    def fake_run_coro(coro, _loop):
        future = Future()
        try:
            future.set_result(asyncio.run(coro))
        except BaseException as e:
            future.set_exception(e)
        return future

    router_calls, standalone_calls = [], []
    router = MagicMock()

    async def _deliver_to_platform(target, text, metadata, transport=None):
        router_calls.append(text)
        if send_exc is not None:
            raise send_exc
        return send_result

    router._deliver_to_platform = _deliver_to_platform

    async def _fake_send_to_platform(platform_, pconfig, chat_id, text, **kwargs):
        standalone_calls.append(chat_id)
        return {"success": True, "message_id": "standalone-1"}

    config = MagicMock()
    config.platforms = {platform: PlatformConfig(enabled=True)}
    config.get_home_channel = lambda p: None
    with patch("gateway.config.load_gateway_config", return_value=config), \
         patch("cron.scheduler.load_config", return_value={"cron": {"wrap_response": False}}), \
         patch("cron.scheduler_delivery._record_delivery_verification"), \
         patch("gateway.delivery.DeliveryRouter", return_value=router), \
         patch("gateway.outbound.send._send_to_platform", _fake_send_to_platform), \
         patch("asyncio.run_coroutine_threadsafe", side_effect=fake_run_coro):
        error = _deliver_result(job, "Nightly digest.", adapters={platform: MagicMock()}, loop=loop)
    return error, router_calls, standalone_calls


def test_bb_live_failed_result_does_not_fall_back_to_standalone():
    error, router_calls, standalone_calls = _run(
        _job(), Platform.BLUEBUBBLES, send_result=_SendResult(success=False, error="HTTP 500"))
    assert len(router_calls) == 1
    assert standalone_calls == []
    assert error is not None and "HTTP 500" in error


def test_bb_live_send_raising_does_not_fall_back_to_standalone():
    error, router_calls, standalone_calls = _run(
        _job(), Platform.BLUEBUBBLES, send_exc=RuntimeError("HTTP 500"))
    assert len(router_calls) == 1
    assert standalone_calls == []
    assert error is not None and "HTTP 500" in error


def test_bb_live_success_still_delivers():
    error, router_calls, standalone_calls = _run(
        _job(), Platform.BLUEBUBBLES, send_result=_SendResult(message_id="m-1"))
    assert error is None
    assert len(router_calls) == 1
    assert standalone_calls == []


def test_other_platforms_keep_standalone_fallback():
    error, router_calls, standalone_calls = _run(
        _job("telegram", "-1001234567890"), Platform.TELEGRAM,
        send_result=_SendResult(success=False, error="HTTP 500"))
    assert len(router_calls) == 1
    assert standalone_calls == ["-1001234567890"]
    assert error is None
