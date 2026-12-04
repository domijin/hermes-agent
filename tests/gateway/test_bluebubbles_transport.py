"""BlueBubbles transport: IPv4 webhook URL, plain-text Private API sends, long send timeout."""
from unittest.mock import MagicMock

import pytest

from gateway.config import PlatformConfig

CHAT_GUID = "any;-;+15550001111"


def _make_adapter(monkeypatch, **extra):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True,
        extra={"server_url": "http://localhost:1234", "password": "secret", **extra},
    ))
    adapter.set_authorization_check(lambda *args, **kwargs: True)
    return adapter


def _capture_posts(adapter, *, private_api=True, helper=True):
    """Replace the HTTP client's post with a recorder that returns a successful send."""
    adapter._private_api_enabled = private_api
    adapter._helper_connected = helper
    calls = []

    async def post(url, **kwargs):
        calls.append(kwargs)
        resp = MagicMock()
        resp.json = MagicMock(return_value={"data": {"guid": "msg-0001"}})
        return resp

    adapter.client = MagicMock()
    adapter.client.post = post
    return calls


# --- Webhook URL ---------------------------------------------------------------

@pytest.mark.parametrize("host", ["0.0.0.0", "127.0.0.1", "localhost", "::"])
def test_local_bind_registers_ipv4_loopback(monkeypatch, host):
    # BlueBubbles Server (Node) resolves "localhost" to ::1, but the listener binds IPv4.
    adapter = _make_adapter(monkeypatch, webhook_host=host)
    assert adapter._webhook_url.startswith("http://127.0.0.1:")


def test_custom_host_is_kept(monkeypatch):
    adapter = _make_adapter(monkeypatch, webhook_host="bb-host.example")
    assert adapter._webhook_url.startswith("http://bb-host.example:")


def test_shared_ingress_url_is_kept(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    adapter._shared_ingress_url = "http://127.0.0.1:8642/p/coder/bluebubbles/webhook"
    assert adapter._webhook_url == "http://127.0.0.1:8642/p/coder/bluebubbles/webhook"


class _WebhookServer:
    """Tiny fake of the BlueBubbles webhook REST endpoints."""

    def __init__(self, hooks):
        self.hooks = list(hooks)
        self.deleted = []
        self.created = []

    def client(self):
        server = self

        async def get(url, **kwargs):
            resp = MagicMock()
            resp.json = MagicMock(return_value={"status": 200, "data": list(server.hooks)})
            return resp

        async def post(url, **kwargs):
            server.created.append(kwargs["json"]["url"])
            resp = MagicMock()
            resp.json = MagicMock(return_value={"status": 200, "data": {"id": 99}})
            return resp

        async def delete(url, **kwargs):
            hook_id = int(url.split("/api/v1/webhook/")[1].split("?")[0])
            server.deleted.append(hook_id)
            server.hooks = [h for h in server.hooks if h["id"] != hook_id]
            return MagicMock()

        client = MagicMock()
        client.get, client.post, client.delete = get, post, delete
        return client


def _legacy_url(adapter):
    return f"http://localhost:{adapter.webhook_port}{adapter.webhook_path}?password=secret"


@pytest.mark.asyncio
async def test_unregister_also_removes_legacy_localhost_registration(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    server = _WebhookServer([
        {"id": 1, "url": adapter._webhook_register_url},
        {"id": 2, "url": _legacy_url(adapter)},
        {"id": 3, "url": "http://other-host:9999/hook"},
    ])
    adapter.client = server.client()
    assert await adapter._unregister_webhook() is True
    assert sorted(server.deleted) == [1, 2]


@pytest.mark.asyncio
async def test_register_replaces_legacy_localhost_registration(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    server = _WebhookServer([{"id": 2, "url": _legacy_url(adapter)}])
    adapter.client = server.client()
    assert await adapter._register_webhook() is True
    assert server.deleted == [2]
    assert server.created == [adapter._webhook_register_url]


@pytest.mark.asyncio
async def test_register_reuses_current_registration_and_drops_legacy(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    server = _WebhookServer([
        {"id": 1, "url": adapter._webhook_register_url},
        {"id": 2, "url": _legacy_url(adapter)},
    ])
    adapter.client = server.client()
    assert await adapter._register_webhook() is True
    assert server.deleted == [2]
    assert server.created == []


# --- Text sends ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_plain_text_prefers_private_api(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    calls = _capture_posts(adapter)
    result = await adapter.send(CHAT_GUID, "hello")
    assert result.success
    payload = calls[0]["json"]
    assert payload["method"] == "private-api"
    assert "selectedMessageGuid" not in payload and "partIndex" not in payload


@pytest.mark.asyncio
async def test_reply_keeps_selected_message_guid(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    calls = _capture_posts(adapter)
    await adapter.send(CHAT_GUID, "hello", reply_to="p:0/MSG-GUID-0001")
    payload = calls[0]["json"]
    assert payload["method"] == "private-api"
    assert payload["selectedMessageGuid"] == "p:0/MSG-GUID-0001"
    assert payload["partIndex"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("private_api,helper", [(False, True), (True, False)])
async def test_plain_text_without_healthy_helper_uses_default_method(monkeypatch, private_api, helper):
    adapter = _make_adapter(monkeypatch)
    calls = _capture_posts(adapter, private_api=private_api, helper=helper)
    await adapter.send(CHAT_GUID, "hello", reply_to="p:0/MSG-GUID-0001")
    assert "method" not in calls[0]["json"]


@pytest.mark.asyncio
async def test_text_send_timeout_at_least_180s(monkeypatch):
    # Private API / AppleScript sends can take 60-124 s.
    adapter = _make_adapter(monkeypatch)
    calls = _capture_posts(adapter)
    await adapter.send(CHAT_GUID, "hello")
    assert calls[0].get("timeout", 30.0) >= 180


@pytest.mark.asyncio
async def test_other_posts_keep_client_default_timeout(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    calls = _capture_posts(adapter)
    await adapter._api_post("/api/v1/chat/query", {"limit": 1})
    assert "timeout" not in calls[0]
