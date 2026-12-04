"""The canonical turn-final send carries ``is_final: True`` next to ``notify``.

Adapters that gate a send by intermediate-vs-final (for example an approval
step that should fire only on the user-visible answer, not on every tool
progress line or streaming preview) read ``metadata["is_final"]``. Typing,
tool-progress and streaming-preview metadata stay unmarked.
"""
import asyncio

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource, build_session_key


class _Adapter(BasePlatformAdapter):
    def __init__(self):
        super().__init__(PlatformConfig(enabled=True, token="fake-token"), Platform.TELEGRAM)
        self.sent = []
        self.typing = []

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        return True

    async def disconnect(self) -> None:
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None) -> SendResult:
        self.sent.append(metadata)
        return SendResult(success=True, message_id="1")

    async def send_typing(self, chat_id: str, metadata=None) -> None:
        self.typing.append(metadata)

    async def get_chat_info(self, chat_id: str):
        return {"id": chat_id}


@pytest.mark.asyncio
async def test_turn_final_reply_is_marked_final_and_typing_is_not():
    adapter = _Adapter()
    typing_metadata = []

    async def hold_typing(_chat_id, interval=2.0, metadata=None):
        typing_metadata.append(metadata)
        await asyncio.Event().wait()

    adapter.set_message_handler(lambda _event: asyncio.sleep(0, result="the answer"))
    adapter._keep_typing = hold_typing
    event = MessageEvent(
        text="hello",
        source=SessionSource(platform=Platform.TELEGRAM, chat_id="-1001", chat_type="group", thread_id="42"),
        message_id="1",
    )

    await adapter._process_message_background(event, build_session_key(event.source))

    assert adapter.sent == [{"thread_id": "42", "notify": True, "is_final": True}]
    assert typing_metadata == [{"thread_id": "42"}]


def test_streaming_preview_and_tool_progress_metadata_are_not_final():
    from gateway.run import _interim_metadata, _non_conversational_metadata
    from gateway.stream_consumer import GatewayStreamConsumer

    consumer = GatewayStreamConsumer(object(), "chat-1", metadata={"thread_id": "42"})

    assert "is_final" not in (consumer._metadata_for_send(expect_edits=True) or {})
    assert "is_final" not in (consumer._metadata_for_send() or {})
    assert "is_final" not in _interim_metadata({"thread_id": "42"})
    assert "is_final" not in (_non_conversational_metadata({"thread_id": "42"}, platform="discord") or {})
