"""The wan-core worker (infra/runpod/wan-core/handler.py): its model files, and its results inline or in upload slots."""

from __future__ import annotations

import asyncio
import base64
import errno
import importlib.util
import io
import re
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests
import yaml

WORKER = Path(__file__).resolve().parents[4] / "infra" / "runpod" / "wan-core"


def worker_module(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(f"wan_core_{name}", WORKER / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setitem(sys.modules, "runpod", types.ModuleType("runpod"))  # the worker SDK isn't installed here
    return worker_module("handler")


def found(tmp_path: Path, name: str, size: int) -> dict:
    path = tmp_path / name
    path.write_bytes(b"v" * size)
    return {"node": "9", "filename": name, "kind": "video", "mime": "video/mp4", "path": path}


SLOT = {"url": "https://v3b.fal.media/files/up/slot?signature=s", "file_url": "https://v3b.fal.media/files/up/o.mp4"}


class Ok:
    def raise_for_status(self):
        pass


def test_every_result_goes_to_its_slot_by_default(handler, tmp_path, monkeypatch):
    # RunPod drops an inline result 30 minutes after the job; a slot keeps it a day
    puts = []
    monkeypatch.setattr(handler.requests, "put", lambda url, data, headers, timeout: puts.append(url) or Ok())
    [out] = handler.encode_outputs([found(tmp_path, "a.mp4", 1000)], [SLOT])
    assert puts == [SLOT["url"]] and out["url"] == SLOT["file_url"] and "data" not in out


def test_small_results_stay_inline_under_a_set_limit(handler, tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "INLINE_MB", 5)  # WAN_CORE_INLINE_MB=5, the default up to 0.4.0
    monkeypatch.setattr(handler.requests, "put", lambda *a, **k: pytest.fail("small outputs aren't uploaded"))
    [out] = handler.encode_outputs([found(tmp_path, "a.mp4", 1000)], [SLOT])
    assert base64.b64decode(out["data"]) == b"v" * 1000 and "url" not in out and out["bytes"] == 1000


def test_big_results_go_to_the_slot(handler, tmp_path, monkeypatch):
    puts = []

    def put(url, data, headers, timeout):
        puts.append((url, len(data.read()), headers["Content-Type"]))
        return Ok()

    monkeypatch.setattr(handler, "INLINE_MB", 0.001)  # 1 KB
    monkeypatch.setattr(handler, "MAX_OUTPUT_MB", 0.003)
    monkeypatch.setattr(handler.requests, "put", put)
    big, small = found(tmp_path, "big.mp4", 5000), found(tmp_path, "small.mp4", 500)
    out = handler.encode_outputs([small, big], [SLOT])
    assert puts == [(SLOT["url"], 5000, "video/mp4")]
    assert out[1]["url"] == SLOT["file_url"] and "data" not in out[1] and out[1]["bytes"] == 5000
    assert "data" in out[0] and "url" not in out[0]  # the small one still comes back inline


def test_a_failed_upload_falls_back_inline_when_it_fits(handler, tmp_path, monkeypatch):
    def put(*a, **k):
        raise requests.HTTPError("403 link expired")

    monkeypatch.setattr(handler, "INLINE_MB", 0.001)
    monkeypatch.setattr(handler.requests, "put", put)
    [out] = handler.encode_outputs([found(tmp_path, "a.mp4", 5000)], [SLOT])
    assert "data" in out and "url" not in out

    monkeypatch.setattr(handler, "MAX_OUTPUT_MB", 0.002)
    with pytest.raises(ValueError, match="its upload failed"):
        handler.encode_outputs([found(tmp_path, "b.mp4", 5000)], [SLOT])


def test_without_a_slot_the_inline_limit_still_holds(handler, tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "MAX_OUTPUT_MB", 0.002)
    with pytest.raises(ValueError, match="render a shorter or smaller clip"):
        handler.encode_outputs([found(tmp_path, "a.mp4", 5000)], None)


GRAPH = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "big.safetensors", "weight_dtype": "default"}},
         "2": {"class_type": "VAELoader", "inputs": {"vae_name": "tiny.safetensors"}}}


FILES = {"diffusion_models/big.safetensors": bytes(range(256)) * 41 + b"end", "vae/tiny.safetensors": b"ab",
         "vae/unused.safetensors": b"zz"}


