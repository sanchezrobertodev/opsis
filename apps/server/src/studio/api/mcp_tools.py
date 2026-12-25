"""The studio's MCP server at `/mcp` (Streamable HTTP), so the Claude apps can estimate, start and follow runs.

The tools call the API's own routes in-process, so every check applies as it does over HTTP: validation, the run
cap, the daily and monthly caps, and confirmation over the threshold. No tool changes the budget, the mode switch
or keys. It asks for the API's access token, when one is set, as `Authorization: Bearer` (never the browser's
cookie: /mcp skips the Origin check).
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from studio.config import get_settings

INSTRUCTIONS = """Opsis is the user's own AI video studio. Runs make videos, pictures and sound from a recipe or a
template (a recipe with most choices made). Start from catalog(kind="templates").

Money: always call estimate_run first and tell the user what it costs and with which models. When the estimate says
billed (generation in "mixed" or "live", or Claude "live"; claude_usd is Claude's writing within it), the run may
spend real money: start it only after the user agrees. When it says needs_confirmation, pass its confirm_cost_usd to
start_run. With both modes "mock" nothing is billed and results are stand-ins.

Runs take minutes. Check them with get_run; a run waiting_for_you needs an answer (answer_review): show the user the
question, the media it's about and the options first. Fix a run rather than start it over, since what's finished is kept:
retry_run (what failed), redo_take (one picture, clip or line), change_run (its script or settings). Each only says what
it would cost until it's given confirm_cost_usd, the price the user agreed to.

Media inputs are asset ids (from upload or find_media) or a saved character's @handle (catalog(kind="characters")), which
also works in any prompt. Links point at the studio, which opens only on the user's tailnet."""

server = MCPServer(name="opsis", title="Opsis studio", instructions=INSTRUCTIONS)


# ---------------------------------------------------------------- the API, in-process


async def _api(method: str, path: str, **kw: Any) -> Any:
    from studio.api.main import app  # imported here: main mounts this module

    token = get_settings().access_token  # the caller showed it to reach /mcp; the routes ask again
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                 headers=headers) as client:
        r = await client.request(method, path, **kw)
    if r.status_code >= 400:
        raise ToolError(_problem(r))
    return r.json() if r.content else None


def _problem(r: httpx.Response) -> str:
    """The API's own words for a refusal."""
    try:
        body = r.json()
    except ValueError:
        return f"HTTP {r.status_code}: {r.text[:300]}"
    if not isinstance(body, dict):
        return f"HTTP {r.status_code}"
    if "threshold_usd" in body:  # ConfirmationProblem
        est = body["estimate_usd"]
        return (f"{body['message']} Show the user the estimate (${est:.2f}); if they agree, call start_run again with "
                f"confirm_cost_usd={est}.")
    if body.get("errors"):
        return "; ".join(str(e) for e in body["errors"])
    detail = body.get("message") or body.get("detail")
    return detail if isinstance(detail, str) else json.dumps(detail)[:800] if detail else f"HTTP {r.status_code}"


def _base(ctx: Context) -> str:
    """Where the caller reached the API, so links work from its side (empty in-process)."""
    try:
        request = ctx.request_context.request
    except (LookupError, ValueError, AttributeError):
        return ""
    if request is None:
        return ""
    # behind `tailscale serve` the API sees plain http; the proxy says what the caller used (only its own links)
    proto = request.headers.get("x-forwarded-proto")
    url = request.base_url.replace(scheme=proto) if proto in ("http", "https") else request.base_url
    return str(url).rstrip("/")


def _media(asset: dict[str, Any] | None, base: str) -> dict[str, Any] | None:
    if not asset:
        return None
    link = lambda key: base + asset[key] if asset.get(key) else None  # noqa: E731
    return {"id": asset["id"], "kind": asset["kind"], "title": asset.get("title"), "url": link("url"),
            "thumb_url": link("thumb_url") or link("poster_url"), "width": asset.get("width"),
            "height": asset.get("height"),
            "seconds": round(asset["duration_ms"] / 1000, 1) if asset.get("duration_ms") else None}


