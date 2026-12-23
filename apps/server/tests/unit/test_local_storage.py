import os
import time

from studio.storage.local import LocalDiskStorage


def test_a_moved_file_counts_as_new(tmp_path):
    """offsite.sh sends files newer than its last run, so a file moved in must not keep the time it was written."""
    store = LocalDiskStorage(tmp_path / "media")
    src = store.root / "tmp" / "take.mp4"
    src.write_bytes(b"x")
    old = time.time() - 3600
    os.utime(src, (old, old))
    store.put_file("u/1/take.mp4", src, move=True)
    assert store.path_for("u/1/take.mp4").stat().st_mtime > old + 3000
