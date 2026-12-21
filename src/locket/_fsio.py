# GENERATED from panoply-lib/fsio.py (2e530f0) by sync.sh: edit the source and rerun sync.sh, never this copy.
"""fsio: whole-file writes and lock files for every Panoply piece.

`write_json` replaces a file whole or not at all and makes the rename durable; `lock_file`
holds an flock across a read-modify-write. A piece that must not follow a link at a path a
repository controls (Locket's store files) keeps its own writer: this one follows a
symlinked target on purpose, so a linked config keeps its link. POSIX only.
"""
import contextlib
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path


def write_json(p, obj, indent=2):
    """`obj` as JSON, written as `write_bytes` writes."""
    return write_bytes(p, (json.dumps(obj, indent=indent, ensure_ascii=False) + "\n").encode("utf-8"))


def write_bytes(p, data, mode=None):
    """Whole or not at all: a temporary file of its own beside the target, flushed to the
    disk, renamed over it, so neither a reader nor a second writer sees half a file. A
    symlinked file keeps its link (the file it points at is replaced). The file keeps its
    mode, or takes `mode` when given, else what a plain open() would have made."""
    target = Path(os.path.realpath(p))
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = target.stat().st_mode & 0o777
        except FileNotFoundError:
            mask = os.umask(0)
            os.umask(mask)
            mode = 0o666 & ~mask
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".", suffix=".tmp")
    try:
        try:
            f = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            if hasattr(fcntl, "F_FULLFSYNC"):   # macOS: fsync alone leaves it in the drive's cache
                with contextlib.suppress(OSError):
                    fcntl.fcntl(f.fileno(), fcntl.F_FULLFSYNC)
        os.chmod(tmp, mode)                 # mkstemp makes 0600
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):      # the rename itself, durable across a crash; a
        d = os.open(target.parent, os.O_RDONLY)   # filesystem that cannot sync a directory still renamed
        try:
            os.fsync(d)
        finally:
            os.close(d)
    return Path(p)


@contextlib.contextmanager
def lock_file(held, wait, timed_out):
    """Hold an exclusive flock on `held` for the block, waiting up to `wait` seconds, then
    raising `timed_out()`. Never opened through a link, since opening a planted one for
    writing would truncate its target. The file is never removed: flock releases with its
    holder, and deleting a held lock file would let a second process lock a fresh one."""
    held = Path(held)
    held.parent.mkdir(parents=True, exist_ok=True)
    # a planted link raises OSError (ELOOP) here, which a caller reports as it does a full disk
    fd = os.open(held, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        f = open(fd, "w")
    except BaseException:
        os.close(fd)
        raise
    with f:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise timed_out() from None
                time.sleep(0.05)
        yield


def _selftest():
    import stat
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        real = d / "real.json"
        real.write_text("{}")
        os.chmod(real, 0o640)
        link = d / "link.json"
        link.symlink_to(real)
        assert write_json(link, {"a": 1}) == link
        assert link.is_symlink() and json.loads(real.read_text()) == {"a": 1}
        assert stat.S_IMODE(real.stat().st_mode) == 0o640
        assert not [p for p in d.iterdir() if p.suffix == ".tmp"]
        raw = d / "raw.bin"
        write_bytes(raw, b"\xff\x00 not utf-8", mode=0o600)
        assert raw.read_bytes() == b"\xff\x00 not utf-8" and stat.S_IMODE(raw.stat().st_mode) == 0o600
        write_bytes(raw, b"again")                  # an existing file keeps its mode
        assert raw.read_bytes() == b"again" and stat.S_IMODE(raw.stat().st_mode) == 0o600
        victim = d / "victim"
        victim.write_text("keep")
        planted = d / "x.lock"
        planted.symlink_to(victim)
        try:
            with lock_file(planted, 1, lambda: TimeoutError("held")):
                raise AssertionError("locked through a link")
        except OSError:
            pass
        assert victim.read_text() == "keep"
        held = d / "y.lock"
        with lock_file(held, 0.1, lambda: TimeoutError("held")):
            assert stat.S_IMODE(held.stat().st_mode) == 0o600
    print("fsio selftest ok")


if __name__ == "__main__":
    _selftest()