def _run(r: dict[str, Any], base: str) -> dict[str, Any]:
    steps = r["steps"]
    by_key = {s["key"]: s for s in steps}

    def review(s: dict[str, Any]) -> dict[str, Any]:
        deps = [by_key[d] for d in s["depends_on"] if d in by_key]
        shown = {o["asset"]["id"] for o in s["options"] if o.get("asset")}
        return {
            "key": s["key"], "question": s["label"],
            "options": [{"value": o["value"], "label": o.get("label"), "media": _media(o.get("asset"), base)}
                        for o in s["options"]],
            # what to read or look at before answering: the script (the user's own before the one Claude wrote), the
            # tracked mask
            "context": {d["key"]: d["output"] for d in deps if d["kind"] == "llm"} | (
                {"script": {"title": r["input"].get("title"), "script": own}} if (own := r["input"].get("script")) else {}),
            "media": [_media(a, base) for d in deps for a in d.get("assets") or [] if a["id"] not in shown],
        }

    waiting = [review(s) for s in steps if s["kind"] == "checkpoint" and s["status"] == "waiting"]
    return {
        "id": r["id"], "title": r["title"], "recipe": r["recipe_name"], "status": r["status"], "error": r["error"],
        "spent_usd": r["spent_usd"], "estimate_usd": r["estimate_usd"], "cap_usd": r["cap_usd"],
        "steps_done": r["steps_done"], "steps_total": r["steps_total"],
        "result": _media(r.get("output_asset"), base),
        "result_is_current": r["output_current"],  # false: how it was before a change that isn't finished
        "files": {k: _media(a, base) for k, a in r["files"].items()},
        "posting_texts": next((s["output"] for s in steps if s["key"] == "post" and s["status"] == "succeeded"), None),
        "waiting_for_you": waiting,
        "working_on": [s["label"] for s in steps if s["status"] == "running"],
        "failed_steps": [{"key": s["key"], "label": s["label"], "error": s["error"]}
                         for s in steps if s["status"] == "failed"],
    }


async def _run_body(template_id: str | None, fields: dict[str, str] | None, inputs: dict[str, str] | None,
                    recipe: str | None, recipe_input: dict[str, Any] | None, title: str | None,
                    cap_usd: float | None) -> dict[str, Any]:
    if template_id:
        body = await _api("POST", f"/templates/{quote(template_id, safe='')}/render",
                          json={"fields": fields or {}, "media": inputs or {}})
    elif recipe:
        given = recipe_input or {}
        if recipe == "faceless" and given.get("channel_id"):  # the channel's settings, under what this episode says
            ch = await _api("GET", f"/faceless/channels/{quote(str(given['channel_id']), safe='')}")
            given = {**ch["defaults"], **{k: ch[k] for k in ("theme", "style", "notes")}, **given}
        body = {"recipe": recipe, "input": given}
    else:
        raise ToolError("Name a template_id (see catalog), or a recipe with its input.")
    if title:
        body["title"] = title
    if cap_usd is not None:
        body["cap_usd"] = cap_usd
    return body


async def _film(film_id: str) -> dict[str, Any]:
    project = await _api("GET", f"/projects/{quote(film_id, safe='')}")
    if project["kind"] != "cinema":
        raise ToolError("That's a 3D blocking scene, not a film.")
    return project


async def _quote(est: dict[str, Any]) -> dict[str, Any]:
    """What to tell the user before anything is spent."""
    budget = await _api("GET", "/budget")
    return {
        "estimate_usd": est["estimate_usd"], "live_estimate_usd": est["live_estimate_usd"],
        "mode": budget["provider_mode"], "claude_mode": budget["llm_mode"],
        "billed": budget["provider_mode"] != "mock" or budget["llm_mode"] != "mock",
        "generations": est["generations"], "models": est["models"], "claude_usd": est["claude_usd"],
        "cap_usd": est["cap_usd"], "confirm_over_usd": budget["confirm_over_usd"],
        "left_today_usd": round(budget["daily_cap_usd"] - budget["today_usd"] - budget["reserved_usd"], 2),
        "left_this_month_usd": round(budget["monthly_cap_usd"] - budget["month_usd"] - budget["reserved_usd"], 2),
    }


