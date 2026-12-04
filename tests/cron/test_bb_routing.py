"""BlueBubbles cron routing: GUID validation, keyed display labels, model-facing projection."""
from __future__ import annotations

import base64
import json

import pytest

from cron.bb_routing import (
    canonicalize_bb_deliver,
    chat_ref_token,
    project_job_routing_for_model,
    safe_chat_description,
    sanitize_bb_origin,
    validate_bb_deliver_write,
    validate_bb_guid,
)
from cron.job_args import _format_job
from cron.jobs import create_job, update_job
from cron.scheduler_delivery import _resolve_delivery_targets, _resolve_single_delivery_target
from tools.cronjob_tools import _validate_deliver_param, cronjob

# Fixed 32-byte test key (not a production secret).
_TEST_KEY = b"\x11" * 32
_TEST_KEY_B64 = base64.b64encode(_TEST_KEY).decode("ascii")

DM_GUID = "any;-;+15550001111"
GROUP_GUID = "any;+;chat0000example"


@pytest.fixture
def label_key(monkeypatch):
    monkeypatch.setenv("CRON_BB_LABEL_KEY_B64", _TEST_KEY_B64)


@pytest.fixture
def cron_store(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    (tmp_path / "cron").mkdir()
    return tmp_path


def _job(**fields):
    return {"id": "job0example", "name": "digest", "prompt": "hi",
            "schedule_display": "every 1d", "enabled": True, **fields}


def test_validate_bb_guid_accepts_dm_and_group():
    assert validate_bb_guid(DM_GUID) is None
    assert validate_bb_guid(GROUP_GUID) is None


def test_validate_bb_guid_rejects_bare_phone_and_stars():
    assert validate_bb_guid("+15550001111") is not None
    assert validate_bb_guid("any;-;+155****1111") is not None
    assert validate_bb_guid("not-a-guid") is not None


def test_hmac_ref_stable_and_not_guid_prefix(label_key):
    ref = chat_ref_token(DM_GUID, key=_TEST_KEY)
    assert ref is not None
    assert ref.startswith("v1-")
    assert len(ref) == 3 + 26  # v1- + 26 base32 chars
    assert "+1555" not in ref
    assert chat_ref_token(DM_GUID, key=_TEST_KEY) == ref
    assert chat_ref_token(GROUP_GUID, key=_TEST_KEY) != ref
    assert safe_chat_description(DM_GUID, key=_TEST_KEY).startswith("DM · id-v1-")
    assert safe_chat_description(GROUP_GUID, key=_TEST_KEY).startswith("Group · id-v1-")


def test_missing_key_yields_label_unavailable(monkeypatch):
    monkeypatch.delenv("CRON_BB_LABEL_KEY_B64", raising=False)
    assert chat_ref_token(DM_GUID) is None
    assert safe_chat_description(DM_GUID) == "Chat · label_unavailable"


def test_invalid_key_yields_label_unavailable(monkeypatch):
    monkeypatch.setenv("CRON_BB_LABEL_KEY_B64", base64.b64encode(b"short").decode())
    assert chat_ref_token(DM_GUID) is None
    assert safe_chat_description(DM_GUID) == "Chat · label_unavailable"


def test_validate_deliver_rejects_bare_phone_and_pin():
    assert validate_bb_deliver_write("bluebubbles:+15550001111") is not None
    assert validate_bb_deliver_write("BlueBubbles:+15550001111") is not None
    assert validate_bb_deliver_write("bluebubbles:pin:v1-aaaaaaaaaaaaaaaaaaaaaaaaaa") is not None
    assert validate_bb_deliver_write("pinned") is not None
    assert validate_bb_deliver_write("bluebubbles:__HOME__") is None
    assert validate_bb_deliver_write(f"bluebubbles:{GROUP_GUID}") is None
    assert validate_bb_deliver_write("origin") is None
    assert _validate_deliver_param("bluebubbles:+15550001111") is not None


def test_email_guid_writable():
    assert validate_bb_guid("any;-;alice@example.com") is None
    assert validate_bb_deliver_write("bluebubbles:any;-;alice@example.com") is None


def test_canonicalize_home_casing():
    assert canonicalize_bb_deliver("bluebubbles:__home__") == "bluebubbles:__HOME__"
    assert canonicalize_bb_deliver("bluebubbles:__Home__") == "bluebubbles:__HOME__"


def test_sanitize_invalid_bb_origin_dropped():
    assert sanitize_bb_origin({"platform": "bluebubbles", "chat_id": "+1555"}) is None
    ok = sanitize_bb_origin({"platform": "bluebubbles", "chat_id": GROUP_GUID})
    assert ok is not None
    assert ok["chat_id"] == GROUP_GUID


# --- origin immutability / create + update guards -------------------------------------------

def test_origin_immutable_after_create(cron_store):
    job = create_job(prompt="x", schedule="every 1d",
                     origin={"platform": "bluebubbles", "chat_id": GROUP_GUID})
    with pytest.raises(ValueError, match="origin"):
        update_job(job["id"], {"origin": {"platform": "bluebubbles", "chat_id": DM_GUID}})


def test_create_drops_invalid_bb_origin_and_defaults_local(cron_store):
    job = create_job(prompt="x", schedule="every 1d",
                     origin={"platform": "bluebubbles", "chat_id": "any;-;+155****9999"})
    assert job["origin"] is None
    assert job["deliver"] == "local"


def test_create_explicit_origin_without_valid_origin_raises(cron_store):
    with pytest.raises(ValueError, match="origin"):
        create_job(prompt="x", schedule="every 1d", deliver="origin",
                   origin={"platform": "bluebubbles", "chat_id": "+15550001111"})


def test_create_origin_token_in_list_requires_origin(cron_store):
    with pytest.raises(ValueError, match="origin"):
        create_job(prompt="x", schedule="every 1d", deliver="origin,telegram:123",
                   origin={"platform": "bluebubbles", "chat_id": "+1555"})


def test_create_bare_bb_with_invalid_origin_rejects(cron_store):
    with pytest.raises(ValueError, match="bluebubbles"):
        create_job(prompt="x", schedule="every 1d", deliver="bluebubbles",
                   origin={"platform": "bluebubbles", "chat_id": "any;-;+155****9999"})


def test_create_job_rejects_bare_bb_phone(cron_store):
    with pytest.raises(ValueError, match="phone"):
        create_job(prompt="x", schedule="every 1d", deliver="bluebubbles:+15550001111")


def test_update_job_rejects_redacted_deliver(cron_store):
    job = create_job(prompt="x", schedule="every 1d", deliver="local")
    with pytest.raises(ValueError, match="redacted"):
        update_job(job["id"], {"deliver": "bluebubbles:+155****1111"})


def test_cronjob_create_rejects_bare_bb_phone(cron_store):
    result = json.loads(cronjob(action="create", prompt="digest", schedule="every 1d",
                                name="bare-phone", deliver="bluebubbles:+15550001111"))
    assert result.get("success") is False


def test_update_origin_with_invalid_saved_origin_rejects(cron_store):
    from cron.jobs import load_jobs, save_jobs

    job = create_job(prompt="x", schedule="every 1d", deliver="local", origin=None)
    # A record saved before origins were validated: a redacted BlueBubbles chat id.
    jobs = load_jobs()
    for stored in jobs:
        if stored["id"] == job["id"]:
            stored["origin"] = {"platform": "bluebubbles", "chat_id": "any;-;+155****9999"}
    save_jobs(jobs)
    result = json.loads(cronjob(action="update", job_id=job["id"], deliver="origin"))
    assert result.get("success") is False
    assert "origin" in str(result.get("error", "")).lower()


# --- fire-time resolution (fail closed) -------------------------------------------------------

def test_resolve_bb_redacted_fail_closed(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    assert _resolve_single_delivery_target(
        {"id": "j", "origin": {"platform": "bluebubbles", "chat_id": GROUP_GUID}},
        "bluebubbles:+155****1111") is None
    assert _resolve_single_delivery_target(
        {"id": "j", "origin": {"platform": "bluebubbles", "chat_id": "any;-;+155****9999"}},
        "origin") is None


def test_resolve_bb_redacted_guid_fail_closed(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    assert _resolve_single_delivery_target({"id": "j"}, "bluebubbles:any;-;+155****1111") is None


def test_resolve_bb_valid_guid_pin(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    target = _resolve_single_delivery_target(
        {"id": "j", "origin": {"platform": "bluebubbles", "chat_id": GROUP_GUID}},
        f"bluebubbles:{GROUP_GUID}")
    assert target is not None
    assert target["chat_id"] == GROUP_GUID


def test_resolve_bb_bare_phone_fail_closed(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    assert _resolve_single_delivery_target({"id": "j"}, "bluebubbles:+15550009876") is None


def test_resolve_bb_invalid_home_fail_closed(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", "+155****1111")
    assert _resolve_single_delivery_target({"id": "j"}, "bluebubbles:__HOME__") is None
    assert _resolve_single_delivery_target({"id": "j"}, "bluebubbles") is None


def test_resolve_display_only_tokens_fail_closed(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    for token in ("bluebubbles:__UNCHANGED__", "bluebubbles:pinned",
                  "bluebubbles:pin:v1-aaaaaaaaaaaaaaaaaaaaaaaaaa"):
        assert _resolve_single_delivery_target({"id": "j"}, token) is None, token


def test_sms_redacted_fail_closed(monkeypatch):
    monkeypatch.setenv("SMS_HOME_CHANNEL", "+15550000000")
    assert _resolve_single_delivery_target({"id": "j"}, "sms:+155****9876") is None


def test_multi_target_unresolved_bb_surfaces_opaque_error(monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    skipped: list = []
    targets = _resolve_delivery_targets(
        {"id": "j", "deliver": f"bluebubbles:+15550009876,bluebubbles:{GROUP_GUID}"},
        skipped=skipped)
    assert [t["chat_id"] for t in targets] == [GROUP_GUID]
    assert any("bluebubbles" in e for e in skipped)
    assert not any("+1555" in e for e in skipped)


# --- model-facing projection (cronjob list/get) -----------------------------------------------

def test_format_job_policy_a_omits_guid(label_key, monkeypatch):
    monkeypatch.setenv("BLUEBUBBLES_HOME_CHANNEL", DM_GUID)
    formatted = _format_job(_job(deliver=f"bluebubbles:{DM_GUID}",
                                 origin={"platform": "bluebubbles", "chat_id": GROUP_GUID}))
    blob = json.dumps(formatted)
    assert DM_GUID not in blob
    assert GROUP_GUID not in blob
    assert "+1555" not in blob
    assert formatted["deliver_policy"] == "pinned"
    assert formatted["deliver"] == "pinned"
    assert formatted["deliver_description"].startswith("DM · id-v1-")
    assert formatted["origin_description"].startswith("Group · id-v1-")
    assert formatted["pin_ref"].startswith("pin:v1-")


def test_format_job_missing_key_never_falls_back(monkeypatch):
    monkeypatch.delenv("CRON_BB_LABEL_KEY_B64", raising=False)
    formatted = _format_job(_job(deliver=f"bluebubbles:{DM_GUID}"))
    blob = json.dumps(formatted)
    assert DM_GUID not in blob
    assert "+1555" not in blob
    assert formatted["deliver_description"] == "Chat · label_unavailable"
    assert formatted["pin_ref"] == "pin:label_unavailable"


def test_format_job_origin_policy(label_key):
    formatted = _format_job(_job(deliver="origin",
                                 origin={"platform": "bluebubbles", "chat_id": GROUP_GUID}))
    assert formatted["deliver"] == "origin"
    assert formatted["deliver_policy"] == "origin"
    assert "creation chat" in formatted["deliver_description"]
    assert GROUP_GUID not in json.dumps(formatted)


def test_format_job_sanitizes_last_delivery_error(label_key):
    formatted = _format_job(_job(
        deliver="local",
        last_delivery_error=f"no delivery target resolved for deliver=bluebubbles:{DM_GUID}; +15550002222"))
    blob = json.dumps(formatted)
    assert DM_GUID not in blob
    assert "+15550002222" not in blob
    assert "****" not in blob


def test_format_job_non_bb_phone_target_withheld():
    formatted = _format_job(_job(deliver="sms:+15550002222"))
    assert formatted["deliver"] == "sms:__UNCHANGED__"
    assert "+15550002222" not in json.dumps(formatted)


def test_project_collision_helper_smoke(label_key):
    job = {"deliver": "origin", "origin": {"platform": "bluebubbles", "chat_id": GROUP_GUID}}
    assert (project_job_routing_for_model(job)["origin_description"]
            == project_job_routing_for_model(dict(job))["origin_description"])


def test_bare_bluebubbles_with_origin_projects_as_origin(label_key, monkeypatch):
    monkeypatch.delenv("BLUEBUBBLES_HOME_CHANNEL", raising=False)
    formatted = _format_job(_job(deliver="bluebubbles",
                                 origin={"platform": "bluebubbles", "chat_id": GROUP_GUID}))
    assert formatted["deliver"] == "origin"
    assert formatted["deliver_policy"] == "origin"
    assert "creation chat" in formatted["deliver_description"]


def test_bare_bb_invalid_origin_projects_local_not_home(label_key, monkeypatch):
    monkeypatch.delenv("BLUEBUBBLES_HOME_CHANNEL", raising=False)
    formatted = _format_job(_job(deliver="bluebubbles",
                                 origin={"platform": "bluebubbles", "chat_id": "any;-;+155****9999"}))
    assert formatted["deliver"] == "local"
    assert formatted["deliver_policy"] == "unresolved"
    assert "HOME" not in json.dumps(formatted)
