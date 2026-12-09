"""BlueBubbles card lanes: replies owned by machine consumers on the same iMessage thread.

Two machine consumers share the operator's thread with the LLM gateway: an approval cockpit
(cards prefixed ``[cockpit]``, replies ``a 1234`` / ``e: text`` / ``why``) and a dispatch inbox
(cards prefixed ``[dispatch-card] 📟``, replies ``x d12``). With ``BLUEBUBBLES_CARD_LANES`` on,
the gateway leaves those replies to their consumers: a reply in a card grammar, or a
swipe-reply (``threadOriginatorGuid``) to any of our own dispatch rows (``[dispatch-card] 📟 …``:
numbered cards, "no card" hints, canary rows; the dispatch side answers every swipe onto them).
Everything else still reaches the agent, including a swipe-reply to the gateway's own answer or
to a cockpit card (the cockpit claims by grammar only).
"""
import asyncio
import json

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.event import MessageEvent
from gateway.session import SessionSource

DM_CHAT = "any;-;+15550001111"
SENDER = "+15550001111"


def _make_adapter(monkeypatch, lanes=True, **extra):
    monkeypatch.setenv("BLUEBUBBLES_SERVER_URL", "http://localhost:1234")
    monkeypatch.setenv("BLUEBUBBLES_PASSWORD", "secret")
    if lanes is not None:
        monkeypatch.setenv("BLUEBUBBLES_CARD_LANES", "1" if lanes else "0")
    else:
        monkeypatch.delenv("BLUEBUBBLES_CARD_LANES", raising=False)
    from plugins.platforms.bluebubbles.adapter import BlueBubblesAdapter

    adapter = BlueBubblesAdapter(PlatformConfig(
        enabled=True,
        extra={"server_url": "http://localhost:1234", "password": "secret",
               "send_read_receipts": False, **extra},
    ))
    adapter.set_authorization_check(lambda *args, **kwargs: True)
    return adapter


class _Req:
    def __init__(self, payload, password="secret"):
        self.query = {"password": password}
        self.headers = {}
        self._body = json.dumps(payload).encode("utf-8")

    async def read(self):
        return self._body


_GUIDS = iter(range(1, 10_000))


def _event(text, chat=DM_CHAT, **record):
    data = {"text": text, "handle": {"address": SENDER}, "isFromMe": False,
            "chats": [{"guid": chat}], "guid": f"msg-{next(_GUIDS):04d}", **record}
    return {"type": "new-message", "data": data}


def _capture(monkeypatch, adapter):
    handled = []

    async def fake_handle_message(event):
        handled.append(event)

    monkeypatch.setattr(adapter, "handle_message", fake_handle_message)
    return handled


def _messages(monkeypatch, adapter, store):
    """Serve ``GET /api/v1/message/<guid>`` from *store*; record each lookup."""
    lookups = []

    async def fake_api_get(path):
        lookups.append(path)
        guid = path.split("/api/v1/message/", 1)[1].split("?", 1)[0]
        if guid not in store:
            raise RuntimeError("404 not found")
        return {"status": 200, "data": store[guid]}

    adapter.client = object()  # connected; the fake replaces every REST call
    monkeypatch.setattr(adapter, "_api_get", fake_api_get)
    return lookups


async def _post(adapter, payload):
    response = await adapter._handle_webhook(_Req(payload))
    await asyncio.sleep(0)
    return response


# --- Rule 2: the whole text is a card grammar ---

@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "x d999999 new", "x d12", "a d3", "N d1 later", "S D42", "e d7 fix the date",
    "a", "a 1234", "n 1234", "l", "e: shorter please", "e 1234: shorter please", "why", "why 1234",
    "  a 1234  ",
    "dismiss 1234", "retry", "revise 1234: warmer", "cockpit help", "help cockpit",
])
async def test_card_grammar_is_left_to_its_consumer(monkeypatch, text):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    response = await _post(adapter, _event(text))

    assert response.status == 200
    assert handled == []
    assert adapter._pending_receipt_ack == set()  # no 👌 owed for a reply we never answer


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "a quick note about dinner", "no worries", "dismiss this", "x marks the spot", "A 1234",
    "why not?", "a 12345", "xd12", "d12", "e:no space", "lol", "/help",
])
async def test_ordinary_chat_still_reaches_the_agent(monkeypatch, text):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event(text))

    assert [e.text for e in handled] == [text]


# --- Rule 1: a swipe-reply to one of our card messages ---