async def _change(ctx: Context, run_id: str, what: str, body: dict[str, Any], agreed: float | None,
                  cap_usd: float | None) -> dict[str, Any]:
    """Change a run once it's called with a price that covers what it costs now; until then, just say the price."""
    path = f"/pipelines/{quote(run_id, safe='')}/{what}"
    est = await (_api("POST", f"{path}/estimate", json=body) if body else _api("GET", f"{path}/estimate"))
    if agreed is not None and est["estimate_usd"] <= agreed:
        return _run(await _api("POST", path, json={**body, "cap_usd": cap_usd}), _base(ctx))
    return {**await _quote(est), "next": "Nothing has changed yet. Tell the user what it costs; if they agree, call this "
                                         f"again with confirm_cost_usd={est['estimate_usd']}."}


# ---------------------------------------------------------------- tools


@server.tool()
async def catalog(ctx: Context, kind: Literal["templates", "recipes", "models", "styles", "characters", "channels",
                                              "films", "scenes"] = "templates") -> list[dict[str, Any]]:
    """What the studio can make, and what the user has saved to make it with.

    templates: the easy way in, a recipe with most choices made. Each asks for `fields` (answers; a field with
    `choices` takes one of them) and `inputs` (media by key: an asset id, or a character's @handle for kind
    character; `optional` ones may be left out, and of `alternative` ones give exactly one).
    recipes: the run types, with the JSON schema of their input, for runs no template covers.
    models: what runs render with (id, what it makes, its modes).
    styles: picture styles; a `direction` takes one by its id as `style`.
    characters: saved characters, and the places, props, styles, voices and casts (groups) beside them. The handle goes
    in a prompt or a `character` input, `@handle:look` in a prompt for one of its looks; a character with a voice_id
    speaks in that voice when a run names none, and a voice_id also goes in a voice field.
    channels: series of Faceless episodes. For a new episode use the recipe faceless with channel_id and a topic: the
    channel's settings fill in the rest.
    films: Cinema Studio projects (get_film reads one). scenes: 3D blocking projects.
    """
    base = _base(ctx)
    if kind == "characters":
        return [{"handle": e["handle"], "name": e["name"], "kind": e["kind"], "description": e["description"],
                 "looks": [f"{e['handle']}:{look}" for look in e["looks"]], "members": [m["handle"] for m in e["members"]],
                 "voice_id": ((e["voice"] or {}).get("params") or {}).get("voice_id"), "picture": _media(e["cover"], base)}
                for e in await _api("GET", "/elements")]
    if kind == "channels":
        return await _api("GET", "/faceless/channels")
    if kind in ("films", "scenes"):
        counts = ("scenes", "shots", "shots_with_takes") if kind == "films" else ("objects",)
        return [{**{k: p[k] for k in ("id", "title", *counts, "updated_at")}, "picture": _media(p["cover"], base)}
                for p in await _api("GET", "/projects", params={"kind": "cinema" if kind == "films" else "jutsu3d"})]
    if kind == "templates":
        return [{k: t[k] for k in ("id", "name", "summary", "makes", "fields", "inputs")}
                for t in await _api("GET", "/templates")]
    if kind == "recipes":
        return await _api("GET", "/pipelines/recipes")
    if kind == "styles":
        return [{k: s[k] for k in ("id", "label", "category", "summary")}
                for s in (await _api("GET", "/director/library"))["styles"]]
    reg = await _api("GET", "/registry")
    return [{"id": m["id"], "name": m["name"], "makes": m["output_type"], "status": m["status"],
             "runnable": m["runnable"], "from_price_usd": m["from_price_usd"],
             "modes": [mode["id"] for mode in m["modes"]]} for m in reg["models"]]


