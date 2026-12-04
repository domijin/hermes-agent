"""Redacted / bare-phone BlueBubbles targets must not route (fail closed).

Tool-output redaction masks E.164 numbers as ``+155****1111``. BlueBubbles delivery refuses such a
target instead of "repairing" it to the home channel or the origin chat.
"""
from __future__ import annotations

from cron.scheduler_delivery import _resolve_single_delivery_target

HOME_GUID = "any;-;+15550001111"


def test_redacted_explicit_phone_fail_closed_for_bb(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    assert _resolve_single_delivery_target(
        {"id": "job1", "name": "digest"}, "bluebubbles:+155****2222") is None


def test_bare_phone_fail_closed_for_bb(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    assert _resolve_single_delivery_target(
        {"id": "job1", "name": "digest"}, "bluebubbles:+15550009876") is None


def test_redacted_failure_is_reported_not_dropped(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    skipped: list = []
    assert _resolve_single_delivery_target(
        {"id": "job1", "name": "digest"}, "bluebubbles:+155****2222", skipped=skipped) is None
    assert skipped and "bluebubbles" in skipped[0]
    assert "****" not in skipped[0]


def test_valid_bb_guid_is_kept(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", HOME_GUID)
    guid = "any;-;+15550009876"
    target = _resolve_single_delivery_target({"id": "job1", "name": "digest"}, f"bluebubbles:{guid}")
    assert target is not None
    assert target["chat_id"] == guid
