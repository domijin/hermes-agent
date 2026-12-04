"""BlueBubbles receipt ack: the first reply to an inbound message starts with 👌.

The ack is a prefix on the first chunk of the first reply to that chat, never a
separate bubble. One ack per inbound message; ``updated-message`` events never
ack; ``BLUEBUBBLES_RECEIPT_ACK`` sets the marker and ``""`` disables it.
"""
import asyncio
import json
import re
from unittest.mock import MagicMock

import pytest

from gateway.config import PlatformConfig

DM_CHAT = "any;-;+15550001111"
OTHER_CHAT = "any;-;+15550002222"
SENDER = "+15550001111"


def _make_adapter(monkeypatch, ack=None):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    if ack is None:
        monkeypatch.delenv("BLUEBUBBLES_RECEIPT_ACK", raising=False)
    else:
        monkeypatch.setenv("BLUEBUBBLES_RECEIPT_ACK", ack)
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True,
        extra={"server_url": "http://localhost:1234", "password": "secret", "send_read_receipts": False},
    ))
    adapter.set_authorization_check(lambda *args, **kwargs: True)

    async def fake_handle_message(event):
        return None

    monkeypatch.setattr(adapter, "handle_message", fake_handle_message)
    adapter._private_api_enabled = adapter._helper_connected = True
    adapter.sent = []

    async def post(url, **kwargs):
        # The [r:NNN] round tag is covered by test_bluebubbles_round_ref; compare the text without it.
        message = re.sub(r"\n\[r:\d{3}\]$", "", kwargs["json"]["message"])
        adapter.sent.append((kwargs["json"]["chatGuid"], message))
        resp = MagicMock()
        resp.json = MagicMock(return_value={"data": {"guid": "msg-guid-out"}})
        return resp

    adapter.client = MagicMock()
    adapter.client.post = post
    return adapter


class _Req:
    def __init__(self, payload):
        self.query = {"password": "secret"}
        self.headers = {}
        self._body = json.dumps(payload).encode("utf-8")

    async def read(self):
        return self._body


async def _inbound(adapter, event_type="new-message", guid="msg-guid-0001", **record):
    data = {"guid": guid, "text": "hello", "handle": {"address": SENDER}, "isFromMe": False,
            "chats": [{"guid": DM_CHAT}], **record}
    response = await adapter._handle_webhook(_Req({"type": event_type, "data": data}))
    await asyncio.sleep(0)
    assert response.status == 200


def _messages(adapter):
    return [message for _, message in adapter.sent]


@pytest.mark.asyncio
async def test_first_reply_after_inbound_is_prefixed_once(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    await _inbound(adapter)

    await adapter.send(DM_CHAT, "on it")
    await adapter.send(DM_CHAT, "done")

    assert _messages(adapter) == ["👌 on it", "done"]


@pytest.mark.asyncio
async def test_only_first_chunk_of_a_multi_bubble_reply_is_prefixed(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    await _inbound(adapter)

    await adapter.send(DM_CHAT, "first\n\nsecond")

    assert _messages(adapter) == ["👌 first", "second"]


@pytest.mark.asyncio
async def test_each_inbound_message_earns_its_own_ack(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    await _inbound(adapter, guid="msg-guid-0001")
    await adapter.send(DM_CHAT, "one")
    await _inbound(adapter, guid="msg-guid-0002")
    await adapter.send(DM_CHAT, "two")

    assert _messages(adapter) == ["👌 one", "👌 two"]


@pytest.mark.asyncio
async def test_reply_to_another_chat_is_not_prefixed(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    await _inbound(adapter)

    await adapter.send(OTHER_CHAT, "unrelated")
    await adapter.send(DM_CHAT, "reply")

    assert adapter.sent == [(OTHER_CHAT, "unrelated"), (DM_CHAT, "👌 reply")]


@pytest.mark.asyncio
async def test_updated_message_event_never_acks(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    await _inbound(adapter, event_type="updated-message", guid="msg-guid-0009")

    await adapter.send(DM_CHAT, "reply")

    assert _messages(adapter) == ["reply"]


@pytest.mark.asyncio
async def test_send_without_inbound_is_not_prefixed(monkeypatch):
    adapter = _make_adapter(monkeypatch)

    await adapter.send(DM_CHAT, "scheduled note")

    assert _messages(adapter) == ["scheduled note"]


@pytest.mark.asyncio
async def test_empty_env_disables_the_ack(monkeypatch):
    adapter = _make_adapter(monkeypatch, ack="")
    await _inbound(adapter)

    await adapter.send(DM_CHAT, "reply")

    assert _messages(adapter) == ["reply"]


@pytest.mark.asyncio
async def test_env_sets_a_custom_ack(monkeypatch):
    adapter = _make_adapter(monkeypatch, ack="✅")
    await _inbound(adapter)

    await adapter.send(DM_CHAT, "reply")

    assert _messages(adapter) == ["✅ reply"]