CARDS = {
    "card-cockpit": {"guid": "card-cockpit", "isFromMe": True,
                     "text": "[cockpit] 1234 WhatsApp draft to a contact: see you at 7?"},
    "card-dispatch": {"guid": "card-dispatch", "isFromMe": True,
                      "text": "[dispatch-card] 📟 d12 rotate the staging token?"},
    "gateway-answer": {"guid": "gateway-answer", "isFromMe": True,
                       "text": "👌 Here is the forecast for tomorrow."},
    "operator-msg": {"guid": "operator-msg", "isFromMe": False,
                     "text": "[cockpit] pasted by hand"},
    "other-label": {"guid": "other-label", "isFromMe": True,
                    "text": "[dispatch-card] canary only"},
    "no-card": {"guid": "no-card", "isFromMe": True,
                "text": "[dispatch-card] 📟 no card d999999. Cards are numbered as sent."},
    "canary": {"guid": "canary", "isFromMe": True,
               "text": "[dispatch-card] 📟 canary 0a1b2c3d"},
    "card-dispatch-big": {"guid": "card-dispatch-big", "isFromMe": True,
                          "text": "[dispatch-card] 📟 d123456789: approve the rollout?"},
    "not-a-number": {"guid": "not-a-number", "isFromMe": True,
                     "text": "[dispatch-card] 📟 dx12 malformed"},
    "format-hint": {"guid": "format-hint", "isFromMe": True,
                    "text": "[dispatch-card] 📟 `x` takes no text; nothing done."},
    "pasted-dispatch": {"guid": "pasted-dispatch", "isFromMe": False,
                        "text": "[dispatch-card] 📟 d12 pasted by hand"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("originator", [
    "card-dispatch", "card-dispatch-big",
    # one owner per sender: every 📟 row comes from the dispatch side, which answers any swipe onto it
    "no-card", "canary", "not-a-number", "format-hint",
])
async def test_swipe_reply_to_a_card_is_left_to_its_consumer(monkeypatch, originator):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)
    lookups = _messages(monkeypatch, adapter, CARDS)

    await _post(adapter, _event("sounds good, ship it", threadOriginatorGuid=originator))

    assert handled == []
    assert lookups == [f"/api/v1/message/{originator}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("originator", [
    "gateway-answer", "operator-msg", "other-label", "pasted-dispatch",
    "card-cockpit",  # the cockpit never claims by thread: free text swiped onto its card is ours
])
async def test_swipe_reply_to_anything_else_still_reaches_the_agent(monkeypatch, originator):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)
    _messages(monkeypatch, adapter, CARDS)

    await _post(adapter, _event("tell me more", threadOriginatorGuid=originator))

    assert [(e.text, e.reply_to_message_id) for e in handled] == [("tell me more", originator)]


@pytest.mark.asyncio
async def test_unresolvable_originator_fails_open(monkeypatch):
    """A lookup error never silences the operator: the reply reaches the agent."""
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)
    _messages(monkeypatch, adapter, {})

    await _post(adapter, _event("hello?", threadOriginatorGuid="gone"))

    assert [e.text for e in handled] == ["hello?"]


@pytest.mark.asyncio
async def test_card_lookup_is_cached_per_originator(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    _capture(monkeypatch, adapter)
    lookups = _messages(monkeypatch, adapter, CARDS)

    await _post(adapter, _event("first", threadOriginatorGuid="card-dispatch"))
    await _post(adapter, _event("second", threadOriginatorGuid="card-dispatch"))

    assert lookups == ["/api/v1/message/card-dispatch"]


@pytest.mark.asyncio
async def test_plain_message_makes_no_lookup(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)
    lookups = _messages(monkeypatch, adapter, CARDS)

    await _post(adapter, _event("what's the weather"))

    assert lookups == [] and len(handled) == 1


# --- Scope: opt-in, DMs only; tapbacks were already dropped ---

@pytest.mark.asyncio
@pytest.mark.parametrize("lanes", [False, None])
async def test_lanes_off_answers_everything(monkeypatch, lanes):
    """Gateways without card lanes (other cohorts on the same server) are unchanged."""
    adapter = _make_adapter(monkeypatch, lanes=lanes)
    handled = _capture(monkeypatch, adapter)
    lookups = _messages(monkeypatch, adapter, CARDS)

    await _post(adapter, _event("a 1234"))
    await _post(adapter, _event("ok", threadOriginatorGuid="card-dispatch"))

    assert [e.text for e in handled] == ["a 1234", "ok"]
    assert lookups == []


@pytest.mark.asyncio
async def test_lanes_config_extra_wins_over_env(monkeypatch):
    adapter = _make_adapter(monkeypatch, lanes=False, card_lanes=True)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event("x d12"))

    assert handled == []


@pytest.mark.asyncio
async def test_group_chats_are_not_card_lanes(monkeypatch):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event("a 1234", chat="iMessage;+;chat000000000000"))

    assert [e.text for e in handled] == ["a 1234"]


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [2000, 2001, 3005])
async def test_tapbacks_on_cards_never_reach_the_agent(monkeypatch, code):
    adapter = _make_adapter(monkeypatch)
    handled = _capture(monkeypatch, adapter)

    await _post(adapter, _event("Loved “[cockpit] 1234 …”", associatedMessageType=code,
                                associatedMessageGuid="p:0/card-cockpit"))

    assert handled == []


# --- /help names the other lanes ---

def test_help_footer_only_with_lanes(monkeypatch):
    on = _make_adapter(monkeypatch, lanes=True)
    off = _make_adapter(monkeypatch, lanes=False)

    assert on.help_footer.startswith("Dispatch: swipe-reply to a 📟 card")
    assert "`x d12`" in on.help_footer and "Approvals:" in on.help_footer
    assert "`e: <text>`" in on.help_footer and "`a 1234`" in on.help_footer
    assert "swipe-reply to a [cockpit]" not in on.help_footer  # the cockpit does not claim by thread
    assert off.help_footer == ""


def _help_event():
    return MessageEvent(text="/help", source=SessionSource(
        platform=Platform.BLUEBUBBLES, chat_id=DM_CHAT, user_id=SENDER, user_name=SENDER, chat_type="dm"))


@pytest.mark.asyncio
async def test_help_command_appends_the_lanes_line(monkeypatch):
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.BLUEBUBBLES: _make_adapter(monkeypatch, lanes=True)}

    result = await runner._handle_help_command(_help_event())

    assert "/help" in result  # the gateway's own help is kept
    assert result.rstrip().endswith("Anything else: me.")


@pytest.mark.asyncio
async def test_help_command_unchanged_without_lanes(monkeypatch):
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.BLUEBUBBLES: _make_adapter(monkeypatch, lanes=False)}
    baseline = object.__new__(GatewayRunner)

    assert await runner._handle_help_command(_help_event()) == await baseline._handle_help_command(_help_event())
