"""fal.ai adapter (queue API via the official `fal-client` SDK, except submit).

Route endpoints are fal endpoint ids such as `fal-ai/veo3.1/image-to-video`. fal serves status/result
under the base app id (`fal-ai/veo3.1`), which the SDK derives itself; job ids store `app::request_id`.
Inputs are uploaded to fal storage once per asset and the URL is reused while fresh.

Submit is one plain POST to the queue: the SDK retries a submit on any dropped connection, which can start the same
paid job several times (fal-client 1.0.3), and a submit whose outcome is unknown must never be resent.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import fal_client
import httpx

from studio.config import get_settings
from studio.domain.enums import ErrorClass
from studio.providers.base import (
    AmbiguousSubmitError,
    PollResult,
    ProviderAdapter,
    ProviderError,
    ResolvedMedia,
    SubmitResult,
)
from studio.providers.common import (
    classify_http,
    looks_like_moderation,
    require_key,
    route_outputs,
    staged_ref,
    submit_error,
    submit_failure,
)
from studio.registry.schema import Route

QUEUE_URL = "https://queue.fal.run/"
SUBMIT_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
UPLOAD_TTL = timedelta(days=7)  # conservative; fal keeps uploads longer, but we re-upload rather than risk a 404


def app_base(endpoint: str) -> str:
    parts = endpoint.split("/")
    if parts[0] in ("workflows", "comfy"):
        return "/".join(parts[:3])
    return "/".join(parts[:2])


class FalAdapter(ProviderAdapter):
    key = "fal"

    def __init__(self, client: Any | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = client
        self._client_key: str | None = None  # the key it was made with; None for a client passed in
        self._transport = transport

    @property
    def client(self) -> Any:
        key = get_settings().fal_key
        if self._client is None or self._client_key not in (None, key):  # a key saved in Settings since
            self._client = fal_client.AsyncClient(key=require_key("fal.ai", key))
            self._client_key = key
        return self._client

    def _error(self, exc: Exception, action: str) -> ProviderError:
        if isinstance(exc, fal_client.FalClientHTTPError):
            text = f"{exc.message} {exc.error_type or ''}".strip()
            cls = ErrorClass.moderation if looks_like_moderation(text) else classify_http(exc.status_code, text)
            return ProviderError(cls, f"fal.ai {action} failed ({exc.status_code}): {text[:800]}")
        if isinstance(exc, ProviderError):
            return exc
        return ProviderError(ErrorClass.transient, f"fal.ai {action} failed: {exc!r}")

    async def stage_inputs(self, route: Route, media: list[ResolvedMedia]) -> dict[str, Any]:
        async def upload(m: ResolvedMedia) -> tuple[str, datetime]:
            try:
                url = await self.client.upload_file(m.path)
            except Exception as exc:
                raise self._error(exc, "upload") from exc
            return url, datetime.now(UTC) + UPLOAD_TTL

        staged: dict[str, Any] = {}
        for m in media:
            staged.setdefault(m.role, []).append(await staged_ref(self.key, m, upload))
        return staged

    async def submit(self, route: Route, endpoint: str, payload: dict[str, Any], *, client_ref: str) -> SubmitResult:
        key = require_key("fal.ai", get_settings().fal_key)
        try:
            async with httpx.AsyncClient(timeout=SUBMIT_TIMEOUT, transport=self._transport) as c:
                r = await c.post(f"{QUEUE_URL}{endpoint}", json=payload, headers={"Authorization": f"Key {key}"})
        except httpx.HTTPError as exc:
            raise submit_failure("fal.ai", exc) from exc
        if r.status_code not in (200, 201, 202):
            raise submit_error("fal.ai", r)
        request_id = r.json().get("request_id")
        if not request_id:
            raise AmbiguousSubmitError(f"fal.ai accepted the request but returned no request id: {r.text[:300]}")
        return SubmitResult(job_id=f"{app_base(endpoint)}::{request_id}",
                            raw={"request_id": request_id, "endpoint": endpoint})

    async def poll(self, route: Route, job_id: str) -> PollResult:
        app, _, request_id = job_id.partition("::")
        try:
            status = await self.client.status(app, request_id, with_logs=True)
        except Exception as exc:
            raise self._error(exc, "status") from exc
        if isinstance(status, fal_client.Queued):
            return PollResult(status="queued", queue_position=status.position + 1, raw={"queue_position": status.position})
        if isinstance(status, fal_client.InProgress):
            return PollResult(status="running", raw={"logs": (status.logs or [])[-3:]})
        assert isinstance(status, fal_client.Completed)
        if status.error:
            text = f"{status.error} {status.error_type or ''}"
            cls = ErrorClass.moderation if looks_like_moderation(text) else ErrorClass.internal
            return PollResult(status="failed", error_class=cls, error_message=f"fal.ai: {text[:800]}",
                              usage=status.metrics or {})
        try:
            result = await self.client.result(app, request_id)
        except fal_client.FalClientHTTPError as exc:
            err = self._error(exc, "result")
            if exc.status_code in (400, 422):  # the job finished and was refused (a content check, a bad input)
                return PollResult(status="failed", error_class=err.error_class, error_message=err.message,
                                  usage=status.metrics or {})
            raise err from exc  # 401, 404: its result can't be read, so whether it ran stays open
        except Exception as exc:
            raise self._error(exc, "result") from exc
        outputs = route_outputs(result, route.output)
        if not outputs:
            if looks_like_moderation(str(result)):
                return PollResult(status="failed", error_class=ErrorClass.moderation,
                                  error_message="fal.ai returned no output (content filtered)")
            return PollResult(status="failed", error_class=ErrorClass.internal,
                              error_message=f"fal.ai returned no output at {route.output.path!r}")
        usage = dict(status.metrics or {})
        reported = (result.get("usage") or {}).get("cost") if isinstance(result, dict) else None
        if isinstance(reported, int | float):  # what this request cost at fal's list price (Nano Banana 3)
            usage["cost_usd"] = reported
        return PollResult(status="succeeded", progress=1.0, outputs=outputs, usage=usage,
                          raw={"result_keys": sorted(result) if isinstance(result, dict) else None})

    async def cancel(self, route: Route, job_id: str) -> bool:
        """Only a request still waiting in fal's queue is stopped for sure (200). A running one is just asked to stop
        (202) and may still finish and bill, which the SDK's cancel doesn't tell apart."""
        app, _, request_id = job_id.partition("::")
        try:
            async with httpx.AsyncClient(timeout=30, transport=self._transport) as c:
                r = await c.put(f"{QUEUE_URL}{app}/requests/{request_id}/cancel",
                                headers={"Authorization": f"Key {require_key('fal.ai', get_settings().fal_key)}"})
        except (httpx.HTTPError, ProviderError):
            return False
        return r.status_code == 200

