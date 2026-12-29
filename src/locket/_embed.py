# GENERATED from panoply-lib/embed.py (a624286) by sync.sh: edit the source and rerun sync.sh, never this copy.
"""embed: the embedder ladder the Panoply's pieces share.

Ranks text by meaning on whatever this machine can serve, in order: ollama as it
stands, ollama started by us, onnxruntime in-process. A piece that finds none falls
back to its own word-overlap ranking and says so; nothing that must succeed may
depend on an embedder answering.

Settings are module attributes, read on every call, so a caller changes them on
this module (or inside `settings(...)`, which restores them), never on a copy it
imported by name: after `from embed import TIMEOUT`, or through a module that
re-exports it, an assignment rebinds only the importer's name and is silently ignored
here. Use `settings(...)` or assign on this module itself. The MEMFIND_ environment variables keep that spelling because
hooks and user profiles already set them.

EmbeddingGemma 2 was chosen by benchmark over `nomic-embed-text`, which had beaten
Apple's NLEmbedding: on 80 paraphrase queries over a memory store it ranked the owning
file first 0.86 against 0.68, and separated paraphrases from register-matched
negatives at 0.945 against 0.906. Its task prompts and Matryoshka truncation both
scored lower, so text goes in bare at full width. Do not rebuild that comparison
without register-matched negatives; easy ones measure topic.
"""
import contextlib
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

try:
    from . import _settings as _pieces_settings, _web as web
except ImportError:
    try:
        import _settings as _pieces_settings
        import _web as web
    except ImportError:
        import settings as _pieces_settings
        import web

# The shipped values; apply_config falls back to these, so they live in one place.
SHIPPED = {"model": "embeddinggemma-2:270m", "ollama_host": "http://127.0.0.1:11434", "autostart": True}
OLLAMA = web.ollama_base(os.environ.get("OLLAMA_HOST") or SHIPPED["ollama_host"])
MODEL = os.environ.get("MEMFIND_MODEL", SHIPPED["model"])   # needs ollama 0.36+
# The same model in-process: its ONNX export run by onnxruntime, no server. It matches
# ollama's bf16 tag at cosine 0.9999 and the default 4-bit tag at about 0.99, which
# ranks the same; the cache tags differ, so an index built on one rung is rebuilt by
# the other. Pinned to a revision, because a re-export moves
# every vector. fastembed cannot run it: the graph also requires image, video and audio
# feature inputs, which its text pipeline never supplies.
ONNX_PIN = ("onnx-community/embeddinggemma-2-ONNX", "daa72c51243991dfcaf9f9137d2c573d8f7790c0")
ONNX_MODEL = os.environ.get("MEMFIND_ONNX_MODEL", ONNX_PIN[0])
ONNX_REVISION = os.environ.get("MEMFIND_ONNX_REVISION", ONNX_PIN[1])
ONNX_FILE = "onnx/model_quantized.onnx"   # 314MB with its _data; fp16 is 542MB for the same ranking
# sha256 of each file at ONNX_PIN, checked only while ONNX_MODEL and ONNX_REVISION are the
# pin: a file is kept only when it matches, so a download cut short is fetched again rather
# than read as weights. Another export or revision has other digests and goes unchecked; its
# repo's API lists them (`?blobs=true`, `lfs.sha256`) for whoever moves the pin.
ONNX_SHA256 = {
    "tokenizer.json": "4d777ef5bdc1aa36227abdfb77c3e49e7b9c892d16e1b6bda41c393504828be4",
    "onnx/model_quantized.onnx": "d06edd601f851c633a2519304cbeb8dc6170d7ceb61b436625c17fb9b6e74953",
    "onnx/model_quantized.onnx_data": "278a7ff1248c3618e4bd11a607fc54f7bdc7778854230f3956d3f86bd9db4f3b",
}
# Bytes of each file at ONNX_PIN, from the same API (`?blobs=true`, `size`). A download stops the moment it
# passes its file's size, so a hostile or runaway body cannot fill the disk before the digest
# refuses it; an unpinned file stops at MODEL_FILE_CAP instead.
ONNX_BYTES = {
    "tokenizer.json": 32_170_510,
    "onnx/model_quantized.onnx": 495_165,
    "onnx/model_quantized.onnx_data": 313_724_928,
}
MODEL_FILE_CAP = 4 << 30
# A model download that averages under SPEED_FLOOR bytes per SPEED_WINDOW seconds stops: the
# socket timeout counts per read, so a server dripping a byte at a time would otherwise hold
# a hook for as long as it likes. Any working link clears it; a slower one places the files
# by hand (manual_fetch_help). A caller on a clock also passes PANOPLY_DEADLINE (see web).
# Without one, a server holding exactly the floor keeps a pinned file coming for about three
# days: accepted, since it takes a compromised host or broken TLS, and any fixed wall cap
# long enough for a slow honest link bounds little.
SPEED_FLOOR = 64 << 10
SPEED_WINDOW = 60
EMBED_CHARS = 2000      # a text is cut here before embedding, on either backend
ONNX_BATCH = 32         # a batch pads to its longest member
# Start `ollama serve` ourselves when the binary is present and the port is closed:
# the weights are usually on disk and only the server is missing. A hook turns this
# off, because a spawn does not fit a ten-second budget.
AUTOSTART = os.environ.get("MEMFIND_NO_AUTOSTART") != "1"
BATCH = 64
TIMEOUT = 600           # a full index build is minutes; callers on a clock lower it
def _find_venv():
    """The in-process rung's venv, one per machine and shared by every piece: PANOPLY_VENV,
    then whichever of ~/.panoply/venv and ~/.locket/venv exists (a Locket installed before
    the shared venv made the second), else the first, which is where the setup message tells a user to make it. PEP 668 refuses `pip install`
    into a Homebrew or distro Python, so the extra lives in a venv, and its site-packages
    import only under the Python minor version that made it: every piece's formula
    depends on the same python@3.x, which is what makes sharing it work."""
    if os.environ.get("PANOPLY_VENV"):
        return Path(os.environ["PANOPLY_VENV"]).expanduser()
    home = Path.home()
    for p in (home / ".panoply/venv", home / ".locket/venv"):
        if p.is_dir():
            return p
    return home / ".panoply/venv"