@pytest.fixture
def models(handler, tmp_path, monkeypatch):
    """Three model files in models.yaml, two of which the graph names, and the worker's empty disk."""
    monkeypatch.setattr(handler, "MODELS", tmp_path / "volume")
    monkeypatch.setattr(handler, "COMFY_DIR", tmp_path / "comfyui")
    monkeypatch.setattr(handler, "COPY_READERS", 4)
    monkeypatch.setattr(handler, "CHUNK", 1024)
    fetch = worker_module("fetch_models")
    monkeypatch.setattr(fetch, "MANIFEST", tmp_path / "models.yaml")
    monkeypatch.setitem(sys.modules, "fetch_models", fetch)

    def listed(site: str, longer: int = 0) -> None:
        fetch.MANIFEST.write_text(yaml.safe_dump({"files": [
            {"folder": name.split("/")[0], "name": name.split("/")[1], "bytes": len(data) + longer, "url": f"{site}/{name}"}
            for name, data in FILES.items()]}))

    return listed


@pytest.fixture
def volume(handler, models, monkeypatch):
    """The files on a Global Volume, and nowhere else."""
    for name, data in FILES.items():
        (handler.MODELS / name).parent.mkdir(parents=True, exist_ok=True)
        (handler.MODELS / name).write_bytes(data)
    models("https://example.test")

    def gone(url, **kw):
        raise requests.HTTPError("404 Client Error")

    monkeypatch.setattr(handler.requests, "get", gone)


@pytest.fixture
def site(models):
    """Where the files were published: it gives parts of a file, like Hugging Face, or what `answers` says instead."""
    class Site(BaseHTTPRequestHandler):
        answers: list = []
        starts: list[int] = []

        def do_GET(self):
            data = FILES[self.path[1:]]
            first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
            answer = self.answers.pop() if self.answers else "part"
            self.starts.append(first)
            if answer == "whole":  # no parts here: all of it, whatever was asked for
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(b"x" * len(data))
            elif answer == 401:
                self.send_error(401)
            else:
                body = data[first:last + 1] if answer != "replaced" else b"x" * (last + 1 - first)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {first}-{last}/{len(data) + (answer == 'replaced')}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:len(body) // 2] if answer == "drop" else body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    models(f"http://127.0.0.1:{server.server_port}")
    yield Site
    server.shutdown()
    server.server_close()


def on_disk(handler) -> dict[str, bytes]:
    disk = handler.COMFY_DIR / "models"
    return {p.relative_to(disk).as_posix(): p.read_bytes() for p in disk.rglob("*") if p.is_file()}


NAMED = {name: data for name, data in FILES.items() if "unused" not in name}  # and so no .part left


def test_a_graphs_model_files_are_downloaded_whole_and_only_once(handler, site):
    handler.copy_models(GRAPH)  # there's no volume at all
    assert on_disk(handler) == NAMED
    asked = len(site.starts)
    handler.copy_models(GRAPH)  # the next take on this worker reads what's there
    assert len(site.starts) == asked == 6  # four parts of the big file, a byte each of the tiny one


def test_a_download_that_drops_goes_on_from_there(handler, site, monkeypatch):
    monkeypatch.setattr(handler.time, "sleep", lambda s: None)
    site.answers += ["drop"] * 3
    handler.copy_models(GRAPH)
    assert on_disk(handler) == NAMED
    step = len(FILES["diffusion_models/big.safetensors"]) // 4 + 1
    assert sorted(s % step for s in site.starts)[-3:] == [1024] * 3  # past the chunk that had come through


@pytest.mark.parametrize("answer", [401, "whole", "replaced"])
def test_a_file_that_cant_be_downloaded_comes_from_the_volume(handler, site, monkeypatch, answer):
    monkeypatch.setattr(handler.time, "sleep", lambda s: pytest.fail("waited for nothing"))
    site.answers += [answer] * 100
    with pytest.raises(OSError, match=r"401|no parts"):  # and without a volume, the reason is what you're told
        handler.copy_models(GRAPH)
    assert not on_disk(handler)
    for name, data in FILES.items():
        (handler.MODELS / name).parent.mkdir(parents=True, exist_ok=True)
        (handler.MODELS / name).write_bytes(data)
    handler.copy_models(GRAPH)
    assert on_disk(handler) == NAMED


