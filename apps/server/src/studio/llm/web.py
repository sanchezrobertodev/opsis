"""Claude reading before it writes: notes whose facts carry their sources, from web searches and from links the user gave.

Anthropic's side searches and opens the pages; this machine opens none of them. The sources are the API's own citations,
never links Claude wrote down itself. An answer in a fixed JSON shape can't carry citations, so what's written from the
notes is asked for in a second call (`client.structured`)."""

from __future__ import annotations

import textwrap
import uuid
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from studio.budget.guard import BudgetBlocked
from studio.llm import pricing
from studio.llm.client import LLMError, LLMResult, check_budget, get_client, input_ceiling, is_mock, send

SEARCHES = 4  # the most made for one set of notes
SEARCH_TOKENS = 12_000  # about the most that one finds
PAGE_TOKENS = 8_000  # the most read of a page; the API doesn't cut a PDF to it
MAX_TOKENS = 16_000  # thinking between the pages included
TURNS = 4  # a long read is paused by the API and sent back to go on
QUOTE = 200  # characters


class Source(BaseModel):
    title: str
    url: str
    quote: str = Field("", description="The words a fact was taken from")


class Notes(BaseModel):
    text: str = Field(description="Each fact followed by the numbers of its sources: [1][3]")
    sources: list[Source] = Field(description="In the order of their numbers, from 1")
    unread: list[str] = Field(default_factory=list, description="Links that couldn't be opened")


async def read_web(session: AsyncSession, user_id: uuid.UUID, *, purpose: str, model: str, system: str, prompt: str,
                   search: bool, links: Sequence[str], mock: Callable[[], Notes]) -> LLMResult[Notes]:
    """Notes from up to `SEARCHES` web searches (`search`) and from `links`, which `prompt` has to name: Claude opens only
    those. Commits nothing; the caller commits the ledger rows."""
    if await is_mock(session, user_id):
        return LLMResult(output=mock(), model=f"{model} (mock)", mock=True)
    get_client()  # a missing key is said first
    # called by Claude itself ("direct"): what code of its own finds isn't promised to come with citations
    tools: list[dict[str, Any]] = []
    if search:
        tools.append({"type": "web_search_20260318", "name": "web_search", "allowed_callers": ["direct"],
                      "max_uses": SEARCHES})
    if links:
        tools.append({"type": "web_fetch_20260318", "name": "web_fetch", "allowed_callers": ["direct"],
                      "max_uses": len(links), "max_content_tokens": PAGE_TOKENS, "citations": {"enabled": True},
                      "url_sources": {"server_tool_results": {"type": "none"}}})
    # what's found is written to the cache once (1.25x) and read back, cheaply, in each turn after: twice covers it. Any
    # link can turn out to be a long PDF, which only the model's context ends
    found = pricing.CONTEXT if links else SEARCHES * SEARCH_TOKENS
    ceiling = pricing.ceiling(model, input_tokens=input_ceiling(system, prompt) + 2 * found, max_tokens=MAX_TOKENS)
    if search:
        ceiling += SEARCHES * pricing.SEARCH_USD
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    content: list[Any] = []
    cost = Decimal(0)
    for _ in range(TURNS):
        try:
            await check_budget(session, user_id, ceiling)
        except BudgetBlocked as exc:
            if not links:
                raise
            raise BudgetBlocked(f"{exc}. A link can turn out to be a long PDF, so opening one needs ${ceiling:.2f} of room, "
                                "though a page costs a few cents") from exc
        answer = await send(session, user_id, purpose=purpose, model=model, max_tokens=MAX_TOKENS, system=system,
                            messages=messages, tools=tools, output_config={"effort": "medium"},
                            cache_control={"type": "ephemeral"})
        cost += answer.cost_usd
        content += answer.response.content
        if answer.response.stop_reason != "pause_turn":
            return LLMResult(output=_notes(content, links), model=answer.response.model, mock=False, cost_usd=cost,
                             usage=answer.usage)
        messages.append({"role": "assistant", "content": answer.response.content})
    raise LLMError("Claude was still reading after several turns. Give it fewer links.", retryable=True)


def _notes(content: Sequence[Any], links: Sequence[str]) -> Notes:
    pages: list[tuple[str | None, str]] = []  # (title, address) of each page opened, in order
    asked: dict[str, str] = {}
    opened: set[str] = set()
    trouble = ""  # the last search or page that didn't work
    sources: dict[str, Source] = {}
    text: list[str] = []
    for block in content:
        if block.type == "text":
            marks = "".join(f"[{n}]" for n in dict.fromkeys(_number(c, pages, sources) for c in block.citations or []) if n)
            body = block.text.rstrip()
            text.append(f"{body} {marks}{block.text[len(body):]}" if marks else block.text)
        elif "thinking" not in block.type:
            text.clear()  # said before it searched or read, or by a model that then declined: not the notes
            sources.clear()
        if block.type == "server_tool_use":
            asked[block.id] = str(block.input.get("url", ""))
        elif block.type == "web_fetch_tool_result" and block.content.type == "web_fetch_result":
            pages.append((block.content.content.title, block.content.url))
            opened.add(asked.get(block.tool_use_id, block.content.url).rstrip("/"))
        elif block.type.endswith("_tool_result"):
            trouble = getattr(block.content, "error_code", trouble)
    unread = [link for link in links if link.rstrip("/") not in opened]
    if not sources:
        why = f" ({trouble})" if trouble else ""
        raise LLMError(f"Claude couldn't open {', '.join(unread)}{why}. Is it a public page?" if unread else
                       f"Claude found nothing it could name a source for{why}. Word the topic another way, or write without "
                       "research.")
    return Notes(text="".join(text).strip(), sources=list(sources.values()), unread=unread)


def _number(citation: Any, pages: list[tuple[str | None, str]], sources: dict[str, Source]) -> int | None:
    """The number of a citation's source, a new one if it's the first from there; none when it can't be told which page
    it's from (a page's citation names its title and place, not its address)."""
    if citation.type == "web_search_result_location":
        url = citation.url
    else:  # which place the numbering starts from isn't documented, so the title decides unless two pages share it
        at = pages[citation.document_index:citation.document_index + 1]
        same = [p for p in pages if p[0] == citation.document_title]
        url = (at if at and (at[0] in same or not same) else same or [(None, "")])[0][1]
    if not url.startswith(("https://", "http://")):  # it's shown as a link
        return None
    title = getattr(citation, "title", None) or getattr(citation, "document_title", None) or url
    quote = textwrap.shorten(citation.cited_text or "", QUOTE, placeholder="…")
    sources.setdefault(url, Source(title=title, url=url, quote=quote))
    return list(sources).index(url) + 1
