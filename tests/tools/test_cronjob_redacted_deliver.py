"""Reject redacted phone echoes in cronjob deliver create/update."""
from __future__ import annotations

import json

from tools.cronjob_tools import _validate_deliver_param, cronjob


def test_validate_deliver_param_rejects_stars():
    error = _validate_deliver_param("bluebubbles:+155****2222")
    assert error
    assert "redacted" in error.lower()
    assert _validate_deliver_param("bluebubbles:__UNCHANGED__")
    assert _validate_deliver_param("sms:__UNCHANGED__")
    assert _validate_deliver_param("bluebubbles") is None
    assert _validate_deliver_param("origin") is None
    assert _validate_deliver_param("bluebubbles:any;-;+15550001111") is None


def test_cronjob_create_rejects_redacted_deliver(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    (tmp_path / "cron").mkdir()

    result = json.loads(cronjob(action="create", prompt="digest", schedule="every 1d",
                                name="redacted-deliver-test", deliver="bluebubbles:+155****2222"))
    assert result.get("success") is False
    assert "redacted" in str(result.get("error", "")).lower()


def test_cronjob_create_result_does_not_echo_guid(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    (tmp_path / "cron").mkdir()

    raw = cronjob(action="create", prompt="digest", schedule="every 1d",
                  name="pinned-guid", deliver="bluebubbles:any;-;+15550001111")
    result = json.loads(raw)
    assert result.get("success") is True, result
    assert "+15550001111" not in raw
    assert result["deliver"] == "pinned"