VENV = _find_venv()


# The keys of an `embed` section in ~/.panoply/config.json, at the top level or in a piece's
# own section (settings.py). Each maps to the module setting it sets and the environment
# variables that override it, since a variable set for one shell or one test must still win
# over a file every process reads.
CONFIG_KEYS = {
    "model": ("MODEL", ("MEMFIND_MODEL",)),
    "ollama_host": ("OLLAMA", ("OLLAMA_HOST",)),
    "autostart": ("AUTOSTART", ("MEMFIND_NO_AUTOSTART",)),
    "venv": ("VENV", ("PANOPLY_VENV",)),
}


def _file_venv(raw):
    """A venv path from a file, or None: it must expand and be absolute, because a hook
    resolves a relative path against whatever directory it runs in. `~nouser/x` raises
    RuntimeError on expansion, and a bad file must never stop a hook."""
    try:
        p = Path(raw).expanduser()
    except (RuntimeError, OSError, ValueError):
        return None
    return p if p.is_absolute() else None


def usable(key, section):
    """Whether `section` holds a value for `key` that may take effect."""
    v = section.get(key)
    return (isinstance(v, bool if key == "autostart" else str) and v != ""
            and (key != "venv" or _file_venv(v) is not None))


def apply_config(section=None):
    """Set MODEL, OLLAMA, AUTOSTART and VENV from `embed` settings, under the environment:
    a variable wins, then the settings, then the shipped value (VENV's shipped value is
    whichever default venv exists). `section` is one dict, labelled "file", or a list of
    (label, dict) layers, highest first, as settings.layers returns them. Returns
    {key: (value, source)}, the source being "default", a layer's label or "env NAME",
    which is what `configure` shows. A key absent from a layer, or present with the wrong
    type, falls to the next layer: a bad file must never stop a hook, and the piece's own
    check reports it. Clears the resolved backend, since a new model or host is a new space."""
    global _ACTIVE
    layers = section if isinstance(section, list) else [("file", section)]
    layers = [(label, s) for label, s in layers if isinstance(s, dict)]
    g, out = globals(), {}
    for key, (name, env) in CONFIG_KEYS.items():
        # MEMFIND_NO_AUTOSTART counts only as "1", the one value it has ever meant
        set_by = next((v for v in env if (os.environ.get(v) == "1" if key == "autostart" else os.environ.get(v))), None)
        if set_by:
            raw = os.environ[set_by]
            value = (raw != "1") if key == "autostart" else Path(raw).expanduser() if key == "venv" else raw
            src = f"env {set_by}"
        elif hit := next(((label, s[key]) for label, s in layers if usable(key, s)), None):
            value = _file_venv(hit[1]) if key == "venv" else hit[1]
            src = hit[0]
        else:
            value = _find_venv() if key == "venv" else SHIPPED[key]
            src = "default"
        if key == "ollama_host":            # `localhost:11434` is a form ollama takes and urllib does not
            value = web.ollama_base(value)
        g[name] = value
        out[key] = (value, src)
    _ACTIVE = None
    return out

