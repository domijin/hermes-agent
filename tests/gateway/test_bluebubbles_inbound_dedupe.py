"""BlueBubbles inbound dedupe: one message GUID is dispatched to the agent once.

BlueBubbles Server delivers ``new-message`` and then ``updated-message`` for the
same message GUID (and retries webhook posts), so without a GUID guard the
gateway answers the same iMessage twice.
"""
import asyncio
import json

import pytest

from gateway.config import PlatformConfig

DM_CHAT = "any;-;+15550001111"
SENDER = "+15550001111"


def _make_adapter(monkeypatch, **extra):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True,
        extra={"server_url": "http://localhost:1234", "password": "secret",
               "send_read_receipts": False, **extra},
    ))
    adapter.set_authorization_check(lambda *args, **kwargs: True)
    return adapter


class _Req:
    def __init__(self, payload, password="secret"):
        self.query = {"password": password}
        self.headers = {}
        self._body = json.dumps(payload).encode("utf-8")

    async def read(self):
        return self._body


def _event(event_type="new-message", guid="msg-guid-0001", text="hello", **record):
    data = {"text": text, "handle": {"address": SENDER}, "isFromMe": False,
            "chats": [{"guid": DM_CHAT}], **record}
    if guid is not None:
        data["guid"] = guid
    return {"type": event_type, "data": data}


def _capture(monkeypatch, adapter):
    handled = []

    async def fake_handle_message(event):
        handled.append(event)

    monkeypatch.setattr(adapter, "handle_message", fake_handle_message)
    return handled


async def _post(adapter, payload):
    response = await adapter._handle_webhook(_Req(payload))
    await asyncio.sleep(0)
    return response


@pytest.mark.asyncio
async def test_new_then_updated_message_same_guid_dispatches_once(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    first = await _post(adapter, _event("new-message"))
    second = await _post(adapter, _event("updated-message"))

    assert first.status == 200 and second.status == 200
    assert [e.message_id for e in handled] == ["msg-guid-0001"]


@pytest.mark.asyncio
async def test_retried_webhook_same_guid_dispatches_once(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event())
    await _post(adapter, _event())

    assert len(handled) == 1


@pytest.mark.asyncio
async def test_distinct_guids_both_dispatch(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event(guid="msg-guid-0001", text="one"))
    await _post(adapter, _event(guid="msg-guid-0002", text="two"))

    assert [e.text for e in handled] == ["one", "two"]


@pytest.mark.asyncio
async def test_missing_guid_is_never_treated_as_duplicate(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event(guid=None, text="one"))
    await _post(adapter, _event(guid=None, text="one"))

    assert len(handled) == 2


@pytest.mark.asyncio
async def test_filtered_event_does_not_claim_the_guid(monkeypatch):
    """Only events that pass the from-me / tapback filters are recorded."""
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event(isFromMe=True))
    await _post(adapter, _event(associatedMessageType=2001))
    await _post(adapter, _event())

    assert len(handled) == 1


@pytest.mark.asyncio
async def test_dedupe_survives_adapter_rebuild_on_reconnect(monkeypatch):
    from gateway.platforms.helpers import carry_inbound_dedup

    old = _make_adapter(monkeypatch)
    _capture(monkeypatch, old)
    await _post(old, _event())

    new = _make_adapter(monkeypatch)
    carry_inbound_dedup(old, new)
    handled = _capture(monkeypatch, new)
    await _post(new, _event("updated-message"))

    assert handled == []