@server.tool()
async def estimate_run(template_id: str | None = None, fields: dict[str, str] | None = None,
                       inputs: dict[str, str] | None = None, recipe: str | None = None,
                       recipe_input: dict[str, Any] | None = None, title: str | None = None,
                       cap_usd: float | None = None) -> dict[str, Any]:
    """What a run would cost, without starting it (free). Give a template_id with its fields and inputs, or a recipe
    with its recipe_input. cap_usd is the most the run may spend (defaults to the user's run cap).

    Returns the estimate in the mode in effect (mock costs nothing), what it would cost live, the modes, whether it
    may be billed (then ask the user first), whether start_run needs confirm_cost_usd, and what's left of today's and
    this month's caps.
    """
    body = await _run_body(template_id, fields, inputs, recipe, recipe_input, title, cap_usd)
    est = await _quote(await _api("POST", "/pipelines/estimate", json=body))
    needs = est["estimate_usd"] > est["confirm_over_usd"]
    return {**est, "needs_confirmation": needs, "confirm_cost_usd": est["estimate_usd"] if needs else None}


@server.tool()
async def start_run(ctx: Context, template_id: str | None = None, fields: dict[str, str] | None = None,
                    inputs: dict[str, str] | None = None, recipe: str | None = None,
                    recipe_input: dict[str, Any] | None = None, title: str | None = None,
                    cap_usd: float | None = None, confirm_cost_usd: float | None = None) -> dict[str, Any]:
    """Start a run (the same arguments as estimate_run). Only after the user agreed to the estimate when it says
    billed. Over the confirmation threshold it's refused unless confirm_cost_usd covers the current estimate."""
    body = await _run_body(template_id, fields, inputs, recipe, recipe_input, title, cap_usd)
    if confirm_cost_usd is not None:
        body["confirm_cost_usd"] = confirm_cost_usd
    return _run(await _api("POST", "/pipelines", json=body), _base(ctx))


@server.tool()
async def get_run(ctx: Context, run_id: str, details: bool = False) -> dict[str, Any]:
    """A run's status: steps done, what it's working on, what failed, its result with the files beside it (the clean
    version, captions, thumbnail) and the texts to post it with, and any review waiting for the user (waiting_for_you:
    answer with answer_review). A review's next_usd is what the steps right after it cost (later ones come on top; null
    when it can't be priced): tell the user before answering.
    details adds what the run was started with (`input`, which change_run changes) and every picture, clip and line it
    made with the words each was made from (`takes`, by the key redo_take takes)."""
    path, base = f"/pipelines/{quote(run_id, safe='')}", _base(ctx)
    raw = await _api("GET", path)
    run = _run(raw, base)
    if details:
        run["input"] = raw["input"]
        run["takes"] = [{"key": s["key"], "label": s["label"], "status": s["status"], "prompt": s["prompt"],
                         "media": [_media(a, base) for a in s["assets"]], "earlier": _media(s["earlier"], base)}
                        for s in raw["steps"] if s["kind"] == "generate"]
    for review in run["waiting_for_you"]:
        try:
            est = await _api("GET", f"{path}/checkpoints/{quote(review['key'], safe='')}/estimate")
        except ToolError:
            est = {}
        review["next_usd"] = est.get("estimate_usd")
    return run


@server.tool()
async def list_runs(ctx: Context, limit: int = 10,
                    status: Literal["running", "waiting", "succeeded", "failed", "canceled"] | None = None
                    ) -> list[dict[str, Any]]:
    """The latest runs, newest first."""
    params: dict[str, Any] = {"limit": max(1, min(limit, 50))}
    if status:
        params["status"] = status
    base = _base(ctx)
    return [{"id": r["id"], "title": r["title"], "recipe": r["recipe_name"], "status": r["status"],
             "spent_usd": r["spent_usd"], "created_at": r["created_at"], "result": _media(r.get("output_asset"), base)}
            for r in await _api("GET", "/pipelines", params=params)]


@server.tool()
async def answer_review(ctx: Context, run_id: str, key: str, choice: str, cap_usd: float | None = None) -> dict[str, Any]:
    """Answer a run's waiting review: `key` from waiting_for_you, `choice` one of its options' values (approve, or
    the picked take's id). Ask the user first; then the run goes on. Refused when what comes next doesn't fit in the
    run's cap: cap_usd raises this run's own cap, only when the user agreed to that."""
    path = f"/pipelines/{quote(run_id, safe='')}/checkpoints/{quote(key, safe='')}"
    return _run(await _api("POST", path, json={"choice": choice, "cap_usd": cap_usd}), _base(ctx))


