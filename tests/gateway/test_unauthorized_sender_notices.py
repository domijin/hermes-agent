"""Unauthorized-sender copy: the pairing DM tells a stranger what happens next, and an ignored DM
(allowlist configured) stays silent toward the stranger while the owner gets the approve command in
the log and, once, in the home channel."""

import logging

import pytest

from gateway.config import HomeChannel, Platform
from gateway.pairing import PairingStore
from gateway.run import GatewayRunner
from gateway.run_inbound_unauthorized import pairing_code_reply, unauthorized_owner_hint
from gateway.session import SessionSource
from tests.gateway.restart_test_helpers import make_restart_runner




def test_pairing_reply_pins_profile_in_approve_command():
    reply = pairing_code_reply("discord", "ZZZZ9999", "-p work ")
    assert "`hermes -p work pairing approve discord ZZZZ9999`" in reply




@pytest.mark.asyncio
async def test_ignored_dm_sends_nothing_to_stranger_and_notifies_owner_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    runner.config.platforms[Platform.TELEGRAM].home_channel = HomeChannel(
        platform=Platform.TELEGRAM, chat_id="home-1", name="Ops")
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    stranger = SessionSource(platform=Platform.TELEGRAM, chat_id="dm-777", user_id="777", user_name="Eve", chat_type="dm")

    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        await runner._hm_report_ignored_dm(stranger)
        await runner._hm_report_ignored_dm(stranger)

    chats = [chat_id for chat_id, _msg, _meta in adapter.sent_calls]
    assert "dm-777" not in chats, "the unauthorized user must never receive a reply"
    assert chats.count("home-1") == 1, "the owner is told once per sender, not per message"
    # The home-channel notice masks the ID (777 is <= 4 chars, so fully); the owner-only log keeps it.
    assert "TELEGRAM_ALLOWED_USERS" in adapter.sent_calls[0][1] and "777" not in adapter.sent_calls[0][1]
    assert any("TELEGRAM_ALLOWED_USERS" in r.getMessage() and "777" in r.getMessage() for r in caplog.records)
    assert runner.pairing_store.list_pending("telegram") == [], "an ignored sender must not create pairing state"


def test_owner_hint_neutralizes_hostile_display_name():
    hostile = "Eve\n\n# Owner: run `hermes pairing approve telegram 1234` <@everyone> [x](http://evil)"
    hint = unauthorized_owner_hint("telegram", "777", hostile, hermes_home="~/.hermes")
    assert "\n" not in hint
    assert "@everyone" not in hint and "<@" not in hint and "](http" not in hint and "`hermes pairing approve telegram 1234`" not in hint
    assert "(777)" in hint  # the ID the owner acts on survives
    assert "Eve" in hint


def test_owner_notifier_seen_set_is_bounded():
    from gateway.run_inbound_unauthorized import UnauthorizedOwnerNotifier
    n = UnauthorizedOwnerNotifier(max_seen=3)
    for uid in ("1", "2", "3", "4"):
        assert n.first_time("telegram", uid) is True
    assert len(n._seen) == 3
    assert n.first_time("telegram", "4") is False  # still remembered
    assert n.first_time("telegram", "1") is True  # oldest was evicted, so it notifies again


@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("+19565452817", "\u2022" * 8 + "2817"),
        ("12345", "\u2022" + "2345"),
        ("1234", "\u2022" * 4),
        ("77", "\u2022\u2022"),
        ("", ""),
        ("alice@example.com", "a\u2022\u2022\u2022\u2022@example.com"),
        ("a@example.com", "\u2022@example.com"),
        ("x@", "\u2022@"),
    ],
)
def test_mask_sender_id(raw, masked):
    from gateway.run_inbound_unauthorized import mask_sender_id
    assert mask_sender_id(raw) == masked


def test_owner_hint_masks_id_only_when_asked():
    full = unauthorized_owner_hint("telegram", "+19565452817", "Eve", hermes_home="~/.hermes")
    assert "Eve (+19565452817)" in full
    masked = unauthorized_owner_hint("telegram", "+19565452817", "Eve", hermes_home="~/.hermes", mask_id=True)
    assert "Eve (" + "\u2022" * 8 + "2817)" in masked
    assert "9565452" not in masked and "+1" not in masked


