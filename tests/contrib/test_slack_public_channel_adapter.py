"""Tests for the ``slack_public_channel`` user platform plugin (contrib/plugins/).

The plugin registers the platform name ``slack`` with a ``SlackAdapter`` subclass that adds
public-channel UX on top of upstream behaviour:

* config readers: ``ephemeral_intermediate_in_channels``, ``ephemeral_recipients``,
  ``approve_send_in_channels``, ``public_channels``, ``default_channel_policy``;
* ``_channel_policy`` precedence (approve_send > ephemeral_intermediate > public_channels >
  1:1 DM ``D`` ids (always public) > default_channel_policy);
* ``send()`` routing: cron sends stay public, ephemeral intermediates go out via
  ``chat.postEphemeral``, finals under an approval policy wait for an Approve/Deny click;
* the ``hermes_send_approve`` / ``hermes_send_deny`` Block Kit handlers registered through
  ``ctx.register_slack_action_handler``.

Slack ids here are placeholders (``CPUB``, ``UEXAMPLE1``), never real workspace ids.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_REPO = Path(__file__).resolve().parents[2]
_CONTRIB_PLUGINS = _REPO / "contrib" / "plugins"
for _p in (str(_REPO), str(_CONTRIB_PLUGINS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import plugins.platforms.slack.adapter as _slack_mod

_slack_mod.SLACK_AVAILABLE = True

from gateway.config import PlatformConfig
from plugins.platforms.slack.adapter import SlackAdapter

import slack_public_channel as _plugin_pkg
from slack_public_channel import adapter as _plugin_mod

RECIPIENT = "UEXAMPLE1"
OTHER_RECIPIENT = "UEXAMPLE2"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_adapter(extra=None):
    """Plugin adapter with mocked Slack internals; ``extra`` populates config.extra."""
    config = PlatformConfig(enabled=True, token="xoxb-test", extra=extra or {})
    adapter = _plugin_mod.PublicChannelSlackAdapter(config)
    adapter._app = MagicMock()
    adapter._bot_user_id = "U_BOT"
    adapter._team_clients = {"T1": AsyncMock()}
    adapter._team_bot_user_ids = {"T1": "U_BOT"}
    adapter._channel_team = {"CPUB": "T1", "COTHER": "T1"}
    adapter._pop_slash_context = MagicMock(return_value=None)
    return adapter


async def _click_when_prompted(adapter, action_id, user_id=RECIPIENT):
    for _ in range(200):
        if adapter._send_approval_events:
            break
        await asyncio.sleep(0.01)
    (approval_key,) = list(adapter._send_approval_events.keys())
    await adapter._handle_send_approval_action(
        ack=AsyncMock(),
        body={"user": {"id": user_id}},
        action={"action_id": action_id, "value": approval_key},
    )


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in (
        "SLACK_EPHEMERAL_INTERMEDIATE_IN_CHANNELS", "SLACK_EPHEMERAL_RECIPIENTS",
        "SLACK_APPROVE_SEND_IN_CHANNELS", "SLACK_DEFAULT_CHANNEL_POLICY", "SLACK_PUBLIC_CHANNELS",
    ):
        monkeypatch.delenv(var, raising=False)


# ===========================================================================
# Shape
# ===========================================================================

def test_adapter_subclasses_upstream_slack_adapter():
    assert issubclass(_plugin_mod.PublicChannelSlackAdapter, SlackAdapter)


# ===========================================================================
# Config readers
# ===========================================================================

class TestEphemeralIntermediateChannelsReader:
    def test_unset_returns_empty(self):
        assert _make_adapter()._slack_ephemeral_intermediate_in_channels() == set()

    def test_list_form(self):
        a = _make_adapter({"ephemeral_intermediate_in_channels": ["C1", "C2"]})
        assert a._slack_ephemeral_intermediate_in_channels() == {"C1", "C2"}

    def test_csv_string(self):
        a = _make_adapter({"ephemeral_intermediate_in_channels": "C1,C2 , C3"})
        assert a._slack_ephemeral_intermediate_in_channels() == {"C1", "C2", "C3"}

    def test_env_override_when_unset(self, monkeypatch):
        monkeypatch.setenv("SLACK_EPHEMERAL_INTERMEDIATE_IN_CHANNELS", "CENV")
        assert _make_adapter()._slack_ephemeral_intermediate_in_channels() == {"CENV"}


class TestEphemeralRecipientsReader:
    def test_unset_returns_empty_list(self):
        assert _make_adapter()._slack_ephemeral_recipients() == []

    def test_list_preserves_order(self):
        a = _make_adapter({"ephemeral_recipients": ["U1", "U2", "U3"]})
        assert a._slack_ephemeral_recipients() == ["U1", "U2", "U3"]

    def test_csv_string(self):
        a = _make_adapter({"ephemeral_recipients": "U1, U2"})
        assert a._slack_ephemeral_recipients() == ["U1", "U2"]

    def test_env_override_when_unset(self, monkeypatch):
        monkeypatch.setenv("SLACK_EPHEMERAL_RECIPIENTS", "U1,U2")
        assert _make_adapter()._slack_ephemeral_recipients() == ["U1", "U2"]


class TestApproveSendChannelsReader:
    def test_unset_empty(self):
        assert _make_adapter()._slack_approve_send_in_channels() == set()

    def test_list_form(self):
        a = _make_adapter({"approve_send_in_channels": ["CPUB"]})
        assert a._slack_approve_send_in_channels() == {"CPUB"}

    def test_csv_string(self):
        a = _make_adapter({"approve_send_in_channels": "CPUB, C2"})
        assert a._slack_approve_send_in_channels() == {"CPUB", "C2"}

    def test_env_override_when_unset(self, monkeypatch):
        monkeypatch.setenv("SLACK_APPROVE_SEND_IN_CHANNELS", "CENV")
        assert _make_adapter()._slack_approve_send_in_channels() == {"CENV"}


class TestDefaultChannelPolicyReader:
    def test_unset_defaults_to_public(self):
        assert _make_adapter()._slack_default_channel_policy() == "public"

    def test_explicit_ephemeral(self):
        a = _make_adapter({"default_channel_policy": "ephemeral"})
        assert a._slack_default_channel_policy() == "ephemeral"

    def test_explicit_ephemeral_with_approval(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval"})
        assert a._slack_default_channel_policy() == "ephemeral_with_approval"

    def test_whitespace_and_case_normalized(self):
        a = _make_adapter({"default_channel_policy": "  EPHEMERAL  "})
        assert a._slack_default_channel_policy() == "ephemeral"

    def test_env_override_when_unset(self, monkeypatch):
        monkeypatch.setenv("SLACK_DEFAULT_CHANNEL_POLICY", "ephemeral_with_approval")
        assert _make_adapter()._slack_default_channel_policy() == "ephemeral_with_approval"

    def test_invalid_value_coerced_to_public(self):
        a = _make_adapter({"default_channel_policy": "nonsense"})
        assert a._slack_default_channel_policy() == "public"


class TestPublicChannelsReader:
    def test_unset_empty(self):
        assert _make_adapter()._slack_public_channels() == set()

    def test_list_form(self):
        a = _make_adapter({"public_channels": ["CPUB", "C2"]})
        assert a._slack_public_channels() == {"CPUB", "C2"}

    def test_csv_string(self):
        a = _make_adapter({"public_channels": "CPUB, C2"})
        assert a._slack_public_channels() == {"CPUB", "C2"}

    def test_env_override_when_unset(self, monkeypatch):
        monkeypatch.setenv("SLACK_PUBLIC_CHANNELS", "CENV")
        assert _make_adapter()._slack_public_channels() == {"CENV"}


class TestChannelPolicyPrecedence:
    def test_approve_send_wins(self):
        a = _make_adapter({
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "public_channels": ["CPUB"],
            "default_channel_policy": "ephemeral",
        })
        assert a._channel_policy("CPUB") == "ephemeral_with_approval"

    def test_ephemeral_intermediate_second(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "public_channels": ["CPUB"],
            "default_channel_policy": "public",
        })
        assert a._channel_policy("CPUB") == "ephemeral"

    def test_public_channels_third(self):
        a = _make_adapter({
            "public_channels": ["CPUB"],
            "default_channel_policy": "ephemeral_with_approval",
        })
        assert a._channel_policy("CPUB") == "public"

    def test_unlisted_falls_to_default(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval"})
        assert a._channel_policy("COTHER") == "ephemeral_with_approval"

    def test_unlisted_default_unset_is_public(self):
        assert _make_adapter()._channel_policy("COTHER") == "public"


# ===========================================================================
# _send_ephemeral_to_recipients
# ===========================================================================

class TestSendEphemeralToRecipients:
    @pytest.mark.asyncio
    async def test_calls_post_ephemeral_per_recipient(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT, OTHER_RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})

        result = await a._send_ephemeral_to_recipients("CPUB", "hello world")

        assert result.success is True
        assert client.chat_postEphemeral.await_count == 2
        assert {c.kwargs["user"] for c in client.chat_postEphemeral.await_args_list} == {
            RECIPIENT, OTHER_RECIPIENT}
        for c in client.chat_postEphemeral.await_args_list:
            assert c.kwargs["channel"] == "CPUB"
            assert c.kwargs["text"]

    @pytest.mark.asyncio
    async def test_thread_ts_from_metadata(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})

        await a._send_ephemeral_to_recipients("CPUB", "hi", {"thread_id": "111.222"})

        assert client.chat_postEphemeral.await_args.kwargs["thread_ts"] == "111.222"

    @pytest.mark.asyncio
    async def test_no_recipients_drops_silently(self):
        a = _make_adapter()
        a._team_clients["T1"].chat_postEphemeral = AsyncMock()

        result = await a._send_ephemeral_to_recipients("CPUB", "hello")

        assert result.success is True
        assert result.error == "no-recipients-configured"
        a._team_clients["T1"].chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_post_ephemeral_exception_continues(self):
        """One failing recipient must not block delivery to the others."""
        a = _make_adapter({"ephemeral_recipients": ["U_FAIL", "U_OK"]})

        async def selective_fail(**kw):
            if kw.get("user") == "U_FAIL":
                raise RuntimeError("Slack 500")
            return {"ok": True}

        a._team_clients["T1"].chat_postEphemeral = AsyncMock(side_effect=selective_fail)
        result = await a._send_ephemeral_to_recipients("CPUB", "msg")
        assert result.success is True
        assert a._team_clients["T1"].chat_postEphemeral.await_count == 2


# ===========================================================================
# _send_await_send_approval + _handle_send_approval_action
# ===========================================================================

class TestSendApprovalRoundtrip:
    @pytest.mark.asyncio
    async def test_prompt_is_block_kit_with_both_buttons(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})

        await a._send_await_send_approval("CPUB", "msg", timeout=0.05)

        kwargs = client.chat_postEphemeral.await_args.kwargs
        assert kwargs["user"] == RECIPIENT
        action_ids = [e["action_id"] for b in kwargs["blocks"] if b["type"] == "actions"
                      for e in b["elements"]]
        assert action_ids == ["hermes_send_approve", "hermes_send_deny"]

    @pytest.mark.asyncio
    async def test_approve_button_returns_true(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._team_clients["T1"].chat_postEphemeral = AsyncMock(return_value={"ok": True})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve"))
            t = tg.create_task(a._send_await_send_approval("CPUB", "the message", timeout=2.0))
        assert t.result() is True
        assert a._send_approval_events == {}
        assert a._send_approval_results == {}

    @pytest.mark.asyncio
    async def test_deny_button_returns_false(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._team_clients["T1"].chat_postEphemeral = AsyncMock(return_value={"ok": True})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_deny"))
            t = tg.create_task(a._send_await_send_approval("CPUB", "the message", timeout=2.0))
        assert t.result() is False

    @pytest.mark.asyncio
    async def test_unauthorized_click_ignored(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._team_clients["T1"].chat_postEphemeral = AsyncMock(return_value={"ok": True})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve", user_id="U_STRANGER"))
            t = tg.create_task(a._send_await_send_approval("CPUB", "msg", timeout=0.5))
        assert t.result() is False  # stranger's click ignored -> timeout -> deny

    @pytest.mark.asyncio
    async def test_no_recipients_denies_by_default(self):
        a = _make_adapter()
        a._team_clients["T1"].chat_postEphemeral = AsyncMock()
        assert await a._send_await_send_approval("CPUB", "msg", timeout=0.1) is False
        a._team_clients["T1"].chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_timeout_denies(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._team_clients["T1"].chat_postEphemeral = AsyncMock(return_value={"ok": True})
        assert await a._send_await_send_approval("CPUB", "msg", timeout=0.1) is False
        assert a._send_approval_events == {}

    @pytest.mark.asyncio
    async def test_approve_click_replaces_buttons_with_confirmation(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        respond = AsyncMock()
        a._send_approval_events["test-key"] = asyncio.Event()

        await a._handle_send_approval_action(
            ack=AsyncMock(),
            body={
                "user": {"id": RECIPIENT, "name": "approver"},
                "message": {"blocks": [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "draft answer"}},
                ]},
            },
            action={"action_id": "hermes_send_approve", "value": "test-key"},
            respond=respond,
        )

        respond.assert_awaited_once()
        kwargs = respond.await_args.kwargs
        assert kwargs.get("replace_original") is True
        assert "Approved by approver" in kwargs.get("text", "")
        section_texts = [b["text"]["text"] for b in kwargs.get("blocks", [])
                         if b.get("type") == "section"]
        assert any("draft answer" in t for t in section_texts)

    @pytest.mark.asyncio
    async def test_deny_click_replaces_buttons_with_deny_confirmation(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        respond = AsyncMock()
        a._send_approval_events["test-key"] = asyncio.Event()

        await a._handle_send_approval_action(
            ack=AsyncMock(),
            body={"user": {"id": RECIPIENT, "name": "approver"}, "message": {"blocks": []}},
            action={"action_id": "hermes_send_deny", "value": "test-key"},
            respond=respond,
        )

        respond.assert_awaited_once()
        assert respond.await_args.kwargs.get("replace_original") is True
        assert "Denied by approver" in respond.await_args.kwargs.get("text", "")

    @pytest.mark.asyncio
    async def test_action_handler_works_without_respond(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        event = asyncio.Event()
        a._send_approval_events["test-key"] = event

        await a._handle_send_approval_action(
            ack=AsyncMock(),
            body={"user": {"id": RECIPIENT}, "message": {"blocks": []}},
            action={"action_id": "hermes_send_approve", "value": "test-key"},
        )

        assert event.is_set()
        assert a._send_approval_results.get("test-key") is True

    @pytest.mark.asyncio
    async def test_click_on_expired_prompt_is_acked_and_ignored(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        ack = AsyncMock()
        await a._handle_send_approval_action(
            ack=ack, body={"user": {"id": RECIPIENT}},
            action={"action_id": "hermes_send_approve", "value": "gone"},
        )
        ack.assert_awaited_once()
        assert a._send_approval_results == {}


# ===========================================================================
# send() routing
# ===========================================================================

class TestApprovalOutcomeReportedToLedger:
    """The final send's ``SendResult`` feeds the delivery ledger: ``success=True`` marks the row
    delivered (never redelivered), ``success=False`` marks it failed (bounded retry).

    * Approve -> posted, success.
    * Deny -> a human decision, terminal: success=True / ``user-denied`` (nothing to redeliver).
    * Timeout -> nobody decided and nothing was posted: terminal like Deny (success=True, so the
      ledger does not re-prompt), but with its own error ``approval-timeout`` and an ephemeral
      notice to the recipients, so the drop is visible instead of silent.
    * No recipients -> configuration error a retry cannot fix: stays terminal (success=True).
    """

    def _gated(self, **extra):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": [RECIPIENT], **extra})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})
        return a, client

    @pytest.mark.asyncio
    async def test_decision_is_tri_state(self):
        a, _ = self._gated()
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve"))
            t = tg.create_task(a._await_send_decision("CPUB", "m", timeout=2.0))
        assert t.result() == "approved"
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_deny"))
            t = tg.create_task(a._await_send_decision("CPUB", "m", timeout=2.0))
        assert t.result() == "denied"
        assert await a._await_send_decision("CPUB", "m", timeout=0.05) == "timeout"
        assert a._send_approval_events == {}

    @pytest.mark.asyncio
    async def test_decision_no_recipients(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval"})
        assert await a._await_send_decision("CPUB", "m", timeout=0.05) == "no-recipients"

    @pytest.mark.asyncio
    async def test_timeout_final_send_is_terminal_visible_and_posts_nothing(self):
        a, client = self._gated()
        a._approval_timeout_s = 0.05

        result = await asyncio.wait_for(
            a.send("CPUB", "reply", metadata={"is_final": True}), timeout=5)

        assert result.success is True  # terminal: the ledger must not re-prompt
        assert result.error == "approval-timeout"  # distinct from a human Deny
        client.chat_postMessage.assert_not_awaited()
        assert a._send_approval_events == {}

    @pytest.mark.asyncio
    async def test_timeout_notifies_recipients_ephemerally(self):
        a, client = self._gated()
        a._approval_timeout_s = 0.05

        await asyncio.wait_for(a.send("CPUB", "reply", metadata={"is_final": True}), timeout=5)

        # call 1 = the Approve/Deny prompt, last call = the plain-text notice
        assert client.chat_postEphemeral.await_count == 2
        notice = client.chat_postEphemeral.await_args.kwargs
        assert notice["user"] == RECIPIENT and notice["channel"] == "CPUB"
        assert "blocks" not in notice
        assert "not posted" in notice["text"].lower() and "timed out" in notice["text"].lower()

    @pytest.mark.asyncio
    async def test_timeout_notice_failure_does_not_break_the_result(self):
        a, client = self._gated()
        a._approval_timeout_s = 0.05
        client.chat_postEphemeral = AsyncMock(
            side_effect=[{"ok": True}, RuntimeError("slack down")])

        result = await asyncio.wait_for(
            a.send("CPUB", "reply", metadata={"is_final": True}), timeout=5)

        assert result.success is True and result.error == "approval-timeout"

    @pytest.mark.asyncio
    async def test_deny_sends_no_timeout_notice(self):
        a, client = self._gated()
        task = asyncio.ensure_future(a.send("CPUB", "reply", metadata={"is_final": True}))
        await _click_when_prompted(a, _plugin_mod.DENY_ACTION_ID)
        await asyncio.wait_for(task, timeout=5)
        assert client.chat_postEphemeral.await_count == 1  # the prompt only

    @pytest.mark.asyncio
    async def test_deny_final_send_stays_terminal_success(self):
        a, client = self._gated()
        task = asyncio.ensure_future(a.send("CPUB", "reply", metadata={"is_final": True}))
        await _click_when_prompted(a, _plugin_mod.DENY_ACTION_ID)
        result = await asyncio.wait_for(task, timeout=5)

        assert result.success is True
        assert result.error == "user-denied"
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_approve_final_send_posts(self):
        a, client = self._gated()
        task = asyncio.ensure_future(a.send("CPUB", "reply", metadata={"is_final": True}))
        await _click_when_prompted(a, _plugin_mod.APPROVE_ACTION_ID)
        result = await asyncio.wait_for(task, timeout=5)

        assert result.success is True
        client.chat_postMessage.assert_awaited()

    @pytest.mark.asyncio
    async def test_no_recipients_final_send_stays_terminal_success(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval"})
        client = a._team_clients["T1"]
        client.chat_postMessage = AsyncMock()

        result = await a.send("CPUB", "reply", metadata={"is_final": True})

        assert result.success is True
        assert result.error == "user-denied"
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancelled_wait_cleans_up_pending_state(self):
        a, _ = self._gated()
        task = asyncio.ensure_future(a.send("CPUB", "reply", metadata={"is_final": True}))
        for _ in range(200):
            if a._send_approval_events:
                break
            await asyncio.sleep(0.01)
        assert a._send_approval_events
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert a._send_approval_events == {}
        assert a._send_approval_results == {}
        assert not _plugin_mod._PENDING_APPROVALS


class TestApprovalTimeoutHardening:
    """Review findings on the approval-timeout path: the Approve/timeout race, a bounded notice,
    per-recipient notice routing, and fail-closed handling of a decision with no result."""

    def _gated(self, recipients=None):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": recipients or [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})
        return a, client

    def test_default_approval_timeout_is_600s(self):
        assert _make_adapter()._approval_timeout_s == 600.0

    @pytest.mark.asyncio
    async def test_approve_racing_the_deadline_is_approved_not_timeout(self, monkeypatch):
        a, _ = self._gated()

        async def racing_wait_for(aw, timeout):
            aw.close()
            (key,) = a._send_approval_events
            a._send_approval_results[key] = True
            a._send_approval_events[key].set()  # the click lands in the deadline's loop tick
            raise TimeoutError

        monkeypatch.setattr(asyncio, "wait_for", racing_wait_for)
        assert await a._await_send_decision("CPUB", "m", timeout=1.0) == "approved"

    @pytest.mark.asyncio
    async def test_deny_racing_the_deadline_is_denied_not_timeout(self, monkeypatch):
        a, _ = self._gated()

        async def racing_wait_for(aw, timeout):
            aw.close()
            (key,) = a._send_approval_events
            a._send_approval_results[key] = False
            a._send_approval_events[key].set()
            raise TimeoutError

        monkeypatch.setattr(asyncio, "wait_for", racing_wait_for)
        assert await a._await_send_decision("CPUB", "m", timeout=1.0) == "denied"

    @pytest.mark.asyncio
    async def test_event_set_without_a_result_fails_closed(self, monkeypatch):
        a, _ = self._gated()

        async def wait_for_sets_event_only(aw, timeout):
            aw.close()
            (key,) = a._send_approval_events
            a._send_approval_events[key].set()

        monkeypatch.setattr(asyncio, "wait_for", wait_for_sets_event_only)
        assert await a._await_send_decision("CPUB", "m", timeout=1.0) == "denied"

    @pytest.mark.asyncio
    async def test_hanging_notice_does_not_hang_send(self, monkeypatch):
        a, client = self._gated()
        a._approval_timeout_s = 0.05
        monkeypatch.setattr(_plugin_mod, "_NOTICE_TIMEOUT_SECONDS", 0.05)

        async def prompt_then_hang(**kwargs):
            if "blocks" in kwargs:
                return {"ok": True}
            await asyncio.sleep(30)

        client.chat_postEphemeral = AsyncMock(side_effect=prompt_then_hang)

        result = await asyncio.wait_for(
            a.send("CPUB", "reply", metadata={"is_final": True}), timeout=3)

        assert result.success is True and result.error == "approval-timeout"
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_notice_reaches_every_recipient_in_the_thread_and_names_the_channel(self):
        a, client = self._gated([RECIPIENT, OTHER_RECIPIENT])
        a._approval_timeout_s = 0.05

        await asyncio.wait_for(
            a.send("CPUB", "reply", metadata={"is_final": True, "thread_id": "123.456"}),
            timeout=5)

        notices = [c.kwargs for c in client.chat_postEphemeral.await_args_list
                   if "blocks" not in c.kwargs]
        assert sorted(n["user"] for n in notices) == sorted([RECIPIENT, OTHER_RECIPIENT])
        for n in notices:
            assert n["thread_ts"] == "123.456"
            assert "<#CPUB>" in n["text"]
            assert "buttons" in n["text"].lower()


class TestApprovalPromptFanOut:
    """The Approve/Deny prompt goes to every recipient concurrently under a bound. When no prompt
    reached anyone, nobody can click, so the gate fails fast instead of holding the session for the
    whole approval wait."""

    def _gated(self, recipients=None):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": recipients or [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})
        return a, client

    @pytest.mark.asyncio
    async def test_no_prompt_delivered_fails_fast_instead_of_waiting(self):
        a, client = self._gated()
        client.chat_postEphemeral = AsyncMock(side_effect=RuntimeError("user_not_in_channel"))

        # The default 600 s wait is in force: only a fail-fast path returns inside the bound.
        decision = await asyncio.wait_for(a._await_send_decision("CPUB", "m"), timeout=2)

        assert decision == "prompt-failed"
        assert a._send_approval_events == {}
        assert not _plugin_mod._PENDING_APPROVALS

    @pytest.mark.asyncio
    async def test_final_send_with_no_prompt_delivered_is_terminal_and_posts_nothing(self):
        a, client = self._gated()
        client.chat_postEphemeral = AsyncMock(side_effect=RuntimeError("user_not_in_channel"))

        result = await asyncio.wait_for(
            a.send("CPUB", "reply", metadata={"is_final": True}), timeout=2)

        assert result.success is True  # terminal, like no-recipients
        assert result.error == "approval-prompt-failed"
        client.chat_postMessage.assert_not_awaited()
        assert client.chat_postEphemeral.await_count == 1  # the failed prompt; no timeout notice

    @pytest.mark.asyncio
    async def test_hung_prompt_for_one_recipient_does_not_hold_the_gate(self, monkeypatch):
        monkeypatch.setattr(_plugin_mod, "_PROMPT_TIMEOUT_SECONDS", 0.05, raising=False)
        a, client = self._gated([RECIPIENT, OTHER_RECIPIENT])

        async def hang_for_first(**kwargs):
            if kwargs["user"] == RECIPIENT:
                await asyncio.sleep(30)
            return {"ok": True}

        client.chat_postEphemeral = AsyncMock(side_effect=hang_for_first)
        task = asyncio.ensure_future(a._await_send_decision("CPUB", "m", timeout=5.0))
        await _click_when_prompted(a, _plugin_mod.APPROVE_ACTION_ID, user_id=OTHER_RECIPIENT)

        assert await asyncio.wait_for(task, timeout=2) == "approved"
        # Concurrent: the second recipient was prompted although the first call never returned.
        prompted = {c.kwargs["user"] for c in client.chat_postEphemeral.await_args_list}
        assert prompted == {RECIPIENT, OTHER_RECIPIENT}

    @pytest.mark.asyncio
    async def test_click_during_a_hung_prompt_is_honoured(self, monkeypatch):
        """The prompt can reach Slack while its HTTP response hangs; a click on it still counts."""
        monkeypatch.setattr(_plugin_mod, "_PROMPT_TIMEOUT_SECONDS", 0.2, raising=False)
        a, client = self._gated()

        async def hang(**kwargs):
            await asyncio.sleep(30)

        client.chat_postEphemeral = AsyncMock(side_effect=hang)
        task = asyncio.ensure_future(a._await_send_decision("CPUB", "m", timeout=5.0))
        await _click_when_prompted(a, _plugin_mod.DENY_ACTION_ID)

        assert await asyncio.wait_for(task, timeout=2) == "denied"

    @pytest.mark.asyncio
    async def test_one_failed_prompt_still_waits_for_the_others(self):
        a, client = self._gated([RECIPIENT, OTHER_RECIPIENT])

        async def fail_first(**kwargs):
            if kwargs["user"] == RECIPIENT:
                raise RuntimeError("user_not_in_channel")
            return {"ok": True}

        client.chat_postEphemeral = AsyncMock(side_effect=fail_first)

        assert await a._await_send_decision("CPUB", "m", timeout=0.05) == "timeout"

    @pytest.mark.asyncio
    async def test_cancel_during_prompt_fan_out_propagates_and_cleans_up(self):
        a, client = self._gated()
        started = asyncio.Event()

        async def hang(**kwargs):
            started.set()
            await asyncio.sleep(30)

        client.chat_postEphemeral = AsyncMock(side_effect=hang)
        task = asyncio.ensure_future(a._await_send_decision("CPUB", "m", timeout=5.0))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert a._send_approval_events == {}
        assert not _plugin_mod._PENDING_APPROVALS


class TestSendRouting:
    @pytest.mark.asyncio
    async def test_ephemeral_channel_does_not_post_public(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock()

        result = await a.send("CPUB", "intermediate progress")

        assert result.success is True
        client.chat_postMessage.assert_not_awaited()
        client.chat_postEphemeral.assert_awaited_once()
        assert client.chat_postEphemeral.await_args.kwargs["user"] == RECIPIENT

    @pytest.mark.asyncio
    async def test_ephemeral_channel_without_recipients_drops(self):
        a = _make_adapter({"ephemeral_intermediate_in_channels": ["CPUB"]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock()

        result = await a.send("CPUB", "progress")

        assert result.success is True
        assert result.message_id is None
        client.chat_postMessage.assert_not_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_non_target_channel_falls_through_to_public(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "public message")

        assert result.success is True
        assert result.message_id == "1.2"
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_public_policy_delegates_to_upstream_send(self):
        a = _make_adapter()
        sentinel = object()
        with patch.object(SlackAdapter, "send", AsyncMock(return_value=sentinel)) as up:
            result = await a.send("COTHER", "hi", reply_to="9.9", metadata={"is_final": True})
        assert result is sentinel
        up.assert_awaited_once()
        assert up.await_args.args == ("COTHER", "hi")
        assert up.await_args.kwargs == {"reply_to": "9.9", "metadata": {"is_final": True}}

    @pytest.mark.asyncio
    async def test_ignored_channel_is_blocked_before_ephemeral_routing(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
            "ignored_channels": ["CPUB"],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()

        result = await a.send("CPUB", "progress")

        assert result.success is False
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_pending_slash_reply_keeps_upstream_slash_path(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        slash_ctx = {"response_url": "https://example.invalid/r"}
        a._pop_slash_context = MagicMock(return_value=slash_ctx)
        a._send_slash_reply = AsyncMock(return_value=MagicMock(success=True))
        a._team_clients["T1"].chat_postEphemeral = AsyncMock()

        await a.send("CPUB", "slash output")

        a._send_slash_reply.assert_awaited_once()
        assert a._send_slash_reply.await_args.args[1] is slash_ctx
        a._team_clients["T1"].chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_approve_channel_final_send_blocks_until_approved_then_posts_public(self):
        a = _make_adapter({
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve"))
            t = tg.create_task(a.send("CPUB", "draft answer", metadata={"is_final": True}))
        assert t.result().success is True
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_awaited()

    @pytest.mark.asyncio
    async def test_approve_channel_final_denied_returns_success_no_public_post(self):
        a = _make_adapter({
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_deny"))
            t = tg.create_task(a.send("CPUB", "draft answer", metadata={"is_final": True}))
        result = t.result()
        assert result.success is True
        assert result.message_id is None
        assert result.error == "user-denied"
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_approve_only_channel_intermediate_posts_public_without_prompt(self):
        """Legacy: a channel ONLY in approve_send_in_channels posts intermediates publicly."""
        a = _make_adapter({
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("CPUB", "tool progress")

        assert result.success is True
        client.chat_postEphemeral.assert_not_awaited()
        client.chat_postMessage.assert_awaited()

    @pytest.mark.asyncio
    async def test_channel_in_both_lists_intermediate_routes_ephemeral(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("CPUB", "tool progress")

        assert result.success is True
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_not_awaited()
        assert not a._send_approval_events

    @pytest.mark.asyncio
    async def test_channel_in_both_lists_approved_final_posts_public(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "approve_send_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve"))
            t = tg.create_task(a.send("CPUB", "the final answer", metadata={"is_final": True}))
        assert t.result().success is True
        client.chat_postMessage.assert_awaited()
        assert client.chat_postEphemeral.await_count == 1  # the prompt only


class TestDefaultPolicyFallThroughRouting:
    @pytest.mark.asyncio
    async def test_default_unset_unlisted_posts_public(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "hello unlisted")

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_default_public_unlisted_posts_public(self):
        a = _make_adapter({"default_channel_policy": "public", "ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "hello")

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_default_ephemeral_unlisted_posts_ephemeral(self):
        a = _make_adapter({"default_channel_policy": "ephemeral", "ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock()

        result = await a.send("COTHER", "hello")

        assert result.success is True
        assert client.chat_postEphemeral.await_args.kwargs["user"] == RECIPIENT
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_default_approval_final_send_prompts_then_posts_public(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_approve"))
            t = tg.create_task(a.send("COTHER", "draft answer", metadata={"is_final": True}))
        assert t.result().success is True
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_awaited()

    @pytest.mark.asyncio
    async def test_default_approval_final_denied_no_public(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(_click_when_prompted(a, "hermes_send_deny"))
            t = tg.create_task(a.send("COTHER", "draft answer", metadata={"is_final": True}))
        assert t.result().error == "user-denied"
        client.chat_postMessage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_default_approval_intermediate_routes_ephemeral_not_public(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "tool progress")

        assert result.success is True
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_not_awaited()
        assert not a._send_approval_events

    @pytest.mark.asyncio
    async def test_public_channels_overrides_safe_default(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "public_channels": ["COTHER"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "public override", metadata={"is_final": True})

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()


class TestOneToOneDmExemption:
    """1:1 DMs (``D`` ids) skip the approve-send flow; group DMs do not."""

    DM = "DEXAMPLE1"
    MPIM = "GEXAMPLE1"

    def test_policy_dm_is_public_under_ephemeral_with_approval_default(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": [RECIPIENT]})
        assert a._channel_policy(self.DM) == "public"
        assert a._channel_policy(self.MPIM) == "ephemeral_with_approval"
        assert a._channel_policy("COTHER") == "ephemeral_with_approval"

    def test_explicit_list_still_beats_dm_exemption(self):
        a = _make_adapter({"default_channel_policy": "public",
                           "approve_send_in_channels": [self.DM]})
        assert a._channel_policy(self.DM) == "ephemeral_with_approval"

    @pytest.mark.asyncio
    async def test_dm_final_posts_publicly_without_approval_prompt(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": [RECIPIENT]})
        a._channel_team[self.DM] = "T1"
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await asyncio.wait_for(
            a.send(self.DM, "reply", metadata={"is_final": True}), timeout=5)

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        assert client.chat_postMessage.await_args.kwargs["channel"] == self.DM
        client.chat_postEphemeral.assert_not_awaited()
        assert not a._send_approval_events

    @pytest.mark.asyncio
    async def test_user_id_resolves_to_dm_then_posts_publicly(self):
        """send() to a bare user id: ``_dm_target`` opens the DM, then the D id is exempt."""
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.conversations_open = AsyncMock(return_value={"channel": {"id": self.DM}})
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})
        a._get_client = MagicMock(return_value=client)

        result = await asyncio.wait_for(
            a.send("UEXAMPLE9", "reply", metadata={"is_final": True}), timeout=5)

        assert result.success is True
        client.conversations_open.assert_awaited_once_with(users="UEXAMPLE9")
        assert client.chat_postMessage.await_args.kwargs["channel"] == self.DM
        client.chat_postEphemeral.assert_not_awaited()
        assert not a._send_approval_events

    def test_default_ephemeral_policy_also_exempts_dm(self):
        """Pins the documented scope: no switch re-gates DMs under a non-public default."""
        a = _make_adapter({"default_channel_policy": "ephemeral",
                           "ephemeral_recipients": [RECIPIENT]})
        assert a._channel_policy(self.DM) == "public"
        assert a._channel_policy(self.MPIM) == "ephemeral"

    @pytest.mark.asyncio
    async def test_mpim_final_still_gated_and_not_posted_without_click(self):
        a = _make_adapter({"default_channel_policy": "ephemeral_with_approval",
                           "ephemeral_recipients": [RECIPIENT]})
        a._channel_team[self.MPIM] = "T1"
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        task = asyncio.ensure_future(a.send(self.MPIM, "reply", metadata={"is_final": True}))
        await _click_when_prompted(a, _plugin_mod.DENY_ACTION_ID)
        result = await asyncio.wait_for(task, timeout=5)

        assert result.error == "user-denied"
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_not_awaited()


class TestCronDeliveryBypassesPolicy:
    @pytest.mark.asyncio
    async def test_cron_posts_public_under_approval_default(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "cron summary", metadata={"is_cron": True, "is_final": True})

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()
        assert not a._send_approval_events

    @pytest.mark.asyncio
    async def test_job_id_alone_counts_as_cron(self):
        a = _make_adapter({
            "default_channel_policy": "ephemeral_with_approval",
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("COTHER", "cron summary", metadata={"job_id": "job-1", "is_final": True})

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cron_bypasses_approve_send_channel(self):
        a = _make_adapter({"approve_send_in_channels": ["CPUB"], "ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("CPUB", "cron final", metadata={"is_cron": True, "is_final": True})

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cron_bypasses_ephemeral_intermediate_channel(self):
        a = _make_adapter({
            "ephemeral_intermediate_in_channels": ["CPUB"],
            "ephemeral_recipients": [RECIPIENT],
        })
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock()
        client.chat_postMessage = AsyncMock(return_value={"ts": "1.2"})

        result = await a.send("CPUB", "cron progress", metadata={"is_cron": True})

        assert result.success is True
        client.chat_postMessage.assert_awaited()
        client.chat_postEphemeral.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_non_cron_still_gated(self):
        a = _make_adapter({"default_channel_policy": "ephemeral", "ephemeral_recipients": [RECIPIENT]})
        client = a._team_clients["T1"]
        client.chat_postEphemeral = AsyncMock(return_value={"ok": True})
        client.chat_postMessage = AsyncMock()

        result = await a.send("COTHER", "normal message")

        assert result.success is True
        client.chat_postEphemeral.assert_awaited()
        client.chat_postMessage.assert_not_awaited()


# ===========================================================================
# Plugin registration + action-handler dispatch
# ===========================================================================

class _RecordingCtx:
    def __init__(self):
        self.platforms = []
        self.actions = []

    def register_platform(self, **kwargs):
        self.platforms.append(kwargs)

    def register_slack_action_handler(self, action_id, callback):
        self.actions.append((action_id, callback))


class TestRegister:
    def test_registers_slack_with_subclass_and_upstream_kwargs(self):
        upstream, ours = _RecordingCtx(), _RecordingCtx()
        _slack_mod.register(upstream)
        _plugin_pkg.register(ours)

        assert len(ours.platforms) == 1
        got, want = dict(ours.platforms[0]), dict(upstream.platforms[0])
        assert got.pop("adapter_factory") is _plugin_mod.PublicChannelSlackAdapter
        assert want.pop("adapter_factory") is SlackAdapter
        assert got["name"] == "slack"
        assert got == want  # send targets, YAML bridge, standalone sender, card: identical

    def test_registers_both_approval_action_handlers(self):
        ctx = _RecordingCtx()
        _plugin_pkg.register(ctx)
        assert sorted(a for a, _ in ctx.actions) == ["hermes_send_approve", "hermes_send_deny"]
        assert all(callable(cb) for _, cb in ctx.actions)


class TestActionDispatch:
    @pytest.mark.asyncio
    async def test_click_routes_to_the_adapter_that_raised_the_prompt(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._team_clients["T1"].chat_postEphemeral = AsyncMock(return_value={"ok": True})

        async def click():
            for _ in range(200):
                if a._send_approval_events:
                    break
                await asyncio.sleep(0.01)
            (key,) = list(a._send_approval_events)
            await _plugin_mod.handle_send_approval_action(
                AsyncMock(), {"user": {"id": RECIPIENT}},
                {"action_id": "hermes_send_approve", "value": key})

        async with asyncio.TaskGroup() as tg:
            tg.create_task(click())
            t = tg.create_task(a._send_await_send_approval("CPUB", "msg", timeout=2.0))
        assert t.result() is True
        assert _plugin_mod._PENDING_APPROVALS == {}

    @pytest.mark.asyncio
    async def test_unknown_key_is_acked(self):
        ack = AsyncMock()
        await _plugin_mod.handle_send_approval_action(
            ack, {"user": {"id": RECIPIENT}}, {"action_id": "hermes_send_deny", "value": "nope"})
        ack.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_click_on_an_inactive_prompt_replaces_it_with_a_notice(self):
        """A prompt outlives its wait (another approver decided, it timed out, the turn was
        cancelled, the gateway restarted); a click on it must not silently do nothing."""
        webhook = MagicMock()
        webhook.send = AsyncMock()
        ack = AsyncMock()
        with patch.object(_plugin_mod, "_webhook_client", return_value=webhook) as factory:
            await _plugin_mod.handle_send_approval_action(
                ack, {"user": {"id": RECIPIENT}, "response_url": "https://example.invalid/r"},
                {"action_id": "hermes_send_approve", "value": "send-approval:CPUB:gone"})

        ack.assert_awaited_once()
        factory.assert_called_once_with("https://example.invalid/r")
        kwargs = webhook.send.await_args.kwargs
        assert kwargs["replace_original"] is True
        assert "no longer active" in kwargs["text"].lower()

    @pytest.mark.asyncio
    async def test_inactive_prompt_notice_failure_is_swallowed(self):
        webhook = MagicMock()
        webhook.send = AsyncMock(side_effect=RuntimeError("response_url expired"))
        ack = AsyncMock()
        with patch.object(_plugin_mod, "_webhook_client", return_value=webhook):
            await _plugin_mod.handle_send_approval_action(
                ack, {"user": {"id": RECIPIENT}, "response_url": "https://example.invalid/r"},
                {"action_id": "hermes_send_deny", "value": "gone"})
        ack.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prompt_is_replaced_via_response_url(self):
        a = _make_adapter({"ephemeral_recipients": [RECIPIENT]})
        a._send_approval_events["k1"] = asyncio.Event()
        _plugin_mod._PENDING_APPROVALS["k1"] = a
        webhook = MagicMock()
        webhook.send = AsyncMock()
        try:
            with patch.object(_plugin_mod, "_webhook_client", return_value=webhook) as factory:
                await _plugin_mod.handle_send_approval_action(
                    AsyncMock(),
                    {"user": {"id": RECIPIENT, "name": "approver"},
                     "response_url": "https://example.invalid/r", "message": {"blocks": []}},
                    {"action_id": "hermes_send_approve", "value": "k1"})
        finally:
            _plugin_mod._PENDING_APPROVALS.pop("k1", None)
        factory.assert_called_once_with("https://example.invalid/r")
        assert webhook.send.await_args.kwargs["replace_original"] is True
        assert a._send_approval_results["k1"] is True