# Every piece that ranks through the venv, by its command: the pieces that keep settings.
VENV_USERS = _pieces_settings.PIECES


def shared_venv(me):
    """What `<me> uninstall` may do with the shared venv: (path, others). `path` is the
    venv when it exists at a default location, None when there is none or the user named
    it (PANOPLY_VENV), which leaves it theirs to remove. `others` are the
    pieces whose command is still on PATH, and any one of them means keep it. PATH is
    probed rather than a list of users kept, because `brew uninstall` runs none of a
    piece's code and such a list would go stale; the miss is a piece on a PATH this
    shell lacks, whose ranking then falls back down the ladder and says so."""
    others = [n for n in VENV_USERS if n != me and shutil.which(n)]
    named = os.environ.get("PANOPLY_VENV")
    home = Path.home()
    ours = VENV in (home / ".panoply/venv", home / ".locket/venv")
    return (VENV if VENV.is_dir() and ours and not named and not others else None), others

_ACTIVE = None          # ("ollama", MODEL) | ("onnx", ONNX_MODEL), once resolved
_ONNX = None            # (session, tokenizer, key), loaded once per process


SETTINGS = ("OLLAMA", "MODEL", "ONNX_MODEL", "ONNX_REVISION", "AUTOSTART", "TIMEOUT", "VENV",
            "_ACTIVE", "EMBED_CHARS", "BATCH", "ONNX_BATCH")


@contextlib.contextmanager
def settings(**kw):
    """Set module settings for a block and restore them after, resolved backend
    included: `with embed.settings(TIMEOUT=8, AUTOSTART=False): ...`."""
    g = globals()
    unknown = [k for k in kw if k not in SETTINGS]
    if unknown:
        raise KeyError(f"not an embed setting: {', '.join(unknown)}")
    saved = {k: g[k] for k in dict.fromkeys((*kw, "_ACTIVE"))}
    g.update(kw)
    try:
        yield
    finally:
        g.update(saved)


def tag(backend):
    """The cache tag a backend writes, so an index says which space it is in."""
    return MODEL if backend == "ollama" else f"onnx:{ONNX_MODEL}@{ONNX_REVISION[:12]}"


def reset():
    """Forget the resolved backend, so the next call resolves it again."""
    global _ACTIVE
    _ACTIVE = None


def _open(req, timeout, follow=None, deadline=None):
    """web's client: environment proxies only (see web), no redirect followed except on a
    download whose files are checked by digest, and the socket cut when `deadline` passes."""
    return web.open_url(req, timeout, deadline=deadline, follow=follow)


def _ollama_up(timeout=1.5):
    try:
        with _open(f"{OLLAMA}/api/tags", timeout):
            return True
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):   # the last, a port that is no number
        return False


