"""BlueBubbles cron deliveries arrive as ONE iMessage bubble.

Interactive replies split on paragraph breaks (one bubble per thought). A cron
digest split the same way lands as a burst of a dozen bubbles, so a live cron
send (``job_id`` in metadata), an explicit ``single_message`` send, or an
``is_cron`` + ``is_final`` send keeps the whole body in one bubble: bare
``---`` separator lines are dropped, runs of blank lines collapse to one, and
only bodies longer than MAX_MESSAGE_LENGTH are split.
"""
from unittest.mock import MagicMock

import pytest

from gateway.config import PlatformConfig

DM_CHAT = "any;-;+15550001111"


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
    adapter._private_api_enabled = adapter._helper_connected = True
    adapter.sent = []

    async def post(url, **kwargs):
        adapter.sent.append(kwargs["json"]["message"])
        resp = MagicMock()
        resp.json = MagicMock(return_value={"data": {"guid": "msg-guid-out"}})
        return resp

    adapter.client = MagicMock()
    adapter.client.post = post
    return adapter


DIGEST = "line one\n\nline two\n\n---\n\n\n\nline three"


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"job_id": "job-0001", "notify": True},
    {"single_message": True},
    {"is_cron": True, "is_final": True},
])
async def test_cron_delivery_is_one_bubble(monkeypatch, metadata):
    adapter = _make_adapter(monkeypatch)

    result = await adapter.send(DM_CHAT, DIGEST, metadata=metadata)

    assert result.success is True
    assert adapter.sent == ["line one\n\nline two\n\nline three"]


@pytest.mark.asyncio
async def test_long_cron_body_still_splits_at_max_length(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    body = "x" * (adapter.MAX_MESSAGE_LENGTH + 50)

    await adapter.send(DM_CHAT, body, metadata={"job_id": "job-0001"})

    assert len(adapter.sent) == 2
    assert "".join(adapter.sent) == body


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [None, {"no_session_id": True}, {"is_cron": True}])
async def test_other_sends_keep_paragraph_bubbles(monkeypatch, metadata):
    adapter = _make_adapter(monkeypatch)

    await adapter.send(DM_CHAT, "first\n\nsecond", metadata=metadata)

    assert adapter.sent[0] == "first"
    assert adapter.sent[1].startswith("second")
    assert len(adapter.sent) == 2


@pytest.mark.asyncio
async def test_bare_separator_paragraph_is_not_its_own_bubble(monkeypatch):
    adapter = _make_adapter(monkeypatch)

    await adapter.send(DM_CHAT, "first\n\n---\n\nsecond", metadata={"no_session_id": True})

    assert adapter.sent == ["first", "second"]