@server.tool()
async def cancel_run(ctx: Context, run_id: str) -> dict[str, Any]:
    """Stop a run, when the user asks to. What it made stays, and retry_run goes on from there; a take the provider is
    already making may still be billed."""
    return _run(await _api("POST", f"/pipelines/{quote(run_id, safe='')}/cancel"), _base(ctx))


@server.tool()
async def retry_run(ctx: Context, run_id: str, confirm_cost_usd: float | None = None,
                    cap_usd: float | None = None) -> dict[str, Any]:
    """Go on with a failed or canceled run: what failed or never started is made, what's finished is kept. It only says
    what that costs until it's given confirm_cost_usd, the price the user agreed to. Refused when it doesn't fit in the
    run's cap: cap_usd raises this run's own cap, only when the user agreed to that."""
    return await _change(ctx, run_id, "retry", {}, confirm_cost_usd, cap_usd)


@server.tool()
async def change_run(ctx: Context, run_id: str, changes: dict[str, Any], confirm_cost_usd: float | None = None,
                     cap_usd: float | None = None) -> dict[str, Any]:
    """Change what a run was started with: `changes` holds the settings to replace, by their name in its input (see
    get_run with details), e.g. {"script": "..."} for an episode waiting for its script to be approved, or {"captions":
    false}. Only what that touches is made again. It only says what that costs until it's given confirm_cost_usd, the
    price the user agreed to. cap_usd raises this run's own cap, only when the user agreed to that."""
    run = await _api("GET", f"/pipelines/{quote(run_id, safe='')}")
    known = {r["id"]: r["input_schema"]["properties"] for r in await _api("GET", "/pipelines/recipes")}[run["recipe"]]
    if unknown := sorted(set(changes) - set(known)):  # the recipe would drop it without a word
        raise ToolError(f"This run has no setting called {', '.join(unknown)}. It has {', '.join(known)}.")
    return await _change(ctx, run_id, "revise", {"input": {**run["input"], **changes}}, confirm_cost_usd,
                         cap_usd)


@server.tool()
async def redo_take(ctx: Context, run_id: str, key: str, prompt: str | None = None, earlier: bool = False,
                    confirm_cost_usd: float | None = None, cap_usd: float | None = None) -> dict[str, Any]:
    """Make one finished take of a run again: a picture, a clip or a spoken line, by its `key` in get_run's takes (with
    details), or `post`, its posting texts. prompt gives it other words (the same as now if left out); earlier=true goes
    back to the take before this one instead, for free. What was made from it is made again too, and the rest is kept. It
    only says what that costs until it's given confirm_cost_usd, the price the user agreed to. cap_usd raises this run's own
    cap, only when the user agreed to that."""
    return await _change(ctx, run_id, f"steps/{quote(key, safe='')}/redo", {"prompt": prompt, "earlier": earlier},
                         confirm_cost_usd, cap_usd)


@server.tool()
async def get_film(film_id: str) -> dict[str, Any]:
    """A film (an id from catalog(kind="films")): its script, cast, settings, scenes of shots and cut. The cinema_*
    recipes work on it by this id and a shot's id (`key`, shot_key); what they make waits as takes of that shot, for the
    user to pick from in the studio."""
    film = await _film(film_id)
    return {"id": film["id"], "title": film["title"], "updated_at": film["updated_at"], **film["document"]}


