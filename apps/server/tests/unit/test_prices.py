"""Price freshness: the lint's age warnings, and the weekly price check on hand-made price lists (never a live call)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from studio.budget.reconcile import RouteBill, bills_text
from studio.config import get_settings
from studio.registry import drift, prices
from studio.registry.lint import PRICE_MAX_AGE_DAYS, lint
from studio.registry.loader import Registry, load_registry
from studio.registry.schema import ModelSpec, ProviderSpec

OLD = date.today() - timedelta(days=PRICE_MAX_AGE_DAYS + 5)
NEW = date.today() - timedelta(days=2)


def route(rid: str, provider: str, endpoint: str, pricing: dict[str, Any], **extra) -> dict[str, Any]:
    return {"id": rid, "provider": provider, "modes": {"t2v": {"endpoint": endpoint}},
            "pricing": {"verified": NEW.isoformat(), "source": "x", **pricing},
            "output": {"path": "video.url", "kind": "video"}, **extra}


def model(mid: str, routes: list[dict[str, Any]], params: list[dict[str, Any]] | None = None) -> ModelSpec:
    return ModelSpec.model_validate({
        "id": mid, "name": mid, "family": mid, "vendor": "toy", "output_type": "video", "prompt": {"max_chars": 500},
        "parameters": params or [], "modes": [{"id": "t2v", "label": "Text", "ops": ["t2v"]}], "routes": routes})


def provider(pid: str, adapter: str | None = None, **extra) -> ProviderSpec:
    return ProviderSpec(id=pid, name=pid, kind="aggregator", adapter=adapter or pid, **extra)


# ---------------------------------------------------------------- lint


def test_lint_warns_when_a_price_was_checked_long_ago():
    old = {"basis": "per_output_second", "rates": [{"usd": 0.1}], "verified": OLD.isoformat()}
    spec = model("toy", [route("toy@fal", "fal", "toy/t2v", old),
                         route("toy@fresh", "fal", "toy/t2v", {"basis": "per_request", "rates": [{"usd": 0.1}]}),
                         route("toy@off", "fal", "toy/t2v", old, enabled=False),
                         route("toy@tools", "local_tools", "trim", {**old, "rates": [{"usd": 0}]})])  # free
    reg = Registry(models={"toy": spec}, hash="t", providers={
        "fal": provider("fal"), "local_tools": provider("local_tools"),
        "gpu": provider("gpu", "runpod_comfy", gpu_usd_per_hour={"H100": 4.79}, gpu_verified=OLD),
        "undated": provider("undated", "runpod_comfy", gpu_usd_per_hour={"H100": 4.79})})
    errors, warnings = lint(reg)
    assert errors == []
    stale = [w for w in warnings if "last checked" in w or "gpu_verified" in w]
    assert stale == [f"model toy route toy@fal: price last checked {OLD} ({PRICE_MAX_AGE_DAYS + 5} days ago)",
                     f"provider gpu: GPU prices last checked {OLD} ({PRICE_MAX_AGE_DAYS + 5} days ago)",
                     "provider undated: gpu_usd_per_hour has no `gpu_verified` date"]


def test_lint_says_when_a_provider_retires_a_route():
    priced = {"basis": "per_request", "rates": [{"usd": 0.1}]}
    soon, gone = date.today() + timedelta(days=12), date.today() - timedelta(days=3)
    spec = model("toy", [route("toy@soon", "fal", "toy/t2v", priced, sunset=soon.isoformat()),
                         route("toy@gone", "fal", "toy/t2v", priced, sunset=gone.isoformat()),
                         route("toy@later", "fal", "toy/t2v", priced, sunset=(date.today() + timedelta(days=90)).isoformat())])
    _, warnings = lint(Registry(models={"toy": spec}, hash="t", providers={"fal": provider("fal")}))
    assert [w for w in warnings if "retire" in w] == [
        f"model toy route toy@soon: provider retires it on {soon} (12 days)",
        f"model toy route toy@gone: provider retired it on {gone}"]


def test_the_real_gpu_prices_are_dated():
    reg = load_registry(get_settings().resolve_registry_dir())
    assert reg.providers["runpod_wan_core"].gpu_verified is not None


# ---------------------------------------------------------------- the price check

RESOLUTION = [{"name": "resolution", "type": "enum", "options": ["480p", "720p"], "default": "720p"}]
TIER = [{"name": "tier", "type": "enum", "options": ["standard", "pro"], "default": "standard"}]

SPECS = [
    # one rate: fully checked
    model("solo", [route("solo@fal", "fal", "toy/solo", {"basis": "per_output_second", "rates": [{"usd": 0.1}]})]),
    # an endpoint per tier: each tier's price is checked against its own rate
    model("tiers", [route("tiers@fal", "fal", "toy/{tier}/t2v", {"basis": "per_output_second", "rates": [
        {"when": {"tier": "standard"}, "usd": 0.126}, {"when": {"tier": "pro"}, "usd": 0.168}]},
        map={"params": {"tier": {"to": None}}})], TIER),
    # priced by resolution, one base price listed: only "check by hand" when it matches none of the rates
    model("sizes", [route("sizes@fal", "fal", "toy/sizes", {"basis": "per_output_second", "rates": [
        {"when": {"resolution": "480p"}, "usd": 0.05}, {"when": {"resolution": "720p"}, "usd": 0.08}]})], RESOLUTION),
    model("pixels", [route("pixels@fal", "fal", "toy/pixels", {"basis": "per_image", "rates": [{"usd": 0.03}]})]),
    model("gone", [route("gone@fal", "fal", "toy/gone", {"basis": "per_request", "rates": [{"usd": 0.2}]})]),
    # a formula: Pika's listed numbers must appear in it; the 1080p tier is one this model never sends
    model("seed", [route("seed@pika", "pika", "vendor/seed/t2v", {
        "basis": "formula", "formula": "ceil(21600 * duration) * (6.72 if input_video_seconds > 0 else 11.235) / 1000000"})],
        RESOLUTION),
    model("veo", [route("veo@google", "google", "veo-3", {"basis": "per_output_second", "rates": [{"usd": 0.4}],
                                                         "verified": OLD.isoformat()})]),
]
PROVIDERS = {p.id: p for p in [
    provider("fal"), provider("pika"), provider("google"),
    provider("wan_core", "runpod_comfy", gpu_usd_per_hour={"RTX PRO 6000": 3.49, "H100": 4.79}, gpu_verified=OLD)]}

FAL = {"toy/solo": (0.12, "second"), "toy/standard/t2v": (0.126, "second"), "toy/pro/t2v": (0.2, "second"),
       "toy/sizes": (0.06, "second"), "toy/pixels": (0.012, "megapixels")}
PIKA = {"apis": [{"api_id": "vendor/seed/t2v", "display_pricing": {"components": [{
    "role": "output", "unit": {"type": "video_output_token", "quantity": 1000000, "included": 0},
    "price_tiers": [{"spec": {"resolution": "480p", "mode": "standard"}, "sell_usd": "11.235"},
                    {"spec": {"resolution": "720p", "variant": "with-video-input"}, "sell_usd": "6.72"},
                    {"spec": {"resolution": "1080p", "mode": "standard"}, "sell_usd": "12.285"}]}]}},
    {"api_id": "vendor/other", "display_pricing": {"components": []}}]}
GPUS = {"gpus": [{"id": "NVIDIA RTX PRO 6000 Blackwell Server Edition", "name": "RTX PRO 6000",
                  "price": {"secure": 1.89, "community": 1.69, "serverless": 3.79}},
                 {"id": "NVIDIA H100 80GB HBM3", "name": "H100 SXM", "price": {"secure": 2.69, "serverless": 4.79}},
                 {"id": "NVIDIA H100 PCIe", "name": "H100 PCIe", "price": {"secure": 2.39, "serverless": 4.18}},
                 {"id": "NVIDIA A40", "name": "A40", "price": {"secure": 0.4}}]}


def page(*entries: tuple[str, str | None], rows: str = "") -> str:
    """A fal model page, as far as the check reads it: a stream of data rows, pushed in pieces that end anywhere.
    `entries` are the models in it, each with its price text as the stream writes it (None: the entry has no such field)."""
    models = [{"id": e, "title": "Toy", **({} if text is None else {"pricingInfoOverride": text})} for e, text in entries]
    data = f'1:"$Sreact.fragment"\n{rows}c:["$","main",null,{json.dumps({"models": models}, separators=(",", ":"))}]\n'
    pieces = [json.dumps([1, data[i:i + 50]], separators=(",", ":")) for i in range(0, len(data), 50)]
    return "<html><script>(self.__next_f=self.__next_f||[]).push([0])</script>" + "".join(
        f"<script>self.__next_f.push({piece})</script>" for piece in pieces) + "</html>"


PAGES: dict[str, tuple[int, Any]] = {}  # endpoint -> what its page answers; the others have no price text


def feeds(calls: list[tuple[str, dict[str, str]]]):
    async def fetch(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        calls.append((url, headers))
        parts = urlsplit(url)
        if url.startswith(drift.FalSource.PAGE):
            endpoint = url.removeprefix(drift.FalSource.PAGE)
            return PAGES.get(endpoint, (200, page((endpoint, None))))
        if url.startswith(prices.FalFeed.URL):
            ids = parse_qs(parts.query)["endpoint_id"][0].split(",")
            return 200, {"prices": [{"endpoint_id": e, "unit_price": FAL[e][0], "unit": FAL[e][1], "currency": "USD"}
                                    for e in ids if e in FAL], "next_cursor": None, "has_more": False}
        return 200, {prices.PikaFeed.URL: PIKA, prices.RUNPOD_GPUS: GPUS}[url]
    return fetch


async def test_the_price_check_compares_each_route_with_its_providers_list(tmp_path):
    reg = Registry(models={s.id: s for s in SPECS}, providers=PROVIDERS, hash="t")
    calls: list[tuple[str, dict[str, str]]] = []
    settings = SimpleNamespace(fal_key="fal-secret", runpod_api_key="rp-secret")
    report = await prices.run(reg, feeds(calls), settings, tmp_path)

    changed = {x.what: x.problem for x in report.changed}
    check = {x.what: x.problem for x in report.check}
    # only a single-rate route is found "changed": one listed price can't settle a tiered one (fal lists $0.14/s
    # for every Kling 4.0 tier while the bills match the YAML)
    assert changed == {
        "solo@fal (toy/solo)": "the YAML says $0.1 per second, fal lists $0.12 per second",
        "wan_core RTX PRO 6000": "the YAML says $3.49/h, RunPod lists $3.79/h",
    }
    assert check == {
        "tiers@fal (toy/pro/t2v)": "fal lists $0.2 per second; the route's rate for tier pro is $0.168",
        "sizes@fal (toy/sizes)": "fal lists $0.06 per second, which matches none of the route's rates ($0.05 or $0.08)",
        "pixels@fal (toy/pixels)": "fal lists $0.012 per megapixel; the route is priced per image",
        "gone@fal (toy/gone)": "not in fal's price list",
    }
    # standard tier, both Pika tiers (1080p skipped) and the H100 (one of RunPod's H100s)
    assert report.matched == 4 and report.needs_a_look
    assert report.by_hand == [f"google: `veo@google` {OLD}"]
    fal_calls = [h for u, h in calls if u.startswith(prices.FalFeed.URL)]
    assert len(fal_calls) == 1 and fal_calls[0] == {"Authorization": "Key fal-secret"}
    assert ("https://api.runpod.io/v2/catalog/gpus", {"Authorization": "Bearer rp-secret"}) in calls

    text = prices.render(report)
    assert "## Prices that changed" in text and "## Check by hand" in text and "never writes it" in text
    assert "secret" not in text


async def test_a_line_to_check_by_hand_needs_a_look_only_when_something_is_new(tmp_path, monkeypatch):
    def registry(verified: date) -> Registry:
        per_image = {"basis": "per_image", "rates": [{"usd": 0.03}], "verified": verified.isoformat()}
        return Registry(models={mid: model(mid, [route(f"{mid}@fal", "fal", f"toy/{mid}", per_image)])
                                for mid in ("pixels", "gone")}, providers={"fal": provider("fal")}, hash="t")

    async def check(verified: date = NEW, **kw) -> prices.PriceReport:
        report = await prices.run(registry(verified), feeds([]), SimpleNamespace(fal_key="k"), tmp_path, **kw)
        assert len(report.check) == 2 and all(x.what in prices.render(report) for x in report.check)  # always listed
        return report

    # nobody has checked these listed prices yet; --update saves them
    first = await check(update=True)
    assert first.needs_a_look and first.updated == ["fal"]
    assert json.loads((tmp_path / "fal.json").read_text()) == {
        "toy/gone": {"listed": "not listed"}, "toy/pixels": {"listed": "$0.012 per megapixel"}}

    # listed the same since, and checked lately: nothing to look at
    same = await check()
    assert not same.needs_a_look and "Nothing changed." in prices.render(same)
    # the same list, but these pages have no price text, and the hand check is older than the lint allows
    assert (await check(OLD)).needs_a_look

    # another price, another unit, an endpoint that leaves the list or joins it: only that line needs a look
    for endpoint, listing, problem in [
        ("toy/pixels", (0.015, "megapixels"), "fal lists $0.015 per megapixel; the route is priced per image; "
                                              "it was $0.012 per megapixel at the last hand check"),
        ("toy/pixels", (0.012, "units"), "fal lists $0.012 per unit; the route is priced per image; "
                                         "it was $0.012 per megapixel at the last hand check"),
        ("toy/pixels", None, "not in fal's price list; it was $0.012 per megapixel at the last hand check"),
        ("toy/gone", (1, "units"), "fal lists $1 per unit; the route is priced per image; "
                                   "it was not listed at the last hand check")]:
        with monkeypatch.context() as m:
            if listing:
                m.setitem(FAL, endpoint, listing)
            else:
                m.delitem(FAL, endpoint)
            report = await check()
        assert report.needs_a_look and [x.problem for x in report.check if not x.settled] == [problem]


LONG = "Each image costs ≈ $0.02 at 1K and $0.05 at 4K."


@pytest.mark.parametrize(("answer", "text"), [
    # bold and line breaks are left out: they can change without the price
    ((200, page(("toy/a", "**$0.10** per second at **720p**.\n\n**$0.20** at 4K. "))), "$0.10 per second at 720p. $0.20 at 4K."),
    # the page lists its sibling models too, before it or after it
    ((200, page(("toy/a/edit", "$$9 per second"), ("toy/a", "$$0.10 per second"), ("toy/b", "$$8 per second"))), "$0.10 per second"),
    ((200, page(("toy/a", None), ("toy/b", "$$8 per second"))), None),
    ((200, page(("toy/a", "$undefined"))), None),
    ((200, page(("toy/a", ""))), None),
    # a long text is a row of its own, measured in bytes, with the next row right behind it
    ((200, page(("toy/a", "$2b"), rows=f"12b:T{len(LONG.encode()):x},{LONG}2b:T{len(LONG.encode()) + 5:x},Now: {LONG}")),
     f"Now: {LONG}"),
])
async def test_the_price_text_is_read_from_the_models_own_entry_on_its_page(answer, text):
    async def fetch(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        assert (url, headers) == ("https://fal.ai/models/toy/a", {})
        return answer

    assert await prices.FalFeed().text("toy/a", fetch) == text


@pytest.mark.parametrize("answer", [
    (503, "<html>busy</html>"), (0, {"error": "ConnectTimeout"}),
    (200, "<html>Are you a robot?</html>"), (200, page(("toy/b", "$$8 per second"))),  # nothing about this model
    (200, page(("toy/a", "$$0.10 per second"))[:200]),  # cut off
    (200, page(("toy/a", "$2b"))),  # its long text isn't there
])
async def test_a_page_that_says_nothing_about_the_model_is_not_a_model_without_a_price_text(answer):
    async def fetch(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        return answer

    with pytest.raises(drift.Unavailable):
        await prices.FalFeed().text("toy/a", fetch)


async def test_a_changed_price_text_needs_a_look(tmp_path, monkeypatch):
    def registry(verified: date) -> Registry:
        dated = {"verified": verified.isoformat()}
        return Registry(hash="t", providers={"fal": provider("fal")}, models={s.id: s for s in [
            # listed per megapixel but priced per image: always checked by hand
            model("pixels", [route("pixels@fal", "fal", "toy/pixels", {"basis": "per_image", "rates": [{"usd": 0.03}], **dated})]),
            # the listed price is the standard tier's, so it says nothing about the pro one
            model("tiers", [route("tiers@fal", "fal", "toy/standard/t2v", {"basis": "per_output_second", "rates": [
                {"when": {"tier": "standard"}, "usd": 0.126}, {"when": {"tier": "pro"}, "usd": 0.168}], **dated})], TIER)]})

    async def check(verified: date = NEW, **kw) -> prices.PriceReport:
        return await prices.run(registry(verified), feeds([]), SimpleNamespace(fal_key="k"), tmp_path, **kw)

    def says(endpoint: str, text: str | None) -> None:
        monkeypatch.setitem(PAGES, endpoint, (200, page((endpoint, text), ("toy/other", "$$7 per image"))))

    def news(report: prices.PriceReport) -> list[str]:
        return [x.what for x in report.check if not x.settled]

    says("toy/pixels", "**$0.03** per image, **$0.06** at 4K.")
    says("toy/standard/t2v", "**$0.126** per second, **$0.168** for pro.")
    first = await check(update=True)
    assert news(first) == ["pixels@fal (toy/pixels)", "tiers@fal (toy/standard/t2v)"]  # no text saved until now
    assert json.loads((tmp_path / "fal.json").read_text(encoding="utf-8")) == {
        "toy/pixels": {"listed": "$0.012 per megapixel", "text": "$0.03 per image, $0.06 at 4K."},
        "toy/standard/t2v": {"listed": "$0.126 per second", "text": "$0.126 per second, $0.168 for pro."}}
    same = await check()
    assert not same.needs_a_look and same.matched == 1 and [x.what for x in same.check] == ["pixels@fal (toy/pixels)"]
    # an unchanged text says every tier costs what it did, however long ago a person checked
    assert not (await check(OLD)).needs_a_look

    # another price for one tier, which the listed price doesn't show: only that line, with both texts
    with monkeypatch.context() as m:
        m.setitem(PAGES, "toy/pixels", (200, page(("toy/pixels", "**$0.03** per image, **$0.09** at 4K."))))
        report = await check()
        assert report.needs_a_look and news(report) == ["pixels@fal (toy/pixels)"]
        assert (f"- `pixels@fal (toy/pixels)`: fal lists $0.012 per megapixel; the route is priced per image; its price text "
                f"changed since the last hand check (checked {NEW})\n"
                "  - was: $0.03 per image, $0.06 at 4K.\n"
                "  - now: $0.03 per image, $0.09 at 4K.\n") in prices.render(report)
    # the same where the listed price still matches the YAML
    with monkeypatch.context() as m:
        m.setitem(PAGES, "toy/standard/t2v", (200, page(("toy/standard/t2v", "**$0.126** per second, **$0.21** for pro."))))
        report = await check()
        assert news(report) == ["tiers@fal (toy/standard/t2v)"] and report.matched == 1
        assert "  - now: $0.126 per second, $0.21 for pro.\n" in prices.render(report)
    # a text that's gone is a change too
    with monkeypatch.context() as m:
        m.setitem(PAGES, "toy/pixels", (200, page(("toy/pixels", None))))
        assert news(await check()) == ["pixels@fal (toy/pixels)"]

    # a page that couldn't be read is neither a change nor a reason to forget the saved text
    saved = (tmp_path / "fal.json").read_bytes()
    with monkeypatch.context() as m:
        m.setitem(PAGES, "toy/pixels", (503, "busy"))
        report = await check(update=True)
        assert not report.needs_a_look and not report.updated and (tmp_path / "fal.json").read_bytes() == saved
        assert report.unchecked == ["fal's price text for toy/pixels: its page returned 503"]
        assert news(await check(OLD)) == ["pixels@fal (toy/pixels)"]  # nothing to go by but the date


async def test_feeds_that_need_a_key_are_skipped_and_one_unknown_id_doesnt_sink_a_batch(tmp_path):
    reg = Registry(models={s.id: s for s in SPECS}, providers=PROVIDERS, hash="t")
    report = await prices.run(reg, feeds([]), SimpleNamespace(fal_key="", runpod_api_key=""), tmp_path,
                              providers={"fal"}, update=True)
    assert report.unchecked == ["fal: needs FAL_KEY to read its prices"] and not report.by_hand
    assert not report.updated and not list(tmp_path.iterdir())  # prices that weren't read never replace saved ones

    async def picky(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        ids = parse_qs(urlsplit(url).query)["endpoint_id"][0].split(",")
        if "toy/gone" in ids:
            return 404, {"error": {"type": "not_found"}}
        return 200, {"prices": [{"endpoint_id": e, "unit_price": 0.12, "unit": "second", "currency": "USD"} for e in ids]}

    listed = await prices.FalFeed().prices(["toy/gone", "toy/solo"], picky, SimpleNamespace(fal_key="k"))
    assert list(listed) == ["toy/solo"]
    # units are matched and shown in the singular (unless counted: "per 1000 tokens"); a minute is 60 seconds
    assert prices.price(1.2, "Minutes", prices.FalFeed.UNITS) == prices.Price(1.2, "Minute", "per_output_second", 0.02)
    assert prices.price(0.02, "1000 tokens", prices.FalFeed.UNITS).label == "$0.02 per 1000 tokens"


async def test_the_real_registry_runs_through_the_check():
    """Every enabled route on a real provider is either compared or listed for a person (fixture feeds)."""
    reg = load_registry(get_settings().resolve_registry_dir())
    saved = get_settings().resolve_registry_dir() / "provider-prices"
    known = prices.load_baseline(saved, "fal")

    async def fetch(url: str, headers: dict[str, str]) -> tuple[int, Any]:
        if url.startswith(prices.FalFeed.URL):
            return 200, {"prices": []}
        if url.startswith(drift.FalSource.PAGE):
            endpoint = url.removeprefix(drift.FalSource.PAGE)
            text = known.get(endpoint, {}).get("text")
            return 200, page((endpoint, "$" + text if text and text.startswith("$") else text))
        listed = {"seedance-2.6": {"720p": ("11.3", "6.8"), "1080p": ("12.4", "7.4"), "4k": ("5", "3.1")},
                  "seedance-2.6-flash": {"720p": ("7.4", "4.5"), "1080p": ("8.2", "5")}}  # without, with a video input
        catalog = {"apis": [{"api_id": f"bytedance/{m}/{does}", "display_pricing": {"components": [{
            "unit": {"type": "video_output_token", "quantity": 1000000}, "price_tiers": [
                {"spec": {"resolution": res}, "sell_usd": usd} for res, both in tiers.items() for usd in both]}]}}
            for m, tiers in listed.items() for does in ("text-to-video", "image-to-video", "reference-to-video")]}
        return 200, {prices.PikaFeed.URL: catalog, prices.RUNPOD_GPUS: GPUS}[url]

    report = await prices.run(reg, fetch, SimpleNamespace(fal_key="k", runpod_api_key="k"), saved)
    assert not [x for x in report.changed + report.check if "@pika" in x.what]
    assert not report.unchecked and not [x.what for x in report.check if x.texts]
    assert all("not in fal's price list" in x.problem for x in report.check if "@fal" in x.what)
    hand = {line.split(":")[0] for line in report.by_hand}
    assert {"google", "elevenlabs", "runway", "worldlabs", "topview"} <= hand
    assert not hand & {"fal", "pika", "mock", "comfy_local", "local_tools", "runpod_wan_core", "codex"}


def test_the_bills_section_puts_the_furthest_off_first():
    rows = [RouteBill("ltx-2.5@wan_core", 12, 1.80, 1.62), RouteBill("kling-4.0@fal", 3, 1.20, 1.80),
            RouteBill("sam-3-video@fal", 1, 0.0, 0.42)]
    text = bills_text(rows, 7)
    lines = [line for line in text.splitlines() if line.startswith("| `")]
    assert lines == ["| `sam-3-video@fal` | 1 | $0.00 | $0.42 | no estimate |",
                     "| `kling-4.0@fal` | 3 | $1.20 | $1.80 | 1.50 |",
                     "| `ltx-2.5@wan_core` | 12 | $1.80 | $1.62 | 0.90 |"]
    assert "No take was corrected" in bills_text([], 7)
