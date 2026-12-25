"""Claude's reading of the web (`llm/web.py`): what it asks for, the sources its notes end up with, and what it costs.
The answers are shaped as the API sends them (read 2026-12-25); nothing here calls it."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from anthropic.types.beta import BetaMessage

from studio.budget.guard import BudgetBlocked
from studio.llm import client as llm_client
from studio.llm import pricing, web
from studio.llm.client import LLMError

LINK = "https://example.org/bees"
SEARCHED = {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "how bees vote"}}
FOUND = {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
    {"type": "web_search_result", "url": "https://example.com/dance", "title": "The dance", "encrypted_content": "x"}]}
OPENED = {"type": "server_tool_use", "id": "f1", "name": "web_fetch", "input": {"url": LINK}}
PAGE = {"type": "web_fetch_tool_result", "tool_use_id": "f1", "content": {"type": "web_fetch_result", "url": LINK, "content": {
    "type": "document", "title": "Bees", "source": {"type": "text", "media_type": "text/plain", "data": "..."}}}}


def text(words: str, *citations: dict) -> dict:
    return {"type": "text", "text": words, "citations": list(citations) or None}


def from_search(url: str = "https://example.com/dance", title: str = "The dance", quote: str = "They dance.") -> dict:
    return {"type": "web_search_result_location", "url": url, "title": title, "cited_text": quote, "encrypted_index": "x"}


def from_page(title: str | None = "Bees", index: int = 0) -> dict:
    return {"type": "char_location", "document_index": index, "document_title": title, "cited_text": "Scouts look first.",
            "start_char_index": 0, "end_char_index": 9}


def answer(*content: dict, stop: str = "end_turn", searches: int = 1) -> BetaMessage:
    message = BetaMessage.model_validate({
        "id": "m", "type": "message", "role": "assistant", "model": "claude-sonnet-5-6", "stop_reason": stop, "content": content,
        "usage": {"input_tokens": 1_000, "output_tokens": 500, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 8_000,
                  "server_tool_use": {"web_search_requests": searches, "web_fetch_requests": 0}}})
    message._request_id = "req"
    return message


@pytest.fixture
def claude(monkeypatch):
    """Claude live and giving these answers in turn. Returns what it was asked and what was booked."""
    def install(*answers: BetaMessage):
        asked, booked, checked, left = [], [], [], list(answers)

        async def create(**request):
            asked.append({**request, "messages": list(request["messages"])})
            return left.pop(0)

        async def free(*_):
            return False

        async def fits(_session, _user, ceiling):
            checked.append(ceiling)

        monkeypatch.setattr(web, "is_mock", free)
        monkeypatch.setattr(web, "check_budget", fits)
        for module in (web, llm_client):
            monkeypatch.setattr(module, "get_client",
                                lambda: SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create))))
        return asked, SimpleNamespace(add=booked.append, checked=checked), booked
    return install


async def read(session, **kw):
    return await web.read_web(session, None, **{"purpose": "faceless.research", "model": "claude-sonnet-5-6", "system": "s",
                                                "prompt": "p", "search": True, "links": [LINK], "mock": None, **kw})


async def test_notes_number_their_sources_and_say_what_wasnt_opened(claude):
    lost = "https://example.net/gone.pdf"
    asked, session, booked = claude(
        answer(text("I'll look it up."), SEARCHED, FOUND, stop="pause_turn"),
        answer(OPENED, PAGE, {"type": "thinking", "thinking": "", "signature": "x"},
               text("- "), text("Scouts look for a home.", from_page()), text("\n- "),
               text("They dance to vote.\n", from_search(), from_page(title=None), from_search()),
               text("- One more thing.", from_search(url="javascript:alert(1)")), searches=0))
    res = await read(session, links=[f"{LINK}/", lost])  # opened without its last slash
    assert res.output.text == "- Scouts look for a home. [1]\n- They dance to vote. [2][1]\n- One more thing."
    assert [(s.title, s.url, s.quote) for s in res.output.sources] == [
        ("Bees", LINK, "Scouts look first."), ("The dance", "https://example.com/dance", "They dance.")]
    assert res.output.unread == [lost]
    # Claude opens the user's links only, and goes on from where it paused with what it had
    search, fetch = asked[0]["tools"]
    assert search["max_uses"] == web.SEARCHES and fetch["url_sources"] == {"server_tool_results": {"type": "none"}}
    assert [m["role"] for m in asked[1]["messages"]] == ["user", "assistant"] and "format" not in asked[0]["output_config"]
    # both turns are booked, with the search on top of its tokens
    turn = (1_000 * 2 + 8_000 * Decimal("2.5") + 500 * 10) / Decimal(1_000_000)
    assert [b.amount_usd for b in booked] == [turn + Decimal("0.01"), turn] and res.cost_usd == 2 * turn + Decimal("0.01")
    assert booked[0].basis["web_searches"] == 1 and booked[0].basis["purpose"] == "faceless.research"


async def test_a_link_has_to_fit_the_budget_as_a_pdf_that_fills_the_context(claude, monkeypatch):
    _, session, _ = claude(answer(text("- They dance.", from_search())), answer(OPENED, PAGE, text("- Scouts.", from_page())))
    await read(session, links=[])
    await read(session, search=False)
    searched, linked = session.checked
    whole = pricing.cost("claude-sonnet-5-6", input_tokens=0, output_tokens=web.MAX_TOKENS, cache_write=pricing.CONTEXT)
    assert searched < Decimal("0.5") and whole < linked < 2 * whole

    async def full(*_):
        raise BudgetBlocked("daily cap $2.00 would be exceeded")

    monkeypatch.setattr(web, "check_budget", full)
    with pytest.raises(BudgetBlocked, match=r"daily cap \$2.00 would be exceeded\. A link .* needs \$4\.\d\d of room"):
        await read(session)
    with pytest.raises(BudgetBlocked, match=r"exceeded$"):
        await read(session, links=[])


async def test_two_pages_with_one_title_are_told_apart_by_their_place(claude):
    def page(url: str) -> dict:
        return {**PAGE, "content": {**PAGE["content"], "url": url}}

    _, session, _ = claude(answer(OPENED, page(LINK), OPENED, page("https://example.net/bees"),
                                  text("- One.", from_page(index=1)), text("\n- Two.", from_page(index=7))))
    res = await read(session)
    assert [s.url for s in res.output.sources] == ["https://example.net/bees", LINK]


async def test_notes_without_a_source_are_an_error_that_says_why(claude):
    gone = {**PAGE, "content": {"type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"}}
    _, session, booked = claude(answer(OPENED, gone, text("I couldn't open it."), searches=0), answer(text("- It's old.")),
                                *[answer(SEARCHED, FOUND, stop="pause_turn")] * web.TURNS)
    with pytest.raises(LLMError, match=r"couldn't open https://example.org/bees \(url_not_accessible\)"):
        await read(session, search=False)
    with pytest.raises(LLMError, match="nothing it could name a source for"):
        await read(session, links=[])
    with pytest.raises(LLMError, match="fewer links"):
        await read(session, links=[])
    assert len(booked) == 2 + web.TURNS  # paid for all the same
