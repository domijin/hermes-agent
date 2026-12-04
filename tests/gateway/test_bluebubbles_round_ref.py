"""BlueBubbles round reference: interactive replies end with ``[r:NNN]``.

Each send() of an interactive reply tags its last chunk with a 3-digit id that
counts from r:001 after each restart and wraps 999 → 001, so a message can be
referred back to later. Cron deliveries (live ``job_id`` metadata, the
out-of-process standalone sender) and callers passing ``no_session_id`` /
``single_message`` / ``is_cron`` stay untagged.
"""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig

DM_CHAT = "any;-;+15550001111"
SENDER = "+15550001111"


@pytest.fixture(autouse=True)
def _reset_counter(monkeypatch):
    import plugins.platforms.bluebubbles.adapter as mod
    monkeypatch.setattr(mod, "_ROUND_COUNTER", 0, raising=False)
    return mod


def _wire_client(adapter):
    adapter._private_api_enabled = adapter._helper_connected = True
    adapter.sent = []

    async def post(url, **kwargs):
        adapter.sent.append(kwargs["json"]["message"])
        resp = MagicMock()
        resp.json = MagicMock(return_value={"data": {"guid": "msg-guid-out"}})
        return resp

    adapter.client = MagicMock()
    adapter.client.post = post


def _make_adapter(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    monkeypatch.delenv("BLUEBUBBLES_RECEIPT_ACK", raising=False)
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True,
        extra={"server_url": "http://localhost:1234", "password": "secret", "send_read_receipts": False},
    ))
    adapter.set_authorization_check(lambda *args, **kwargs: True)
    _wire_client(adapter)
    return adapter


@pytest.mark.asyncio
async def test_interactive_reply_tags_last_chunk_only(monkeypatch):
    adapter = _make_adapter(monkeypatch)

    await adapter.send(DM_CHAT, "first\n\nsecond")
    await adapter.send(DM_CHAT, "third")

    assert adapter.sent == ["first", "second\n[r:001]", "third\n[r:002]"]


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"job_id": "job-0001", "notify": True},
    {"no_session_id": True},
    {"single_message": True},
    {"is_cron": True},
])
async def test_cron_and_opt_out_metadata_stay_untagged(monkeypatch, metadata):
    adapter = _make_adapter(monkeypatch)

    await adapter.send(DM_CHAT, "daily report", metadata=metadata)
    await adapter.send(DM_CHAT, "reply")

    assert adapter.sent == ["daily report", "reply\n[r:001]"]


@pytest.mark.asyncio
async def test_standalone_send_stays_untagged(monkeypatch):
    import plugins.platforms.bluebubbles.adapter as mod

    async def fake_connect_send_only(self):
        _wire_client(self)
        captured.append(self)
        return True

    captured = []
    monkeypatch.setattr(mod.BlueBubblesAdapter, "connect_send_only", fake_connect_send_only)
    monkeypatch.setattr(mod.BlueBubblesAdapter, "disconnect", AsyncMock())
    pconfig = PlatformConfig(enabled=True, extra={"server_url": "http://localhost:1234", "password": "secret"})

    result = await mod._standalone_send(pconfig, DM_CHAT, "daily report")

    assert result["success"] is True
    assert captured[0].sent == ["daily report"]


@pytest.mark.asyncio
async def test_counter_wraps_999_to_001(monkeypatch, _reset_counter):
    adapter = _make_adapter(monkeypatch)
    monkeypatch.setattr(_reset_counter, "_ROUND_COUNTER", 998, raising=False)

    for text in ("a", "b", "c"):
        await adapter.send(DM_CHAT, text)

    assert adapter.sent == ["a\n[r:999]", "b\n[r:001]", "c\n[r:002]"]


class _Req:
    def __init__(self, payload):
        self.query = {"password": "secret"}
        self.headers = {}
        self._body = json.dumps(payload).encode("utf-8")

    async def read(self):
        return self._body


@pytest.mark.asyncio
async def test_ack_prefix_and_round_tag_on_one_chunk_reply(monkeypatch):
    adapter = _make_adapter(monkeypatch)

    async def fake_handle_message(event):
        return None

    monkeypatch.setattr(adapter, "handle_message", fake_handle_message)
    await adapter._handle_webhook(_Req({"type": "new-message", "data": {
        "guid": "msg-guid-0001", "text": "hello", "handle": {"address": SENDER},
        "isFromMe": False, "chats": [{"guid": DM_CHAT}]}}))
    await asyncio.sleep(0)

    await adapter.send(DM_CHAT, "on it")

    assert adapter.sent == ["👌 on it\n[r:001]"]
