"""Reproduce the cron deliver redaction-confusion loop for BlueBubbles.

Root cause chain
----------------
1. A job stores a real E.164 number (or a chat GUID that embeds one) in ``deliver``.
2. ``cronjob(list/get)`` returned that value verbatim via ``_format_job``.
3. Tool-output redaction masks phones as ``+155****1111`` before the model sees the result.
4. The model copies the masked ``deliver`` back into ``cronjob(update)``.
5. The scheduler resolves the starred id as a BlueBubbles chat; a loose ``^\\+\\d+`` address
   match on ``+155****1111`` calls ``chat/new`` and fails (or misroutes).

This file locks the loop: the redaction seed exists, the projection never echoes a phone, an
echoed mask is refused on write, and delivery never aims at stars.
"""
from __future__ import annotations

import base64
import json

import pytest

from agent.redact import redact_sensitive_text
from cron.job_args import _format_job
from cron.scheduler_delivery import _resolve_single_delivery_target
from tools.cronjob_tools import cronjob

PHONE_DELIVER = "bluebubbles:+15550002222"
GUID_DELIVER = "bluebubbles:any;-;+15550002222"
HOME_GUID = "any;-;+15550001111"


def test_redaction_masks_e164_inside_cron_deliver_json():
    """The seed of confusion: tool JSON with a phone becomes starred."""
    redacted = redact_sensitive_text(json.dumps({"deliver": PHONE_DELIVER}), force=True)
    assert "+155****2222" in redacted
    assert "+15550002222" not in redacted

    redacted_guid = redact_sensitive_text(json.dumps({"deliver": GUID_DELIVER}), force=True)
    assert "****" in redacted_guid
    assert "+15550002222" not in redacted_guid


def test_format_job_explicit_guid_never_echoes_phone(monkeypatch):
    """A pinned GUID projects as ``pinned`` + keyed label: never E.164 / raw GUID."""
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    monkeypatch.setenv("CRON_BB_LABEL_KEY_B64", base64.b64encode(b"\x22" * 32).decode())
    formatted = _format_job({
        "id": "job0example", "name": "daily-digest", "prompt": "digest",
        "deliver": GUID_DELIVER,
        "origin": {"platform": "bluebubbles", "chat_id": "any;+;chat0000example"},
        "schedule_display": "daily",
    })
    blob = json.dumps(formatted)
    assert "+15550002222" not in blob
    assert "****" not in blob
    assert "any;-;" not in blob
    assert formatted["deliver"] == "pinned"
    assert formatted["deliver_policy"] == "pinned"
    assert formatted["deliver_description"].startswith("DM · id-v1-")


def test_platform_home_token_resolves_to_home_not_origin(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    target = _resolve_single_delivery_target(
        {"id": "job0example", "origin": {"platform": "bluebubbles", "chat_id": "any;+;chat0000example"}},
        "bluebubbles:__HOME__")
    assert target is not None
    assert target["chat_id"] == HOME_GUID


def test_echoed_redacted_deliver_rejected_on_update(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    (tmp_path / "cron").mkdir()

    created = json.loads(cronjob(action="create", prompt="digest", schedule="every 1d",
                                 name="confusion-repro", deliver="bluebubbles"))
    assert created.get("success") is True, created
    job_id = created["job_id"]

    # Simulate the model copying redacted tool output into an update.
    echoed = redact_sensitive_text(PHONE_DELIVER, force=True)
    assert "****" in echoed
    updated = json.loads(cronjob(action="update", job_id=job_id, deliver=echoed))
    assert updated.get("success") is False
    assert "redacted" in str(updated.get("error", "")).lower()


def test_scheduler_fail_closed_if_stars_already_on_disk(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    assert _resolve_single_delivery_target(
        {"id": "job0example", "name": "digest"}, "bluebubbles:+155****2222") is None


@pytest.mark.asyncio
async def test_bluebubbles_send_does_not_chat_new_redacted_prefix(monkeypatch):
    """A loose ``^\\+\\d+`` match accepted ``+155****…`` as an address and called chat/new."""
    from gateway.config import PlatformConfig
    from gateway.platforms.base import SendResult
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "x")
    adapter = BlueBubblesAdapter(PlatformConfig(extra={"server_url": "http://localhost:1234", "password": "x"}))
    adapter._private_api_enabled = True
    adapter.client = object()

    async def _no_guid(_):
        return None

    created = []

    async def _create(address, message):
        created.append(address)
        return SendResult(success=False, error="")

    monkeypatch.setattr(adapter, "_resolve_chat_guid", _no_guid)
    monkeypatch.setattr(adapter, "_create_chat_for_handle", _create)

    result = await adapter.send("+155****2222", "hi")
    assert created == []
    assert result.success is False
    assert result.error
    assert "redacted" in result.error.lower()
    assert "+155****2222" not in result.error
