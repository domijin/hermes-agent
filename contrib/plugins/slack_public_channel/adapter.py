"""Slack adapter subclass adding public-channel UX on top of upstream ``SlackAdapter``.

Per channel, ``send()`` resolves a policy and routes accordingly:

* ``public`` - upstream behaviour (``super().send``).
* ``ephemeral`` - ``chat.postEphemeral`` to each configured recipient; other members see
  nothing. With no recipients the message is dropped, never posted publicly.
* ``ephemeral_with_approval`` - intermediate sends go ephemeral; the turn-final send
  (``metadata["is_final"]``) first shows the recipients an ephemeral Approve/Deny prompt and is
  posted publicly only on Approve.

Config (``platforms.slack.extra`` or the matching ``SLACK_*`` env var; YAML list or CSV):
``ephemeral_intermediate_in_channels``, ``ephemeral_recipients``, ``approve_send_in_channels``,
``public_channels``, ``default_channel_policy``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from typing import Any, Optional

from gateway.platforms.base import SendResult
from plugins.platforms.slack.adapter import SlackAdapter

logger = logging.getLogger(__name__)

APPROVE_ACTION_ID = "hermes_send_approve"
DENY_ACTION_ID = "hermes_send_deny"
_VALID_CHANNEL_POLICIES = ("public", "ephemeral", "ephemeral_with_approval")
_PREVIEW_LIMIT = 2900  # a section block's text caps at 3000 chars
_APPROVAL_TIMEOUT_SECONDS = 600.0
_NOTICE_TIMEOUT_SECONDS = 10.0  # the timeout notice runs inline in send(); never let it hang
# The prompt fan-out runs before the approval wait starts; slack-sdk's own limit is 30 s per
# attempt (plus one retry on a connection error), so bound the whole fan-out tighter.
_PROMPT_TIMEOUT_SECONDS = 10.0
_INACTIVE_PROMPT_TEXT = (
    ":hourglass: This approval request is no longer active (already decided, timed out or "
    "cancelled); the click changed nothing.")

# approval_key -> adapter awaiting that prompt. Plugin action handlers are module-level
# callbacks wired into every SlackAdapter's AsyncApp (they receive no adapter), so a click is
# routed back to the adapter instance that raised the prompt through this map.
_PENDING_APPROVALS: dict[str, PublicChannelSlackAdapter] = {}


def _id_set(raw: Any) -> set:
    return set(_id_list(raw))


def _id_list(raw: Any) -> list:
    if isinstance(raw, (list, tuple, set)):
        return [str(p).strip() for p in raw if str(p).strip()]
    s = str(raw).strip() if raw is not None else ""
    return [p.strip() for p in s.split(",") if p.strip()] if s else []


def _webhook_client(url: str) -> Any:
    from slack_sdk.webhook.async_client import AsyncWebhookClient
    return AsyncWebhookClient(url)


class PublicChannelSlackAdapter(SlackAdapter):
    """``SlackAdapter`` with ephemeral intermediates and approve-before-post finals."""

    _VALID_CHANNEL_POLICIES = _VALID_CHANNEL_POLICIES

    def __init__(self, config):
        super().__init__(config)
        # Per-prompt Event + result keyed by approval_key; popped on resolution.
        self._send_approval_events: dict[str, asyncio.Event] = {}
        self._send_approval_results: dict[str, bool] = {}
        # How long a final send waits for an Approve/Deny click before giving up.
        self._approval_timeout_s = _APPROVAL_TIMEOUT_SECONDS

    # ------------------------------------------------------------------ config readers

    def _extra_or_env(self, key: str, env: str) -> Any:
        extra = self.config.extra if isinstance(self.config.extra, dict) else {}
        raw = extra.get(key)
        return os.getenv(env, "") if raw is None else raw

    def _slack_ephemeral_intermediate_in_channels(self) -> set:
        """Channels whose sends go ephemerally to ``ephemeral_recipients``."""
        return _id_set(self._extra_or_env(
            "ephemeral_intermediate_in_channels", "SLACK_EPHEMERAL_INTERMEDIATE_IN_CHANNELS"))

    def _slack_ephemeral_recipients(self) -> list:
        """User ids that receive ephemeral output and may approve sends (order kept)."""
        return _id_list(self._extra_or_env("ephemeral_recipients", "SLACK_EPHEMERAL_RECIPIENTS"))

    def _slack_approve_send_in_channels(self) -> set:
        """Channels whose turn-final send waits for an Approve click."""
        return _id_set(self._extra_or_env("approve_send_in_channels", "SLACK_APPROVE_SEND_IN_CHANNELS"))

    def _slack_public_channels(self) -> set:
        """Channels that opt out of a non-public ``default_channel_policy``."""
        return _id_set(self._extra_or_env("public_channels", "SLACK_PUBLIC_CHANNELS"))

    def _slack_default_channel_policy(self) -> str:
        """Policy for channels in none of the lists. Unset or invalid -> ``public``."""
        raw = self._extra_or_env("default_channel_policy", "SLACK_DEFAULT_CHANNEL_POLICY")
        policy = str(raw).strip().lower() if raw is not None else ""
        if policy in _VALID_CHANNEL_POLICIES:
            return policy
        if policy:
            logger.warning(
                "[Slack] invalid default_channel_policy %r; falling back to 'public' (legal: %s)",
                policy, ", ".join(_VALID_CHANNEL_POLICIES))
        return "public"

    def _channel_policy(self, chat_id: str) -> str:
        """First match wins: approve_send > ephemeral_intermediate > public_channels > 1:1 DM
        (``D`` id, always public) > default.

        Lists match regardless of ``is_final``; ``send()`` couples the approval gate to the
        turn-final send."""
        if chat_id in self._slack_approve_send_in_channels():
            return "ephemeral_with_approval"
        if chat_id in self._slack_ephemeral_intermediate_in_channels():
            return "ephemeral"
        if chat_id in self._slack_public_channels():
            return "public"
        # 1:1 DMs: the user opened the chat with the bot, so the reply is private by
        # construction and there is nobody to protect with an approval prompt. Explicit
        # lists above still win. send() has no channel_type, so use Slack's id prefix:
        # ``D`` = 1:1 IM; group DMs are ``G``/``C`` and stay gated by the default policy.
        if str(chat_id).startswith("D"):
            return "public"
        return self._slack_default_channel_policy()

    # ------------------------------------------------------------------ send routing

    async def send(
        self, chat_id: str, content: str, reply_to: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None) -> SendResult:
        md = metadata or {}
        # Cron deliveries always post publicly: nobody is at the keyboard to approve them.
        # Live cron sends are marked by the cron ``job_id`` (the only place upstream sets it on a send);
        # ``is_cron`` is a legacy alias still read for one transition release.
        if md.get("is_cron") or md.get("job_id"):
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)

        # Same prologue as upstream send(): ignored/disconnected checks, user id -> DM
        # conversation, and a pending slash reply keeps its own (ephemeral) path.
        blocked = self._outbound_blocked(chat_id, "outbound generic send to")
        if blocked:
            return blocked
        chat_id = await self._dm_target(chat_id, metadata)
        slash_ctx = self._pop_slash_context(chat_id, self._metadata_team_id(metadata))
        if slash_ctx:
            return await self._send_slash_reply(chat_id, slash_ctx, content, metadata)

        policy = self._channel_policy(chat_id)
        if policy == "public":
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        if policy == "ephemeral":
            return await self._send_ephemeral_to_recipients(chat_id, content, metadata)
        # ephemeral_with_approval
        if md.get("is_final"):
            decision = await self._await_send_decision(chat_id, content, metadata)
            if decision == "timeout":
                # Nobody decided and nothing was posted. Terminal like Deny (success=True, so the
                # delivery ledger does not re-prompt the approver), but not silent: the result
                # carries its own error and the recipients get a notice.
                await self._notify_approval_timeout(chat_id, metadata)
                return SendResult(success=True, message_id=None, error="approval-timeout")
            if decision == "prompt-failed":
                # No recipient got the prompt, so nobody can approve. Terminal like no-recipients,
                # and no notice: it would take the same chat.postEphemeral path that just failed.
                return SendResult(success=True, message_id=None, error="approval-prompt-failed")
            if decision != "approved":
                # Deny is a human decision and no-recipients is a config error a retry cannot
                # fix: both stay terminal.
                return SendResult(success=True, message_id=None, error="user-denied")
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        # Intermediate: ephemeral, except the legacy approve-only channel (in
        # approve_send_in_channels but not in the ephemeral list), which posts publicly.
        if (chat_id in self._slack_approve_send_in_channels()
                and chat_id not in self._slack_ephemeral_intermediate_in_channels()):
            return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        return await self._send_ephemeral_to_recipients(chat_id, content, metadata)

    async def _send_ephemeral_to_recipients(
        self, chat_id: str, content: str, metadata: Optional[dict[str, Any]] = None,
    ) -> SendResult:
        """``chat.postEphemeral`` each chunk to every recipient; drop when there are none."""
        recipients = self._slack_ephemeral_recipients()
        if not recipients:
            logger.warning(
                "[Slack] %s routes ephemerally but ephemeral_recipients is empty; message "
                "dropped (never falls back to a public post).", chat_id)
            return SendResult(success=True, message_id=None, error="no-recipients-configured")

        chunks = self.truncate_message(self.format_message(content), self.MAX_MESSAGE_LENGTH)
        thread_ts = self._resolve_thread_ts(None, metadata)
        for chunk in chunks:
            for user_id in recipients:
                kwargs: dict[str, Any] = {"channel": chat_id, "user": user_id, "text": chunk}
                if thread_ts:
                    kwargs["thread_ts"] = thread_ts
                try:
                    await self._client_for(chat_id, metadata).chat_postEphemeral(**kwargs)
                except Exception as e:
                    logger.warning(
                        "[Slack] chat_postEphemeral failed for %s in %s: %s", user_id, chat_id, e)
        return SendResult(success=True, message_id=None)

    # ------------------------------------------------------------------ approval gate

    async def _send_await_send_approval(
        self, chat_id: str, content: str, metadata: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> bool:
        """Bool view of ``_await_send_decision``: True only on Approve."""
        return await self._await_send_decision(chat_id, content, metadata, timeout) == "approved"

    async def _await_send_decision(
        self, chat_id: str, content: str, metadata: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Show recipients an ephemeral Approve/Deny prompt and wait for a click.

        Returns ``"approved"``, ``"denied"``, ``"timeout"`` (nobody clicked in time),
        ``"no-recipients"`` (nobody could be asked) or ``"prompt-failed"`` (no prompt reached
        anyone, so the wait is skipped)."""
        if timeout is None:
            timeout = self._approval_timeout_s
        recipients = self._slack_ephemeral_recipients()
        if not recipients:
            logger.warning(
                "[Slack] %s needs send approval but ephemeral_recipients is empty; denying.",
                chat_id)
            return "no-recipients"

        preview = content if len(content) <= _PREVIEW_LIMIT else content[:_PREVIEW_LIMIT] + "..."
        thread_ts = self._resolve_thread_ts(None, metadata)
        approval_key = f"send-approval:{chat_id}:{uuid.uuid4().hex}"
        event = asyncio.Event()
        self._send_approval_events[approval_key] = event
        _PENDING_APPROVALS[approval_key] = self

        def _button(label: str, style: str, action_id: str) -> dict[str, Any]:
            return {"type": "button", "text": {"type": "plain_text", "text": label},
                    "style": style, "action_id": action_id, "value": approval_key}

        post_kwargs: dict[str, Any] = {
            "channel": chat_id,
            "text": "Approve public post?",
            "blocks": [
                {"type": "section", "text": {
                    "type": "mrkdwn",
                    "text": f":eyes: *Approve public post to <#{chat_id}>?*\n```{preview}```"}},
                {"type": "actions", "elements": [
                    _button("Approve", "primary", APPROVE_ACTION_ID),
                    _button("Deny", "danger", DENY_ACTION_ID)]},
            ],
        }
        if thread_ts:
            post_kwargs["thread_ts"] = thread_ts

        landed: list[str] = []

        async def _prompt(user_id: str) -> None:
            try:
                await self._client_for(chat_id, metadata).chat_postEphemeral(
                    user=user_id, **post_kwargs)
                landed.append(user_id)
            except Exception as e:
                logger.warning("[Slack] approval prompt failed for %s: %s", user_id, e)

        try:
            try:
                async with asyncio.timeout(_PROMPT_TIMEOUT_SECONDS):
                    await asyncio.gather(*(_prompt(u) for u in recipients))
            except TimeoutError:
                logger.warning(
                    "[Slack] approval prompt for %s still pending after %.0fs for %d of %d "
                    "recipient(s); not waiting for them.", chat_id, _PROMPT_TIMEOUT_SECONDS,
                    len(recipients) - len(landed), len(recipients))
            if not landed and not event.is_set():
                logger.warning(
                    "[Slack] no approval prompt reached anyone for %s; not posting.", chat_id)
                return "prompt-failed"
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return "approved" if self._send_approval_results.get(approval_key, False) else "denied"
        except TimeoutError:
            if event.is_set():
                # A click landed in the same loop tick as the deadline; honour the click.
                return "approved" if self._send_approval_results.get(approval_key, False) else "denied"
            logger.warning(
                "[Slack] send approval timed out after %.0fs for %s; not posting.", timeout, chat_id)
            return "timeout"
        finally:
            self._send_approval_events.pop(approval_key, None)
            self._send_approval_results.pop(approval_key, None)
            _PENDING_APPROVALS.pop(approval_key, None)

    async def _notify_approval_timeout(
        self, chat_id: str, metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        """Best-effort ephemeral notice that a reply timed out unapproved and was not posted.

        Runs inline in ``send()``, so the whole fan-out is bounded by ``_NOTICE_TIMEOUT_SECONDS``;
        a slow or failing Slack call is logged and swallowed."""
        thread_ts = self._resolve_thread_ts(None, metadata)
        text = (f":hourglass: Approval for <#{chat_id}> timed out; the reply was not posted. "
                "The Approve/Deny buttons above no longer work.")

        async def _one(user_id: str) -> None:
            kwargs: dict[str, Any] = {"channel": chat_id, "user": user_id, "text": text}
            if thread_ts:
                kwargs["thread_ts"] = thread_ts
            try:
                await self._client_for(chat_id, metadata).chat_postEphemeral(**kwargs)
            except Exception as e:
                logger.warning("[Slack] approval-timeout notice failed for %s: %s", user_id, e)

        try:
            async with asyncio.timeout(_NOTICE_TIMEOUT_SECONDS):
                await asyncio.gather(*(_one(u) for u in self._slack_ephemeral_recipients()))
        except TimeoutError:
            logger.warning("[Slack] approval-timeout notice for %s timed out; skipped.", chat_id)

    async def _handle_send_approval_action(self, ack, body, action, respond=None) -> None:
        """Resolve the prompt named by the button's ``value``, then replace the prompt with
        the decision (``respond`` posts to the action's ``response_url``; ephemerals cannot be
        edited with ``chat.update``)."""
        await ack()
        approval_key = (action or {}).get("value", "")
        event = self._send_approval_events.get(approval_key) if approval_key else None
        if event is None:
            return  # expired or already resolved
        user = (body or {}).get("user") or {}
        user_id = user.get("id", "")
        user_name = user.get("name") or user_id or "unknown"
        # Defence in depth: ephemeral visibility already limits who sees the buttons.
        allowed = set(self._slack_ephemeral_recipients())
        if allowed and user_id not in allowed:
            logger.warning("[Slack] unauthorized send-approval click by %s; ignoring.", user_id)
            return
        approved = action.get("action_id", "") == APPROVE_ACTION_ID
        self._send_approval_results[approval_key] = approved
        event.set()

        if respond is None:
            return
        decision = (f"✅ Approved by {user_name}; posting publicly." if approved
                    else f"❌ Denied by {user_name}; no public post.")
        original_text = ""
        for block in ((body or {}).get("message") or {}).get("blocks") or []:
            if isinstance(block, dict) and block.get("type") == "section":
                txt = block.get("text")
                original_text = txt.get("text", "") if isinstance(txt, dict) else ""
                break
        try:
            await respond(
                replace_original=True,
                text=decision,
                blocks=[
                    {"type": "section", "text": {"type": "mrkdwn", "text": original_text or decision}},
                    {"type": "context", "elements": [{"type": "mrkdwn", "text": decision}]},
                ],
            )
        except Exception as e:
            logger.warning("[Slack] failed to update send-approval prompt: %s", e)


async def handle_send_approval_action(ack, body, action) -> None:
    """``ctx.register_slack_action_handler`` callback for both approval buttons.

    Upstream calls plugin handlers as ``cb(ack, body, action)`` with no adapter and no
    ``respond``, so this finds the adapter through ``_PENDING_APPROVALS`` and replaces the
    prompt through the action's ``response_url``."""
    adapter = _PENDING_APPROVALS.get((action or {}).get("value", ""))
    response_url = (body or {}).get("response_url")
    if adapter is None:
        await ack()
        if response_url:
            # The prompt outlived its wait (another approver decided, it timed out, the turn was
            # cancelled, or the gateway restarted): replace the dead buttons so a click is not silent.
            try:
                await _webhook_client(response_url).send(
                    replace_original=True, text=_INACTIVE_PROMPT_TEXT)
            except Exception as e:
                logger.warning("[Slack] failed to update an inactive send-approval prompt: %s", e)
        return
    respond = None
    if response_url:
        async def respond(**kwargs):
            await _webhook_client(response_url).send(**kwargs)
    await adapter._handle_send_approval_action(ack, body, action, respond=respond)