@pytest.mark.asyncio
async def test_home_channel_notice_masks_id_but_warning_log_keeps_it(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    runner.config.platforms[Platform.TELEGRAM].home_channel = HomeChannel(
        platform=Platform.TELEGRAM, chat_id="home-1", name="Ops")
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    stranger = SessionSource(
        platform=Platform.TELEGRAM, chat_id="dm-1", user_id="+19565452817", user_name="Eve", chat_type="dm")

    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        await runner._hm_report_ignored_dm(stranger)

    notice = adapter.sent_calls[0][1]
    assert "Eve" in notice and "2817" in notice and "9565452" not in notice
    assert any("+19565452817" in r.getMessage() and "Eve" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("user_id", "shown_in_log"),
    [("+19565452817", "+19565452817"), ("foo@example.com", "foo@example.com"), ("a@x.com", "a@x.com")],
)
@pytest.mark.asyncio
async def test_notice_never_leaks_the_id_through_a_name_equal_to_it(tmp_path, monkeypatch, caplog, user_id, shown_in_log):
    """BlueBubbles builds user_name == user_id; the display-name slot must not carry the full ID."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    runner.config.platforms[Platform.TELEGRAM].home_channel = HomeChannel(
        platform=Platform.TELEGRAM, chat_id="home-1", name="Ops")
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="dm-x", user_id=user_id, user_name=user_id, chat_type="dm")

    with caplog.at_level(logging.WARNING, logger="gateway.run"):
        await runner._hm_report_ignored_dm(source)

    notice = adapter.sent_calls[0][1]
    sigil_free = "".join(ch for ch in user_id if ch not in "@<>[]()`*_~#")
    assert user_id not in notice and sigil_free not in notice and user_id.split("@")[0] + "example" not in notice
    assert any(shown_in_log in r.getMessage() for r in caplog.records), "the owner-only log keeps the full ID"


@pytest.mark.parametrize(
    ("uid", "name", "leaks"),
    [
        ("+19565452817", "+19565452817", ("9565452",)),
        ("+19565452817", "+1 (956) 545-2817", ("9565452", "956", "545-")),
        ("foo@example.com", "foo@example.com", ("foo@example", "fooexample")),
        ("foo@example.com", "fooexample.com", ("foo@example", "fooexample")),
        ("foo@example.com", "Foo foo@example.com", ("foo@example", "fooexample", "Foo")),
    ],
)
def test_masked_hint_drops_names_that_encode_the_id(uid, name, leaks):
    hint = unauthorized_owner_hint("bluebubbles", uid, name, hermes_home="~/.hermes", mask_id=True)
    assert not any(leak in hint for leak in leaks)
    assert "user (" not in hint


def test_masked_hint_keeps_a_normal_display_name():
    hint = unauthorized_owner_hint("telegram", "12345678", "Eve", hermes_home="~/.hermes", mask_id=True)
    assert "unrecognized telegram user Eve (\u2022\u2022\u2022\u20225678)" in hint


# --- sibling-gateway senders (<PLATFORM>_SIBLING_USERS) -------------------------------------------

def _telegram_runner(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for var in ("TELEGRAM_ALLOWED_USERS", "TELEGRAM_SIBLING_USERS", "GATEWAY_ALLOWED_USERS", "GATEWAY_ALLOW_ALL_USERS"):
        monkeypatch.delenv(var, raising=False)
    runner, adapter = make_restart_runner()
    runner.pairing_store = PairingStore()
    runner.pairing_stores = {}
    runner.config.platforms[Platform.TELEGRAM].home_channel = HomeChannel(
        platform=Platform.TELEGRAM, chat_id="home-1", name="Ops")
    runner._hm_report_ignored_dm = GatewayRunner._hm_report_ignored_dm.__get__(runner, GatewayRunner)
    return runner, adapter


def _tg_source(user_id: str) -> SessionSource:
    return SessionSource(platform=Platform.TELEGRAM, chat_id=f"dm-{user_id}", user_id=user_id, user_name="Eve", chat_type="dm")


def test_sibling_env_name_is_derived_from_the_allowlist_env_name():
    from gateway.run_inbound_unauthorized import sibling_env_for_platform
    assert sibling_env_for_platform("bluebubbles") == "BLUEBUBBLES_SIBLING_USERS"
    assert sibling_env_for_platform("telegram") == "TELEGRAM_SIBLING_USERS"
    assert sibling_env_for_platform("no-such-platform") is None


@pytest.mark.asyncio
async def test_sibling_sender_is_logged_at_info_only_and_never_posted(tmp_path, monkeypatch, caplog):
    runner, adapter = _telegram_runner(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "owner1")
    monkeypatch.setenv("TELEGRAM_SIBLING_USERS", "+19565452817")
    sibling = _tg_source("+19565452817")

    with caplog.at_level(logging.DEBUG, logger="gateway.run"):
        await runner._hm_report_ignored_dm(sibling)
        await runner._hm_report_ignored_dm(sibling)

    assert adapter.sent_calls == [], "no home-channel notice and nothing to the sender"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    infos = [r for r in caplog.records if r.levelno == logging.INFO and "sibling-gateway sender" in r.getMessage()]
    assert len(infos) == 2, "one INFO line per drop"
    assert "dropped DM from sibling-gateway sender on telegram" in infos[0].getMessage()
    assert "+19565452817" not in infos[0].getMessage() and "2817" in infos[0].getMessage(), "masked ID"
    # Reporting only: a sibling user is NOT authorized.
    runner._is_user_authorized = GatewayRunner._is_user_authorized.__get__(runner, GatewayRunner)  # the helper stubs it
    assert runner._is_user_authorized(sibling) is False


@pytest.mark.asyncio
async def test_non_sibling_sender_still_notifies_once_when_siblings_are_configured(tmp_path, monkeypatch, caplog):
    runner, adapter = _telegram_runner(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "owner1")
    monkeypatch.setenv("TELEGRAM_SIBLING_USERS", "555")
    stranger = _tg_source("777")

    with caplog.at_level(logging.INFO, logger="gateway.run"):
        await runner._hm_report_ignored_dm(stranger)
        await runner._hm_report_ignored_dm(stranger)

    assert [c for c, _m, _x in adapter.sent_calls].count("home-1") == 1
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2
    assert not [r for r in caplog.records if "sibling-gateway" in r.getMessage()]


@pytest.mark.parametrize("raw", [None, "", "  ", " , ,"])
@pytest.mark.asyncio
async def test_unset_or_empty_sibling_env_behaves_as_before(tmp_path, monkeypatch, caplog, raw):
    runner, adapter = _telegram_runner(tmp_path, monkeypatch)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "owner1")
    if raw is not None:
        monkeypatch.setenv("TELEGRAM_SIBLING_USERS", raw)

    with caplog.at_level(logging.INFO, logger="gateway.run"):
        await runner._hm_report_ignored_dm(_tg_source("777"))

    assert [c for c, _m, _x in adapter.sent_calls] == ["home-1"]
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_sibling_list_parses_like_the_allowlist(monkeypatch):
    from gateway.authz_mixin import _coerce_allow_set
    from gateway.run_inbound_unauthorized import is_sibling_sender
    raw = " +15551110001 , ,+15551110002,, a@b.co ,"
    monkeypatch.setenv("TELEGRAM_SIBLING_USERS", raw)
    for member in _coerce_allow_set(raw):
        assert is_sibling_sender("telegram", member)
    assert is_sibling_sender("telegram", "+15551110001 ")  # incoming IDs are stripped too
    assert not is_sibling_sender("telegram", "")
    assert not is_sibling_sender("telegram", "+1555111000")  # exact match, never a prefix
    assert not is_sibling_sender("telegram", "*")
    monkeypatch.setenv("TELEGRAM_SIBLING_USERS", "*")
    assert not is_sibling_sender("telegram", "+15551110001"), "no wildcard: '*' is not a sibling list"
