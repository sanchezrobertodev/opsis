"""The wan-core worker (infra/runpod/wan-core/handler.py): its model files, and its results inline or in upload slots."""

from __future__ import annotations

import asyncio
import base64
import errno
import importlib.util
import io
import sys
import threading
import time
import types
from pathlib import Path

import pytest
import requests

HANDLER = Path(__file__).resolve().parents[4] / "infra" / "runpod" / "wan-core" / "handler.py"


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setitem(sys.modules, "runpod", types.ModuleType("runpod"))  # the worker SDK isn't installed here
    spec = importlib.util.spec_from_file_location("wan_core_handler", HANDLER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


@pytest.fixture
def volume(handler, tmp_path, monkeypatch):
    """A Global Volume with three model files, two of which the graph names, and the worker's empty disk."""
    monkeypatch.setattr(handler, "MODELS", tmp_path / "volume")
    monkeypatch.setattr(handler, "COMFY_DIR", tmp_path / "comfyui")
    monkeypatch.setattr(handler, "COPY_READERS", 4)
    files = {"diffusion_models/big.safetensors": bytes(range(256)) * 41 + b"end", "vae/tiny.safetensors": b"ab",
             "vae/unused.safetensors": b"zz"}
    for name, data in files.items():
        (tmp_path / "volume" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "volume" / name).write_bytes(data)
    return files


def test_a_graphs_model_files_are_copied_whole_and_only_once(handler, volume):
    handler.copy_models(GRAPH)
    disk = handler.COMFY_DIR / "models"
    copied = {p.relative_to(disk).as_posix(): p.read_bytes() for p in disk.rglob("*") if p.is_file()}
    assert copied == {name: data for name, data in volume.items() if "unused" not in name}  # and no .part left

    (handler.MODELS / "vae/tiny.safetensors").write_bytes(b"changed")
    handler.copy_models(GRAPH)  # the next take on this worker reads what's there
    assert (disk / "vae/tiny.safetensors").read_bytes() == b"ab"


def test_a_file_that_stops_short_is_never_left_as_a_model(handler, volume, monkeypatch):
    size = len(volume["diffusion_models/big.safetensors"])
    real = Path.stat

    def longer(self, **kw):  # the listing says more than the file gives
        st = real(self, **kw)
        return types.SimpleNamespace(st_size=st.st_size + 100, st_mode=st.st_mode) if self.name == "big.safetensors" else st

    monkeypatch.setattr(Path, "stat", longer)
    with pytest.raises(OSError, match=f"copied {size} of {size + 100}"):
        handler.copy_models(GRAPH)
    assert not list((handler.COMFY_DIR / "models" / "diffusion_models").iterdir())


def read_with(handler, monkeypatch, reader: type[io.FileIO]) -> None:
    monkeypatch.setattr(handler, "open", lambda path, mode, buffering=-1: reader(path) if mode == "rb"
                        else open(path, mode, buffering), raising=False)


@pytest.mark.parametrize("code, refusals", [(errno.ENOMEM, 3), (errno.EIO, 3), (errno.ENOMEM, 1000), (errno.ENOSPC, 1)])
def test_a_refused_read_is_tried_again_at_its_place_but_not_forever(handler, volume, monkeypatch, code, refusals):
    # a Global Volume's client (GeeseFS) refuses reads while the parts together have too much on the way
    class Refusing(io.FileIO):
        refused = 0

        def read(self, size=-1):
            data = super().read(size)  # a read that fails may still move the position
            if self.refused < refusals:
                self.refused += 1
                raise OSError(code, "refused")
            return data

    read_with(handler, monkeypatch, Refusing)
    monkeypatch.setattr(handler.time, "sleep", lambda s: None)
    if refusals == 3:
        handler.copy_models(GRAPH)
        for name in ("diffusion_models/big.safetensors", "vae/tiny.safetensors"):
            assert (handler.COMFY_DIR / "models" / name).read_bytes() == volume[name]
    else:  # never let up, or an error that waiting can't fix
        with pytest.raises(OSError, match="refused"):
            handler.copy_models(GRAPH)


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