def _ollama_autostart():
    """Spawn `ollama serve` detached and wait for the port; True if it came up."""
    import shutil
    import subprocess
    exe = shutil.which("ollama")
    try:
        url = urllib.parse.urlsplit(OLLAMA)    # by host, never prefix: 127.0.0.1.example.com is not this machine
    except ValueError:
        return False
    if not exe or url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        # it listens where we dial: a bind-all OLLAMA_HOST passed on would open it to the network
        subprocess.Popen([exe, "serve"], env={**os.environ, "OLLAMA_HOST": OLLAMA}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    for _ in range(16):                      # up to ~8s
        time.sleep(0.5)
        if _ollama_up():
            return True
    return False


def _embed_ollama(texts, quiet):
    out = []
    for i in range(0, len(texts), BATCH):
        chunk = [t.replace("\n", " ")[:EMBED_CHARS] for t in texts[i:i + BATCH]]
        req = urllib.request.Request(
            f"{OLLAMA}/api/embed",
            data=json.dumps({"model": MODEL, "input": chunk}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with _open(req, TIMEOUT) as r:
                got = json.load(r)["embeddings"]
            # Checked per batch: a short batch and a long one can sum to the right total
            # and pass embed()'s whole-run check with every vector after them misaligned.
            if len(got) != len(chunk):
                raise RuntimeError(f"the ollama embedder returned {len(got)} vectors for {len(chunk)} texts")
            out.extend(got)
        except urllib.error.HTTPError as e:
            # ollama answers a model it does not hold with 404
            if e.code == 404:
                raise RuntimeError(f"model {MODEL!r} not available; run: ollama pull {MODEL}  "
                                   "(an ollama older than 0.36 refuses the pull: upgrade it first)") from None
            raise RuntimeError(f"ollama at {OLLAMA} answered {e.code} ({e.reason})") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"cannot reach ollama at {OLLAMA} ({e.reason})") from None
        except KeyError:
            raise RuntimeError(f"ollama at {OLLAMA} returned no embeddings for {MODEL!r}") from None
        if not quiet and len(texts) > BATCH:
            print(f"\r  embedding {min(i + BATCH, len(texts))}/{len(texts)}", end="", file=sys.stderr)
    if not quiet and len(texts) > BATCH:
        print(file=sys.stderr)
    return out


def _add_venv():
    """Put VENV's site-packages on sys.path, so a system interpreter can import
    onnxruntime and tokenizers. site-packages is version-pinned and a compiled wheel from another
    version will not import. Silent where the venv is absent."""
    sp = VENV / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    if sp.is_dir() and str(sp) not in sys.path:
        import site
        site.addsitedir(str(sp))


def venv_mismatch():
    """The Python versions the shared venv was built for, when none is the running one: its
    packages are then invisible here and the in-process rung is silently absent. Empty when the
    venv is absent or matches."""
    if not (VENV / "lib").is_dir():
        return []
    built = sorted(p.name for p in (VENV / "lib").glob("python3.*")    # never a free-threaded 3.Nt
                   if re.fullmatch(r"python3\.\d+", p.name) and (p / "site-packages").is_dir())
    running = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return [] if running in built else built


def _import_onnx():
    """(onnxruntime, tokenizers, numpy), from the interpreter or the shared venv."""
    try:
        import numpy, onnxruntime, tokenizers
    except ImportError:
        _add_venv()
        import numpy, onnxruntime, tokenizers   # raises ImportError again if truly absent
    return onnxruntime, tokenizers, numpy


def model_dir():
    """Where the ONNX model lives: inside the venv, so the venv's removal takes it too."""
    return VENV / "models" / f"{ONNX_MODEL.replace('/', '--')}@{ONNX_REVISION[:12]}"


MODEL_FILES = ("tokenizer.json", ONNX_FILE, ONNX_FILE + "_data")


def model_missing():
    """The model files not yet in `model_dir()`, empty once the in-process rung can load."""
    return [rel for rel in MODEL_FILES if not (model_dir() / rel).exists()]


def manual_fetch_help():
    """How to place the model by hand where huggingface.co is unreachable (an egress
    allowlist), fetching on any machine that can reach it. A placed file is used as is."""
    pairs = "\n".join(f"    https://huggingface.co/{ONNX_MODEL}/resolve/{ONNX_REVISION}/{rel}\n"
                      f"      -> {model_dir() / rel}" for rel in MODEL_FILES)
    return (f"huggingface.co unreachable? Download each file on any machine that can reach it,\n"
            f"  then place it at the path beside it, subdirectories included:\n{pairs}\n"
            f"  or use ollama instead, which pulls from its own registry:  ollama pull {MODEL}")


def _stream(r, f, h, rel, limit, deadline=None, clock=time.monotonic):
    """Copy the body `r` into the file `f` and the hash `h`. Raises RuntimeError when it
    declares or passes `limit` bytes, ends short of what it declared, or averages under
    SPEED_FLOOR per SPEED_WINDOW, and TimeoutError when `deadline` passes. read1 returns
    what has arrived rather than waiting for a full block, so a drip reaches every check."""
    declared = (getattr(r, "headers", None) or {}).get("Content-Length")
    declared = int(declared) if declared and declared.isascii() and declared.isdigit() and len(declared) < 20 else None
    if declared is not None and declared > limit:
        raise RuntimeError(f"{rel} declares {declared} bytes, past its {limit}; it was not fetched")
    read = r.read1 if hasattr(r, "read1") else r.read     # urllib's responses have read1; read is for fakes
    got, since, start = 0, 0, clock()
    while True:
        if deadline:
            deadline.check(f"fetching {rel}")
        try:
            block = read(1 << 20)
        except (OSError, http.client.HTTPException):
            if deadline:
                deadline.check(f"fetching {rel}")   # a socket cut at the deadline fails as a broken pipe
            raise
        if not block:
            break
        got += len(block)
        if got > limit:
            raise RuntimeError(f"{rel} ran past {limit} bytes and was dropped; the next use fetches it again")
        h.update(block)
        f.write(block)
        since += len(block)
        elapsed = clock() - start
        if elapsed >= SPEED_WINDOW:
            if since < SPEED_FLOOR * elapsed / SPEED_WINDOW:
                raise RuntimeError(f"{rel} arrived at under {SPEED_FLOOR >> 10} KiB a minute, so the "
                                   "download stopped; the next use tries again\n" + manual_fetch_help())
            since, start = 0, clock()
    if deadline:
        deadline.check(f"fetching {rel}")       # a socket cut at the deadline reads as the end
    if declared is not None and got != declared:
        raise RuntimeError(f"{rel} ended at {got} of {declared} bytes; the next use fetches it again")


def _sweep_parts(d):
    """Remove the part files under `d` whose writer has exited: a fetch killed by SIGKILL
    never reaches its own unlink. A part whose process is alive may be a parallel first use
    still writing, so it stays; a pid since reused by another process only delays its sweep."""
    for part in d.rglob("*.part.*"):
        pid = part.name.rpartition(".part.")[2]
        if not (pid.isascii() and pid.isdigit() and 0 < int(pid) < 1 << 31) or int(pid) == os.getpid():
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            part.unlink(missing_ok=True)
        except OSError:
            pass                                # alive under another user, or unreadable: leave it


def _fetch_model(quiet):
    """Download the pinned model once, keeping each file only when its sha256 matches,
    so a download cut short is fetched again rather than read as weights. Each file stops
    past its size (MODEL_FILE_CAP for an unpinned model, whose files go unverified), below
    the speed floor, or at the caller's PANOPLY_DEADLINE; `_stream` holds those checks.
    Each process writes its own part file and `os.replace` lands it, so two first uses at
    once (hooks fire in parallel) neither truncate each other nor fail on a vanished name.
    Files go to a plain directory, never Hugging Face's symlinked cache, because onnxruntime
    refuses external weights that resolve outside the model file's own directory."""
    import hashlib
    d = model_dir()
    if d.is_dir():
        try:
            _sweep_parts(d)
        except OSError:
            pass                                # a sweep that fails costs disk, never the fetch
    budget = web.Deadline()                     # PANOPLY_DEADLINE only, one for every file
    deadline = budget if budget.end is not None else None
    for rel in MODEL_FILES:
        dst = d / rel
        if dst.exists():
            continue
        url = f"https://huggingface.co/{ONNX_MODEL}/resolve/{ONNX_REVISION}/{rel}"
        part = dst.with_name(f"{dst.name}.part.{os.getpid()}")
        if not quiet:
            print(f"  fetching {rel} from {ONNX_MODEL} (once)", file=sys.stderr)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            pinned = (ONNX_MODEL, ONNX_REVISION) == ONNX_PIN
            want = ONNX_SHA256.get(rel) if pinned else None
            limit = ONNX_BYTES.get(rel, MODEL_FILE_CAP) if pinned else MODEL_FILE_CAP
            h = hashlib.sha256()
            with _open(url, TIMEOUT, follow="any", deadline=deadline) as r, open(part, "wb") as f:
                _stream(r, f, h, rel, limit, deadline)
            if want and h.hexdigest() != want:
                raise RuntimeError(f"{rel} arrived incomplete or altered (sha256 {h.hexdigest()[:12]}, "
                                   f"expected {want[:12]}); the next use fetches it again")
            os.replace(part, dst)
        except RuntimeError:
            part.unlink(missing_ok=True)
            raise
        # OSError covers URLError, web's Redirected and Inward, and timeouts; HTTPException a
        # connection dropped mid-body (IncompleteRead); ValueError a malformed URL.
        except (OSError, http.client.HTTPException, ValueError) as e:
            part.unlink(missing_ok=True)
            late = ("the command that asked runs on a deadline (PANOPLY_DEADLINE); run it again "
                    "from a terminal to fetch the model once\n") if deadline and not deadline.left() else ""
            raise RuntimeError(f"cannot fetch {url} ({getattr(e, 'reason', e)})\n" + late
                               + manual_fetch_help()) from None
    return d


def _load_onnx(quiet):
    global _ONNX
    key = (ONNX_MODEL, ONNX_REVISION, str(VENV))
    if _ONNX is None or _ONNX[2] != key:
        try:
            ort, tokenizers, _ = _import_onnx()
        except ImportError:
            raise RuntimeError("onnxruntime and tokenizers are not installed") from None
        d = _fetch_model(quiet)
        try:
            config = tokenizers.Tokenizer.from_file(str(d / "tokenizer.json"))
            # Only a compiled tokenizer knows its token ids, and compiling again (0.6 s, once a
            # process) carries the padding in, so encode_batch needs no argument.
            config.padding = tokenizers.Padding(pad_id=config.compile().token_to_id("<pad>"), pad_token="<pad>")
            tok = config.compile()
            sess = ort.InferenceSession(str(d / ONNX_FILE), providers=["CPUExecutionProvider"])
        except Exception as e:  # noqa: BLE001  tokenizers raises bare Exception, onnxruntime its direct subclasses
            # A file that verified can still be refused (a runtime too old for the graph);
            # every failure leaves this rung as RuntimeError, so a caller falls back.
            raise RuntimeError(f"cannot load the in-process model from {d} ({e})") from None
        _ONNX = (sess, tok, key)
    return _ONNX[0], _ONNX[1]


def _embed_onnx(texts, quiet):
    if not texts:
        return []
    sess, tok = _load_onnx(quiet)
    np = _import_onnx()[2]
    # The export is multimodal and requires image, video and audio inputs even for
    # text; an empty tensor of each leaves the text embedding exactly as ollama's.
    empty = {i.name: np.zeros([0 if not isinstance(n, int) else n for n in i.shape],
                              dtype=np.float16 if "float16" in i.type else np.float32)
             for i in sess.get_inputs() if i.name.endswith("_features")}
    # A batch pads to its longest member and attention is quadratic in that length, so
    # one long text taxes every short one beside it: under fastembed a 2000-character
    # claim among short ones took a 16 GB machine to 16.2 GB and twelve minutes of
    # swapping, 3.8 GB and 82 s without it. Embedding in length order means a batch pads
    # only to its own longest. Order is restored on the way out.
    cut = [t.replace("\n", " ")[:EMBED_CHARS] for t in texts]
    order = sorted(range(len(cut)), key=lambda i: len(cut[i]))
    out = [None] * len(cut)
    for b in range(0, len(order), ONNX_BATCH):
        idx = order[b:b + ONNX_BATCH]
        enc = tok.encode_batch([cut[i] for i in idx])
        feeds = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                 "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64), **empty}
        vecs = sess.run(["sentence_embedding"], feeds)[0]
        if len(vecs) != len(idx):
            raise RuntimeError(f"the onnx embedder returned {len(vecs)} vectors for {len(idx)} texts")
        for i, v in zip(idx, vecs, strict=True):
            out[i] = [float(x) for x in v]
        if not quiet and len(texts) > ONNX_BATCH:
            print(f"\r  embedding {min(b + ONNX_BATCH, len(texts))}/{len(texts)}", end="", file=sys.stderr)
    if not quiet and len(texts) > ONNX_BATCH:
        print(file=sys.stderr)
    return out


# The oldest onnxruntime that loads the graph: 1.18 to 1.22 refuse it as INVALID_GRAPH
# (opset 21, com.microsoft GatherBlockQuantized). A venv made for an older fastembed
# can hold one, and it must read as no rung rather than a rung that fails at load.
ORT_MIN = (1, 23)
# _load_onnx calls tokenizers' 1.x API (compile, Padding), which 0.x lacks. The two gave the
# same ids for ONNX_PIN's tokenizer on 20,002 texts, so an index built on 0.x stays valid.
# fastembed needs 0.x, so it cannot share the venv. Quoted, because a bare < is a redirect.
TOK_PIN = "'tokenizers>=1,<2'"


def _version(v):
    """The leading major and minor of a version string ('1.0.0rc5' -> (1, 0), '1.dev0' ->
    (1,)), or None when it does not start with a number, which every check reads as failing."""
    m = re.match(r"(\d+)(?:\.(\d+))?", v or "")
    return tuple(int(g) for g in m.groups() if g is not None) if m else None


def onnx_status():
    """(usable, why): whether the in-process rung can run here, and if not, the fix."""
    try:
        ort, tok = _import_onnx()[:2]
    except ImportError:
        return False, f"{VENV}/bin/python -m pip install onnxruntime {TOK_PIN}"
    have = _version(getattr(ort, "__version__", ""))
    if have is None or have < ORT_MIN:
        return False, (f"onnxruntime {getattr(ort, '__version__', '?')} is too old for the model; "
                       f"{VENV}/bin/python -m pip install -U 'onnxruntime>={ORT_MIN[0]}.{ORT_MIN[1]}'")
    have = _version(getattr(tok, "__version__", ""))
    if have is None or have[0] != 1:
        return False, (f"tokenizers {getattr(tok, '__version__', '?')} is not supported; "
                       f"{VENV}/bin/python -m pip install {TOK_PIN}")
    return True, ""


def have_onnx():
    return onnx_status()[0]


def resolve_backend(want=None):
    """Which embedder this process uses, resolved once: ollama as it stands, then
    ollama started by us, then onnxruntime in-process. `want` pins a rung, which is
    how a query is embedded in the same space as its index."""
    global _ACTIVE
    if _ACTIVE and (want is None or _ACTIVE[0] == want):
        return _ACTIVE
    if want in (None, "ollama"):
        if _ollama_up() or (AUTOSTART and _ollama_autostart()):
            _ACTIVE = ("ollama", MODEL)
            return _ACTIVE
    usable, why = onnx_status() if want in (None, "onnx") else (False, "")
    if usable:
        _ACTIVE = ("onnx", ONNX_MODEL)
        return _ACTIVE
    if why and VENV.is_dir():               # a venv exists but cannot serve: say exactly why
        raise RuntimeError(f"no embedder available: the in-process rung cannot run. Fix: {why}")
    raise RuntimeError(
        "no embedder available. Three ways to get one:\n"
        f"  1. ollama 0.36 or later:   install it, then  ollama pull {MODEL}   (the server is started automatically)\n"
        f"  2. in-process, no server, in its own venv (PEP 668 refuses a system pip install):\n"
        f"       {sys.executable} -m venv {VENV} && {VENV}/bin/python -m pip install onnxruntime {TOK_PIN}\n"
        f"     (onnxruntime {ORT_MIN[0]}.{ORT_MIN[1]} or later; model {ONNX_MODEL}, 314MB, downloads on first use;\n"
        "      the venv is found automatically)\n"
        "  3. nothing: ranking falls back to word overlap, which cannot see a paraphrase")


def embed(texts, quiet=False, backend=None, cache=None):
    """Embed a list of strings on the resolved backend, or on `backend` if given.
    `cache` is any mapping from cache_key(backend, text) to a vector: a text found there is
    not embedded again, and each new vector is stored in it. Raises RuntimeError with a
    readable message."""
    name, _ = resolve_backend(backend)
    backend_run = _embed_ollama if name == "ollama" else _embed_onnx

    def run(batch):
        vectors = list(backend_run(batch, quiet))
        if len(vectors) != len(batch):   # a short reply would otherwise leave None where a vector belongs
            raise RuntimeError(f"the {name} embedder returned {len(vectors)} vectors for {len(batch)} texts")
        return vectors

    if cache is None:
        return run(texts)
    keys = [cache_key(name, t) for t in texts]
    out = [cache.get(k) for k in keys]
    todo = [i for i, v in enumerate(out) if v is None]
    if todo:
        for i, v in zip(todo, run([texts[i] for i in todo]), strict=True):
            out[i] = cache[keys[i]] = v
    return out


def cache_key(backend, text):
    """The key a vector cache stores `text` under: the space it was embedded in and the
    text as the embedder sees it, so a new model or a longer cut is a miss."""
    import hashlib
    seen = text.replace("\n", " ")[:EMBED_CHARS]
    return f"{tag(backend)}:{hashlib.sha1(seen.encode('utf-8', 'surrogatepass')).hexdigest()}"


# ---------------------------------------------------------------- vectors
# The one home of the pieces' vector math. Vectors are float32 rows stored unit
# length, so a dot product is the cosine. numpy is a declared dependency of every
# piece with no pure-Python fallback: the loops it replaced cost minutes on a few
# hundred files for `siblings`, and a second copy is the duplication it retires.

def normalise(vectors):
    """`vectors` as float32 rows scaled to unit length; a zero row stays zero."""
    if len(vectors) == 0:
        return np.zeros((0, 0), dtype=np.float32)
    m = np.array(vectors, dtype=np.float32, ndmin=2)
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return m / n


def top_k(scores, k):
    """Positions of the `k` highest `scores`, highest first; an earlier position wins a tie."""
    s = np.asarray(scores)
    k = min(int(k), s.shape[0])
    if k <= 0:
        return np.empty(0, dtype=np.intp)
    # argpartition picks arbitrary members of a tie at the k-th score, so every
    # position holding at least that score is a candidate, then the earliest win
    kth = s[np.argpartition(-s, k - 1)[k - 1]]
    cand = np.flatnonzero(s >= kth)
    return cand[np.lexsort((cand, -s[cand]))][:k]


def cosines(query, rows):
    """The cosine of `query` against each of `rows`, which are stored unit length."""
    rows = np.asarray(rows, dtype=np.float32)
    if rows.shape[0] == 0:
        return np.zeros(0, dtype=np.float32)
    return rows @ normalise(query)[0]


def top_pairs(rows, k, block=512):
    """The `k` most similar pairs among unit-length `rows`, as (cosine, i, j) with i < j,
    highest first. Scored a block of rows at a time, so memory stays block by n."""
    rows = np.asarray(rows, dtype=np.float32)
    n = rows.shape[0]
    best = []                                   # (cosine, i, j) of the kept candidates
    for a in range(0, n, block):
        sims = rows[a:a + block] @ rows.T
        sims[np.tril_indices(sims.shape[0], k=a, m=n)] = -np.inf      # each pair once, i < j
        flat = sims.ravel()
        for p in top_k(flat, k):
            if flat[p] == -np.inf:
                break
            i, j = divmod(int(p), n)
            best.append((float(flat[p]), a + i, j))
        best.sort(key=lambda t: (-t[0], t[1], t[2]))
        del best[k:]
    return best


def load_vectors(source, n, dim):
    """`n` rows of `dim` float32 from the start of `source`, memory-mapped read-only.
    `source` is a path or a file open for binary reading; pass the file a caller has
    already checked, so the mapping is of that descriptor and never of whatever the
    path names a moment later. The caller checks the length; bytes past the rows are its own."""
    if n == 0:
        return np.zeros((0, dim), dtype=np.float32)
    return np.memmap(source, dtype=np.float32, mode="r", shape=(n, dim))