@server.tool()
async def add_to_film(film_id: str, asset_id: str) -> dict[str, Any]:
    """Put a file of the library in a film: a clip as a shot of its own at the end, a picture as the opening frame of a new
    shot there, a sound on the cut's music, dialogue or effects track from the start. Returns the film."""
    film = await _film(film_id)
    asset = await _api("GET", f"/assets/{quote(asset_id, safe='')}")
    doc, name = film["document"], asset["title"] or ""
    # as the web app adds one (lib/cinema.ts:addOwn, lib/cut.ts:newSound)
    if asset["kind"] == "audio":
        made = (asset["metadata"] or {}).get("mode")
        track = "dialogue" if made in ("tts", "clone", "change", "dub") else "sfx" if made == "sfx" else "music"
        soft = {"volume": 0.6, "fade_in": 1, "fade_out": 2} if track == "music" else {}
        doc["cut"]["audio"].append({"track": track, "asset_id": asset["id"], "label": name[:120], **soft})
    elif asset["kind"] in ("image", "video"):
        if not doc["scenes"]:
            doc["scenes"].append({"shots": []})
        doc["scenes"][-1]["shots"].append({"action": name, "take_asset_id" if asset["kind"] == "video" else "hero_asset_id":
                                           asset["id"]})
    else:
        raise ToolError("A film takes pictures, clips and sounds.")
    await _api("PUT", f"/projects/{film['id']}", json={"version": film["version"], "document": doc,
                                                       "note": f"Added {name or 'a file'} from Claude"[:300]})
    return await get_film(film_id)


@server.tool()
async def find_media(ctx: Context, search: str | None = None,
                     kind: Literal["video", "image", "audio", "model3d", "splat"] | None = None,
                     source: Literal["upload", "generation"] | None = None, favorite: bool | None = None,
                     limit: int = 20) -> list[dict[str, Any]]:
    """The library, newest first: results and uploads with their links and ids (usable as run inputs). search finds files
    whose name, prompt, tags or saved character's name hold every word of it."""
    params: dict[str, Any] = {"limit": max(1, min(limit, 100))}
    params |= {k: v for k, v in {"q": search, "kind": kind, "source": source}.items() if v}
    if favorite is not None:
        params["favorite"] = str(favorite).lower()
    page = await _api("GET", "/assets", params=params)
    base = _base(ctx)
    return [{**(_media(a, base) or {}), "created_at": a["created_at"]} for a in page["items"]]


@server.tool()
async def spend() -> dict[str, Any]:
    """Today's and this month's spend against the caps, the confirmation threshold, and the modes in effect."""
    b = await _api("GET", "/budget")
    keys = ("today_usd", "month_usd", "reserved_usd", "daily_cap_usd", "monthly_cap_usd", "confirm_over_usd")
    return {**{k: b[k] for k in keys}, "mode": b["provider_mode"], "claude_mode": b["llm_mode"]}


@server.tool()
async def upload(ctx: Context, filename: str, content_base64: str) -> dict[str, Any]:
    """Add a picture, clip or sound to the library (to use as a run input). The same type rules as the studio's own
    uploads apply; here a file can be up to about 12 MB (its base64 must fit a 16 MB request)."""
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolError("content_base64 isn't valid base64") from exc
    asset = await _api("POST", "/uploads", files={"file": (filename, data)})
    return _media(asset, _base(ctx)) or {}


# ---------------------------------------------------------------- mounting


def hosts() -> set[str]:
    """The names the API answers to (main.py checks every request against them): this machine, and the host the web
    app is served from (on a server, its tailnet name, which `tailscale serve` passes on for the API too)."""
    return {"127.0.0.1", "localhost", "[::1]", urlsplit(get_settings().web_origin).hostname or "localhost"}


def _security() -> TransportSecuritySettings:
    """Host and Origin checks against DNS rebinding."""
    names = hosts()
    return TransportSecuritySettings(
        allowed_hosts=[*names, *(f"{h}:*" for h in names)],
        allowed_origins=[f"{s}://{h}{p}" for s in ("http", "https") for h in names for p in ("", ":*")])


class _Endpoint:
    """`/mcp`, handled by the session manager of the running app (a new one per lifespan: each runs once)."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await server.session_manager.handle_request(scope, receive, send)


route = Route("/mcp", endpoint=_Endpoint())


@asynccontextmanager
async def running() -> AsyncIterator[None]:
    server.streamable_http_app(stateless_http=True, json_response=True, transport_security=_security())
    async with server.session_manager.run():
        yield
