"""Every send that delivers a turn's last user-visible reply carries ``is_final: True``.

Beyond the canonical ``BasePlatformAdapter`` final (``test_final_send_is_final_metadata.py``):
the streaming consumer's turn-final sends, the queued-lane final, the relay/ingress
``deliver_response`` final, the gateway's auto voice reply, a recovered final redelivered from
the delivery ledger, and the reply of a CLI→platform handoff turn. Streaming previews, tool-
boundary preamble finalizes, interim commentary and command replies stay unmarked.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import Platform
from gateway.platforms.base import SendResult
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource
from gateway.stream_consumer import GatewayStreamConsumer, StreamConsumerConfig

LONG = "A complete answer that is long enough to open a message on its own."


def _stream_adapter():
    adapter = MagicMock()
    adapter.MAX_MESSAGE_LENGTH = 4096
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="m-1"))
    adapter.edit_message = AsyncMock(return_value=SendResult(success=True, message_id="m-1"))
    adapter.delete_message = AsyncMock(return_value=True)
    return adapter


def _consumer(adapter):
    return GatewayStreamConsumer(adapter, "chat-1", StreamConsumerConfig(cursor=""), metadata={"thread_id": "77"})


def _sent_metadata(adapter):
    return [call.kwargs.get("metadata") or {} for call in adapter.send.await_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("finalize, is_turn_final, expected", [
    (True, True, True),     # a short turn whose answer is the first and only send
    (True, False, False),   # a tool-boundary preamble finalize
    (False, True, False),   # a streaming preview
])
async def test_stream_first_send_is_final_only_for_the_turn_final(finalize, is_turn_final, expected):
    adapter = _stream_adapter()

    await _consumer(adapter)._send_or_edit(LONG, finalize=finalize, is_turn_final=is_turn_final)

    assert [m.get("is_final", False) for m in _sent_metadata(adapter)] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("is_turn_final", [True, False])
async def test_stream_fresh_final_is_final_only_for_the_turn_final(is_turn_final):
    adapter = _stream_adapter()

    await _consumer(adapter)._try_fresh_final(LONG, is_turn_final=is_turn_final)

    assert [m.get("is_final", False) for m in _sent_metadata(adapter)] == [is_turn_final]


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [True, False])
async def test_stream_split_chunk_is_final_only_on_the_done_tick(final):
    adapter = _stream_adapter()

    await _consumer(adapter)._send_new_chunk(LONG, None, final=final)

    assert [m.get("is_final", False) for m in _sent_metadata(adapter)] == [final]


@pytest.mark.asyncio
async def test_stream_fallback_final_is_final_and_commentary_is_not():
    adapter = _stream_adapter()
    consumer = _consumer(adapter)

    await consumer._send_fallback_final(LONG)
    await consumer._send_commentary("Looking that up now.")

    assert [m.get("is_final", False) for m in _sent_metadata(adapter)] == [True, False]


def _source():
    return SessionSource(platform=Platform.TELEGRAM, chat_id="-1001", chat_type="group", thread_id="42")


@pytest.mark.asyncio
async def test_session_ingress_deliver_response_is_final():
    from gateway.session_ingress import deliver_response
    from tests.gateway.test_final_send_is_final_metadata import _Adapter

    adapter = _Adapter()
    event = MessageEvent(text="hello", source=_source(), message_id="1")

    await deliver_response(adapter, event, "agent:main:telegram:group:-1001:42", "the answer")

    assert adapter.sent and all(m.get("is_final") is True for m in adapter.sent)


@pytest.mark.asyncio
async def test_queued_lane_plain_send_is_final():
    from gateway.run import GatewayRunner

    adapter = MagicMock()
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="m-1"))

    await GatewayRunner._send_queued_final_text(
        SimpleNamespace(), adapter, _source(), "the answer", {"thread_id": "42"}, None, None)

    assert adapter.send.await_args.kwargs["metadata"]["is_final"] is True


@pytest.mark.asyncio
async def test_auto_voice_reply_is_final():
    from gateway.run import GatewayRunner

    adapter = MagicMock(spec=["send_voice"])
    adapter.send_voice = AsyncMock(return_value=SendResult(success=True, message_id="v-1"))
    runner = SimpleNamespace(
        _delivery_adapter_for=lambda _source: adapter,
        _voice_call_guild_for=lambda _event, _source, _adapter: None,
        _reply_anchor_for_event=lambda _event: None,
        _thread_metadata_for_source=lambda _source, _anchor: {"thread_id": "42"},
    )
    event = MessageEvent(text="hello", source=_source(), message_id="1")

    await GatewayRunner._deliver_voice_reply(runner, event, ["/tmp/reply.ogg"])

    assert adapter.send_voice.await_args.kwargs["metadata"] == {"thread_id": "42", "notify": True, "is_final": True}


@pytest.mark.asyncio
async def test_ledger_redelivered_final_is_final(monkeypatch):
    import gateway.delivery_ledger as dl
    from gateway.run import GatewayRunner

    monkeypatch.setattr(dl, "mark_delivered", lambda *_a, **_k: None)
    monkeypatch.setattr(dl, "mark_failed", lambda *_a, **_k: None)
    adapter = MagicMock()
    adapter.send = AsyncMock(return_value=SendResult(success=True, message_id="m-1"))

    async def obligation_adapter(_row):
        return adapter

    runner = SimpleNamespace(_obligation_adapter=obligation_adapter,
                             _arm_flood_timers_for_waiting_rows=AsyncMock())
    rows = [
        {"obligation_id": "ob-1", "chat_id": "-1001", "thread_id": "42", "content": "the answer",
         "platform": "telegram", "attempts": 1},
        {"obligation_id": "ob-2", "chat_id": "-1002", "thread_id": None, "content": "another answer",
         "platform": "telegram", "attempts": 1},
    ]

    await GatewayRunner._redeliver_claimed_obligations(runner, rows)

    assert [c.kwargs["metadata"] for c in adapter.send.await_args_list] == [
        {"thread_id": "42", "is_final": True}, {"is_final": True}]


@pytest.mark.asyncio
async def test_handoff_turn_reply_is_final():
    from gateway.run import GatewayRunner

    send = AsyncMock(return_value=SendResult(success=True, message_id="m-1"))
    dest = SimpleNamespace(
        source=_source(), platform=Platform.TELEGRAM, platform_name="telegram",
        home=SimpleNamespace(chat_id="-1001"), effective_thread_id="42",
        transport=SimpleNamespace(send=send))

    async def _async(*_a, **_k):
        return None

    runner = SimpleNamespace(
        _handoff_source_session_id=AsyncMock(return_value="cli-session-0001"),
        _handoff_resolve_destination=AsyncMock(return_value=dest),
        _handoff_session_key=lambda _dest, _profile: "agent:main:telegram:group:-1001:42",
        _handoff_repoint_with_topic_binding=_async,
        _evict_cached_agent=lambda _key: None,
        _release_running_agent_state=lambda _key: None,
        _handle_message=AsyncMock(return_value="working here now"),
    )

    await GatewayRunner._process_handoff(runner, {"title": "cli work"})

    assert send.await_args.args[3] == {"thread_id": "42", "is_final": True}


@pytest.mark.asyncio
async def test_queued_lane_attachments_are_final():
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner._deliver_media_from_response = AsyncMock(return_value=False)

    await GatewayRunner._deliver_queued_first_response(
        runner, "the answer", source=_source(), adapter=MagicMock(), metadata={"thread_id": "42"},
        text_already_delivered=True, deliver_media=True)

    assert runner._deliver_media_from_response.await_args.kwargs["thread_metadata"] == {
        "thread_id": "42", "is_final": True}


@pytest.mark.asyncio
async def test_streamed_turn_attachments_are_final(tmp_path, monkeypatch):
    from gateway.platforms import base as platforms_base
    from tests.gateway.test_streamed_media_notify_metadata import _streamed_completion_seam, _VoiceCaptureAdapter

    voice = tmp_path / "note.ogg"
    voice.write_bytes(b"ogg")
    monkeypatch.setattr(platforms_base, "MEDIA_DELIVERY_SAFE_ROOTS", (tmp_path,))
    adapter = _VoiceCaptureAdapter()

    await _streamed_completion_seam(adapter, f"here you go\n\nMEDIA: {voice} [[audio_as_voice]]")

    assert (adapter.voices[0]["metadata"] or {}).get("is_final") is True
