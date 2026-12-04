"""Out-of-process BlueBubbles sends must not bind or tear down the gateway's webhook.

The standalone sender (cron without a co-resident gateway, send_message) used to call the full
``connect()``: it bound the webhook port a second time (EADDRINUSE while the gateway owns it) and
its ``disconnect()`` unregistered the webhook URL the running gateway still depends on.
"""
from __future__ import annotations

import pytest

from gateway.config import PlatformConfig


def _make_adapter(monkeypatch, **extra):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    return BlueBubblesAdapter(PlatformConfig(enabled=True, extra={
        "server_url": "http://localhost:1234", "password": "secret", **extra}))


class _FakeResp:
    def raise_for_status(self):
        return None

    def json(self):
        return {"status": 200, "data": {"private_api": False, "helper_connected": True}}


class _FakeClient:
    def __init__(self, *a, **k):
        pass

    async def get(self, url, **kw):
        return _FakeResp()

    async def request(self, method, url, **kw):
        return _FakeResp()

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_standalone_send_uses_send_only_connect(monkeypatch):
    import plugins.platforms.bluebubbles.adapter as bb

    calls = {"connect": 0, "connect_send_only": 0, "send": 0, "disconnect": 0}

    class _Result:
        success = True
        error = None
        message_id = "mid-1"

    class _FakeAdapter:
        def __init__(self, pconfig):
            self.pconfig = pconfig

        async def connect(self, **kw):
            calls["connect"] += 1
            return True

        async def connect_send_only(self):
            calls["connect_send_only"] += 1
            return True

        async def send(self, chat_id, content, reply_to=None, metadata=None):
            calls["send"] += 1
            return _Result()

        async def disconnect(self):
            calls["disconnect"] += 1

    monkeypatch.setattr(bb, "BlueBubblesAdapter", _FakeAdapter)
    monkeypatch.setattr(bb, "check_bluebubbles_requirements", lambda: True)

    pconfig = PlatformConfig(extra={"server_url": "http://localhost:1234", "password": "secret",
                                    "webhook_port": 8765})
    result = await bb._standalone_send(pconfig, "any;-;+15550001111", "hello digest")
    assert result.get("success") is True, result
    assert calls == {"connect": 0, "connect_send_only": 1, "send": 1, "disconnect": 1}


@pytest.mark.asyncio
async def test_connect_send_only_does_not_bind_or_register(monkeypatch):
    import httpx

    adapter = _make_adapter(monkeypatch, webhook_port=8765)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    async def _boom_bind(*a, **k):
        raise AssertionError("send-only connect must not bind the webhook listener")

    async def _boom_register():
        raise AssertionError("send-only connect must not register the webhook")

    monkeypatch.setattr("gateway.platforms.shared_ingress.bind_listener", _boom_bind)
    monkeypatch.setattr(adapter, "_register_webhook", _boom_register)

    assert hasattr(adapter, "connect_send_only"), "BlueBubblesAdapter.connect_send_only missing"
    assert await adapter.connect_send_only() is True
    assert adapter._runner is None
    assert adapter.client is not None


@pytest.mark.asyncio
async def test_send_only_disconnect_does_not_unregister_webhook(monkeypatch):
    import httpx

    adapter = _make_adapter(monkeypatch, webhook_port=8765)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    unregisters = []

    async def _record_unregister():
        unregisters.append(True)

    monkeypatch.setattr(adapter, "_unregister_webhook", _record_unregister)

    assert await adapter.connect_send_only() is True
    await adapter.disconnect()
    assert unregisters == []
    assert adapter.client is None


@pytest.mark.asyncio
async def test_send_rejects_redacted_target_without_create(monkeypatch):
    from gateway.platforms.base import SendResult

    adapter = _make_adapter(monkeypatch)
    adapter._private_api_enabled = True
    adapter.client = object()
    created = []

    async def _no_guid(_):
        return None

    async def _create(address, message):
        created.append(address)
        return SendResult(success=False, error="should not create")

    monkeypatch.setattr(adapter, "_resolve_chat_guid", _no_guid)
    monkeypatch.setattr(adapter, "_create_chat_for_handle", _create)

    result = await adapter.send("+155****1111", "hello")
    assert result.success is False
    assert created == []
    assert "redacted" in (result.error or "").lower()
