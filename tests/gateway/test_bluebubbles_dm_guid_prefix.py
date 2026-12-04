"""BlueBubbles outbound: raw DM chat GUIDs are sent with the ``any;-;`` service prefix.

BlueBubbles Server 1.9.x stores 1:1 chats as ``any;-;<address>``; a raw
``iMessage;-;`` / ``SMS;-;`` GUID 404s on chat reads and stalls on send.
Group GUIDs (``;+;``) are left untouched.
"""
from unittest.mock import MagicMock

import pytest

from gateway.config import PlatformConfig


def _make_adapter(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True, extra={"server_url": "http://localhost:1234", "password": "secret"}))
    adapter.set_authorization_check(lambda *args, **kwargs: True)
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize("raw, expected", [
    ("iMessage;-;+15550001111", "any;-;+15550001111"),
    ("SMS;-;+15550001111", "any;-;+15550001111"),
    ("iMessage;-;user@example.com", "any;-;user@example.com"),
    ("  SMS;-;+15550002222  ", "any;-;+15550002222"),
    ("any;-;+15550001111", "any;-;+15550001111"),
    ("iMessage;+;chat000000000000000001", "iMessage;+;chat000000000000000001"),
    ("any;+;chat000000000000000002", "any;+;chat000000000000000002"),
])
async def test_raw_guid_dm_prefix_normalised_groups_untouched(monkeypatch, raw, expected):
    adapter = _make_adapter(monkeypatch)
    assert await adapter._resolve_chat_guid(raw) == expected


@pytest.mark.asyncio
async def test_send_posts_any_prefixed_dm_guid(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    adapter._private_api_enabled = adapter._helper_connected = True
    posted = []

    async def post(url, **kwargs):
        posted.append(kwargs["json"])
        resp = MagicMock()
        resp.json = MagicMock(return_value={"data": {"guid": "msg-guid-0001"}})
        return resp

    adapter.client = MagicMock()
    adapter.client.post = post

    result = await adapter.send("iMessage;-;+15550001111", "hi")

    assert result.success
    assert [p["chatGuid"] for p in posted] == ["any;-;+15550001111"]
