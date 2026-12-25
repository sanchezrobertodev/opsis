"""Claude token prices for the spend ledger (USD per million tokens).

Checked against Anthropic's pricing page (SOURCE) on the VERIFIED date. Cache writes bill at 1.25x the input rate
(5-minute TTL). Fallback models are listed because a refusal fallback can serve a request on a different model than the
one asked for.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

VERIFIED = "2026-12-23"
SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"


@dataclass(frozen=True)
class TokenRates:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    long: TokenRates | None = None  # the rate card for a prompt over LONG_PROMPT tokens, where the model has one


LONG_PROMPT = 100_000

RATES: dict[str, TokenRates] = {
    "claude-opus-5-6": TokenRates(Decimal("4"), Decimal("20"), Decimal("0.20")),
    "claude-sonnet-5-6": TokenRates(Decimal("2"), Decimal("10"), Decimal("0.10")),
    "claude-opus-5-5": TokenRates(Decimal("4"), Decimal("20"), Decimal("0.20")),
    "claude-sonnet-5-5": TokenRates(Decimal("2"), Decimal("10"), Decimal("0.10")),
    "claude-haiku-5-5": TokenRates(Decimal("0.10"), Decimal("0.50"), Decimal("0.01"),
                                   long=TokenRates(Decimal("0.50"), Decimal("2.50"), Decimal("0.05"))),
    "claude-fable-5-2": TokenRates(Decimal("8"), Decimal("40"), Decimal("0.20")),
    # refusal-fallback targets
    "claude-opus-5": TokenRates(Decimal("5"), Decimal("25"), Decimal("0.50")),
    "claude-opus-4-8": TokenRates(Decimal("5"), Decimal("25"), Decimal("0.50")),
    "claude-sonnet-5": TokenRates(Decimal("2"), Decimal("10"), Decimal("0.20")),
}
# What Settings offers for each kind of call (.env's model is offered too when it isn't one). The 5.5 models stay: Opus
# 5.6 keeps data for 30 days, so an organization with zero data retention can't call it.
CHOICES = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5")
MILLION = Decimal(1_000_000)
CONTEXT = 1_000_000  # tokens a request can hold, on every model above
SEARCH_USD = Decimal("0.01")  # a web search, over the tokens of what it finds; opening a page is only its tokens


# an id not listed (a model named in .env) is priced at the dearest rates, so the ledger errs high rather than low
UNLISTED = TokenRates(Decimal("10"), Decimal("50"), Decimal("1"))


def rates_for(model: str) -> TokenRates:
    return RATES.get(model, UNLISTED)


def cost(model: str, *, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> Decimal:
    r = rates_for(model)
    if r.long and input_tokens + cache_read + cache_write > LONG_PROMPT:
        r = r.long
    usd = (
        input_tokens * r.input
        + cache_write * r.input * Decimal("1.25")
        + cache_read * r.cache_read
        + output_tokens * r.output
    ) / MILLION
    return usd.quantize(Decimal("0.000001"))


def ceiling(model: str, *, input_tokens: int, max_tokens: int) -> Decimal:
    """Most a call can cost: every input token uncached and the whole output budget used."""
    return cost(model, input_tokens=input_tokens, output_tokens=max_tokens)


# A typical call per ledger purpose, for the price shown by the buttons that make one and for run estimates: (which
# model setting, input tokens, output tokens with thinking). From the averages of 18 live calls on Opus 5.5 and Sonnet
# 5.5 (2026-10), with room for longer episodes, so the web says "about". `faceless.research` is one live call of 2026-12-25
# ($0.165): its searches' results count once at the cache's 1.25x and again, at its read price, in each turn after.
TYPICAL_CALLS = {
    "enhance": ("fast", 1_200, 600),  # the model's prompt guide and one prompt; one rewritten prompt
    "faceless.topics": ("fast", 600, 1_000),  # a theme and notes; a handful of ideas
    "faceless.research": ("fast", 57_000, 2_500),  # what three searches and a page say; notes with their sources
    "faceless.script": ("smart", 1_000, 2_000),  # a brief; a few minutes of narration
    "faceless.song": ("smart", 1_500, 1_500),  # a brief; a song's lyrics in sections
    "faceless.plan": ("smart", 2_500, 2_500),  # the script; a picture prompt per spoken beat
    "video.post": ("fast", 1_000, 600),  # a script or lyrics; titles, a description, a caption and hashtags
    "faceless.lesson": ("fast", 2_500, 400),  # an episode's shots and how many stayed for each; one lesson
    "vlog.script": ("smart", 1_500, 1_000),  # the idea and the character; a shot list with lines
    "music_video.lyrics": ("smart", 1_500, 1_500),  # a brief; a song's lyrics in sections
    "music_video.plan": ("smart", 2_500, 2_500),  # the lyrics by section; a visual per shot
    "cinema.plan": ("smart", 4_000, 1_500),  # a script and the director's lists; a dozen shots
    "cinema.director": ("smart", 5_000, 1_500),  # the storyboard and the talk so far; a few edits
    "style.describe": ("fast", 9_200, 1_200),  # up to four pictures (about 2,100 tokens each); a name and a look
    "character.from_photo": ("fast", 4_200, 800),  # a picture, the designer's options and the styles; the picks
    "character.from_text": ("fast", 2_500, 800),  # a sentence, the designer's options and the styles; the picks
    "character.profile": ("fast", 900, 1_200),  # the name, description, traits and looks; a profile
    "character.check": ("fast", 9_000, 800),  # up to four references and the take (about 2,100 tokens each); a verdict
}


TYPICAL_SEARCHES = {"faceless.research": 3}


def longest_cost(model: str) -> Decimal:
    """What a run's cap must have left for its Claude steps to start (`client.check_budget`): the visuals planned from the
    longest script the form takes, with the longest answer allowed (`faceless/writer.py:plan`). Only research may ask for
    more (`llm/web.py`), and says so itself."""
    return ceiling(model, input_tokens=10_000, max_tokens=16_000)


def typical_cost(purpose: str, model: str) -> Decimal:
    _, tokens_in, tokens_out = TYPICAL_CALLS[purpose]
    return (cost(model, input_tokens=tokens_in, output_tokens=tokens_out)
            + TYPICAL_SEARCHES.get(purpose, 0) * SEARCH_USD)