def test_the_hugging_face_token_goes_nowhere_else(handler, monkeypatch):
    sent = {}

    def get(url, headers, **kw):
        sent[url] = headers.get("Authorization")
        raise requests.HTTPError("stop here")

    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setattr(handler.requests, "get", get)
    for url in ("https://huggingface.co/a/b", "https://huggingface.co.example.test/a/b"):
        with pytest.raises(requests.HTTPError):
            next(handler.from_web(url, 1)(0, 1))
    assert sent == {"https://huggingface.co/a/b": "Bearer test-token", "https://huggingface.co.example.test/a/b": None}


def test_a_file_that_stops_short_is_never_left_as_a_model(handler, volume, models):
    size = len(FILES["diffusion_models/big.safetensors"])
    models("https://example.test", longer=100)  # the list says more than the file gives
    with pytest.raises(OSError, match=f"got {size} of {size + 100}"):
        handler.copy_models(GRAPH)
    assert not on_disk(handler)


def read_with(handler, monkeypatch, reader: type[io.FileIO]) -> None:
    monkeypatch.setattr(handler, "open", lambda path, mode, buffering=-1: reader(path) if mode == "rb"
                        else open(path, mode, buffering), raising=False)


@pytest.mark.parametrize("code, refusals", [(errno.ENOMEM, 3), (errno.EIO, 3), (errno.ENOMEM, 10**6), (errno.ENOSPC, 1)])
def test_a_refused_read_is_tried_again_at_its_place_but_not_forever(handler, volume, monkeypatch, code, refusals):
    # a Global Volume's client (GeeseFS) refuses reads while the parts together have too much on the way
    left, clock = iter(range(refusals)), [0.0]

    class Refusing(io.FileIO):
        def read(self, size=-1):
            data = super().read(size)  # a read that fails may still move the position
            if self.tell() > 1024 and next(left, None) is not None:
                raise OSError(code, "refused")
            return data

    read_with(handler, monkeypatch, Refusing)
    monkeypatch.setattr(handler, "time", types.SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s)))
    if refusals == 3:
        handler.copy_models(GRAPH)
        assert on_disk(handler) == NAMED and next(left, None) is None
    else:  # never let up, or an error that waiting can't fix
        with pytest.raises(OSError, match="refused"):
            handler.copy_models(GRAPH)
        assert (clock[0] > 60) == (refusals > 1)


def test_a_part_that_fails_stops_the_others(handler, volume, monkeypatch):
    class FirstFails(io.FileIO):
        def read(self, size=-1):
            if self.tell() == 0:
                raise OSError(errno.ENOTCONN, "volume gone")
            time.sleep(0.01)  # a byte at a time: the other parts would need 26 s
            return super().read(1)

    read_with(handler, monkeypatch, FirstFails)
    started = time.monotonic()
    with pytest.raises(OSError, match="volume gone"):
        handler.copy_models(GRAPH)
    assert time.monotonic() - started < 10


async def test_a_take_canceled_while_its_models_copy_is_never_queued(handler, volume, monkeypatch):
    copying, go_on, done, calls, results = threading.Event(), threading.Event(), threading.Event(), [], []
    run = handler.run_workflow
    monkeypatch.setattr(handler, "copy_models", lambda workflow: copying.set() or go_on.wait(5))
    monkeypatch.setattr(handler, "wait_for_comfy", lambda: None)
    monkeypatch.setattr(handler, "comfy", lambda method, path, **kw: calls.append(path) or Ok())
    monkeypatch.setattr(handler, "run_workflow", lambda *a: results.append(run(*a)) or done.set())
    task = asyncio.create_task(handler.handler({"id": "job", "input": {"workflow": GRAPH}}))
    assert await asyncio.to_thread(copying.wait, 5)
    task.cancel()  # what RunPod's SDK does when the job is canceled; the copy goes on in its thread
    with pytest.raises(asyncio.CancelledError):
        await task
    go_on.set()
    assert await asyncio.to_thread(done.wait, 5)
    assert "canceled" in results[0]["error"] and "/prompt" not in calls
