# GENERATED from panoply-lib/web.py (a624286) by sync.sh: edit the source and rerun sync.sh, never this copy.
"""web: the one HTTP client the Panoply's pieces use, bounded so a hostile or slow server
cannot hold a piece, redirect it somewhere it was not sent, or walk it into this machine's
own network.

- Proxies come from the environment only. urllib's default also asks macOS's
  SystemConfiguration, and after that lookup on a remote plain-http request every child the
  process starts died of SIGSEGV before exec (measured under Python 3.9 and 3.14).
- Redirects: `follow=None` makes any 3xx a `Redirected` error; `follow="same-origin"`
  follows a hop that keeps scheme, host and port, and raises `Redirected` for any other, so
  the caller reports where it leads and a fresh request passes the caller's own checks;
  `follow="any"` is for a download whose bytes are checked by digest. A hop to another
  origin never carries `Authorization` or a cookie.
- `guard_private=True` resolves the host once, refuses it when any address is not public,
  and connects to the address it checked, so DNS rebinding has nothing to swap. Through a
  proxy the proxy connects, so only the name's addresses are checked, before the request.
- One `Deadline` spans connect, every read and every hop; `read` stops at a byte cap. A
  socket timeout alone counts per operation, which a server dripping a byte at a time holds
  open for as long as it likes. PANOPLY_DEADLINE (epoch seconds) passes one budget from a
  caller to the child processes it starts; a child started after it has passed stops at once.
"""
import heapq
import http.client
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import weakref
from typing import Any, List, Optional, Tuple
from urllib.parse import urlparse

import importlib

# guard's copy beside this one: inside a piece installed as a package, a piece's flat
# copy, or panoply-lib itself. By name, so a type checker reading this file alone passes.
guard: Any = (importlib.import_module("._guard", __package__) if __package__ else None)
if guard is None:
    try:
        guard = importlib.import_module("_guard")
    except ImportError:
        guard = importlib.import_module("guard")

MAX_AHEAD = 900          # a PANOPLY_DEADLINE further ahead than this is ignored


class Redirected(urllib.error.URLError):
    """A redirect the policy would not follow; `url` is where it leads."""

    def __init__(self, url: str, code: int, why: str):
        super().__init__(f"HTTP {code} redirects to {guard.relay(url, 300)} ({why})")
        self.url, self.code = url, code


class Inward(urllib.error.URLError):
    """A host that resolves into this machine's own or a private network."""


class Deadline:
    """A wall-clock budget, monotonic. `seconds` None means only PANOPLY_DEADLINE, if set,
    bounds it; both set, the sooner wins. A PANOPLY_DEADLINE already past has expired, so
    a child started after its caller's budget ran out stops at once rather than running
    unbounded; one malformed, not finite or further ahead than MAX_AHEAD is ignored."""

    def __init__(self, seconds: Optional[float] = None):
        now = time.monotonic()
        ends = [now + seconds] if seconds is not None else []
        raw = os.environ.get("PANOPLY_DEADLINE")
        if raw:
            try:
                ahead: Optional[float] = float(raw) - time.time()
            except ValueError:
                ahead = None
            if ahead is not None and math.isfinite(ahead) and ahead <= MAX_AHEAD:
                ends.append(now + max(0.0, ahead))
        self.end = min(ends) if ends else None

    def left(self) -> Optional[float]:
        return None if self.end is None else max(0.0, self.end - time.monotonic())

    def check(self, what: str = "the work") -> None:
        if self.end is not None and time.monotonic() >= self.end:
            raise TimeoutError(f"{what} ran past its deadline")

    def cap(self, timeout: float) -> float:
        """`timeout`, or what remains when that is sooner; never zero, which urllib reads as non-blocking."""
        left = self.left()
        return timeout if left is None else max(0.05, min(timeout, left))

    def env(self) -> dict:
        """PANOPLY_DEADLINE for a child process, so it shares this budget."""
        left = self.left()
        return {} if left is None else {"PANOPLY_DEADLINE": f"{time.time() + left:.3f}"}


def origin(url: str) -> Tuple[str, str, Optional[int]]:
    u = urlparse(url)
    default = {"http": 80, "https": 443}.get(u.scheme)
    try:
        port = u.port or default
    except ValueError:
        port = None
    return u.scheme, (u.hostname or "").lower(), port


def host_port(url: str) -> str:
    """`host:port` of `url`, the port explicit (0 when unknown): what a key is confirmed for,
    so a key confirmed for one port never goes to another. Stored, so its format is fixed."""
    _, host, port = origin(url)
    return f"{host}:{port or 0}"


def ollama_base(raw: str) -> str:
    """The address to dial for an OLLAMA_HOST in any form ollama itself accepts: with no
    scheme it is http and port 11434, with one it keeps that scheme's port, and spaces,
    quotes and a trailing slash go. A bind-all address, which a server listens on and a
    client cannot dial, becomes this machine's loopback. One it cannot read comes back as
    it was, for the request to refuse."""
    s = raw.strip().strip("\"'").strip()
    if s == "ollama.com":                              # ollama's own exception
        return "https://ollama.com"
    bare = "://" not in s
    host, sep, path = s.partition("/")
    if bare and host.count(":") > 1 and not host.startswith("["):
        s = f"[{host}]{sep}{path}"                     # an IPv6 address on its own, as ollama takes it
    try:
        u = urlparse(f"http://{s}" if bare else s)
        host, port = u.hostname or "127.0.0.1", u.port or (11434 if bare else None)
    except ValueError:                                 # a port that is no number, a bracket left open
        return raw
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    host = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{host}{f':{port}' if port else ''}{u.path.rstrip('/')}"


def same_site(old: str, new: str) -> bool:
    """The same origin, or the same host moving from http to https on the default ports:
    an upgrade, which carries nothing anywhere new."""
    a, b = origin(old), origin(new)
    return a == b or (a[1] == b[1] and (a[0], a[2], b[0], b[2]) == ("http", 80, "https", 443))


class _Redirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, follow: Optional[str], hops: int):
        self.follow = follow
        self.max_redirections = hops  # type: ignore[misc]  # urllib reads it per instance

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if urlparse(newurl).scheme not in ("http", "https"):
            # ftp: would go through urllib's own handler, past every guard on this client
            raise Redirected(newurl, code, "not http or https")
        if self.follow not in ("same-origin", "any"):
            raise Redirected(newurl, code, "this request follows no redirect")
        if self.follow == "same-origin" and not same_site(req.full_url, newurl):
            raise Redirected(newurl, code, "another origin; fetch that URL itself")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and origin(newurl) != origin(req.full_url):
            # Request stores a name capitalize()d ("Proxy-authorization"), so match by lower case
            for hdrs in (new.headers, new.unredirected_hdrs):
                for h in [h for h in hdrs if h.lower() in ("authorization", "proxy-authorization", "cookie")]:
                    del hdrs[h]
        return new


def _pinned(host: str):  # type: ignore[no-untyped-def]
    """socket.create_connection, to the one public address `host` resolved to."""
    def connect(address, timeout=None, source_address=None):  # type: ignore[no-untyped-def]  # http.client always passes a timeout
        ip = guard.resolve_public(address[0], address[1])
        if ip is None:
            raise Inward(f"{guard.relay(host, 120)} resolves into this machine's own or a private network")
        return socket.create_connection((ip, address[1]), timeout, source_address)
    return connect


# One watcher thread per process cuts every armed socket at its deadline. A Timer per
# socket cost two sleeping threads per HTTPS connection, each holding its socket alive for
# up to the whole deadline, and failed the request once the process ran out of threads.
# An entry stays until its due time whether or not its socket closed, so memory grows with
# connections per deadline: a long deadline on a high-rate caller holds many dead entries.
_watch_lock = threading.Condition()
_watch_due: List[Tuple[float, int, "weakref.ref[socket.socket]"]] = []    # a heap
_watch_seq = 0
_watch_started = False


def _watch_reset() -> None:
    """A forked child has no watcher thread, and may hold the lock its parent's watcher held.
    The parent's entries are dropped on purpose: a child shares those sockets' connections,
    so cutting one there would shut down the parent's."""
    global _watch_lock, _watch_due, _watch_seq, _watch_started
    _watch_lock, _watch_due, _watch_seq, _watch_started = threading.Condition(), [], 0, False


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_watch_reset)


def _cut(sock: Optional[socket.socket]) -> None:
    """Shut `sock` down under any read blocked in it. socket.socket's own shutdown, because
    SSLSocket's drops its TLS state under a read another thread is blocked in."""
    if sock is None:                              # collected
        return
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    # closed or detached by a TLS wrap raises OSError (EBADF); and the watcher serves every
    # later deadline, so one bad cut must not end it
    except Exception:  # noqa: BLE001
        pass


def _watch() -> None:
    """Cut each socket as its entry falls due. Reads the module's `_watch_lock` and
    `_watch_due` afresh on every pass, never through a local or a default argument, because
    `_watch_reset` rebinds them in a forked child."""
    while True:
        with _watch_lock:
            while not _watch_due or _watch_due[0][0] > time.monotonic():
                _watch_lock.wait(_watch_due[0][0] - time.monotonic() if _watch_due else None)
            ref = heapq.heappop(_watch_due)[2]
        _cut(ref())


def _arm(sock: socket.socket, deadline: Optional[Deadline]) -> None:
    """Shut `sock` down when `deadline` passes: a server dripping its headers or body a
    byte at a time defeats every per-read timeout, and only shutting the socket under the
    blocked read ends it. The watcher holds a weak reference to the socket object, never
    its fd number: a closed socket's fd reads -1 and is skipped, where a stored number,
    reused by the next socket opened, would cut a stranger."""
    global _watch_seq, _watch_started
    left = deadline.left() if deadline else None
    if left is None:
        return
    with _watch_lock:
        _watch_seq += 1
        heapq.heappush(_watch_due, (time.monotonic() + left, _watch_seq, weakref.ref(sock)))
        if not _watch_started:
            threading.Thread(target=_watch, name="web-deadline", daemon=True).start()
            _watch_started = True
        _watch_lock.notify()


def _watched(make, deadline: Optional[Deadline]):  # type: ignore[no-untyped-def]
    """`make` (a create_connection), its socket armed against `deadline` (see _arm)."""
    def connect(address, timeout=None, source_address=None):  # type: ignore[no-untyped-def]
        sock = make(address, timeout, source_address)
        _arm(sock, deadline)
        return sock
    return connect


def _connection(base: Any, pin: bool, deadline: Optional[Deadline]) -> Any:
    class Conn(base):  # type: ignore[valid-type,misc]
        def __init__(self, *a: Any, **k: Any):
            super().__init__(*a, **k)
            # pinned: the one public address the host resolved to (TLS still verifies the name)
            self._create_connection = _watched(_pinned(self.host) if pin else socket.create_connection, deadline)

        if issubclass(base, http.client.HTTPSConnection):
            def connect(self) -> None:
                """HTTPSConnection.connect (unchanged from 3.11 to 3.15), arming the TLS socket
                before its handshake: wrap_socket detaches the plain socket, whose fd becomes
                -1, so its entry, which covered the TCP connect and a proxy's CONNECT, cuts
                nothing from here on."""
                http.client.HTTPConnection.connect(self)
                host = self._tunnel_host or self.host
                raw = self.sock  # type: ignore[has-type]  # the base is Any to mypy, so its attributes are untyped
                tls = self._context.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
                self.sock = tls
                _arm(tls, deadline)
                tls.do_handshake()
    return Conn


def _proxied(req: urllib.request.Request) -> bool:
    return bool(getattr(req, "_tunnel_host", None)) or req.has_proxy()


def _precheck(req: urllib.request.Request) -> None:
    host = urlparse(req.full_url).hostname or ""
    if not guard.public_address(host):
        raise Inward(f"{guard.relay(host, 120)} resolves into this machine's own or a private network")


def _unwrap(open_: Any) -> Any:
    """do_open wraps every OSError in a URLError; give an Inward back as itself."""
    try:
        return open_()
    except urllib.error.URLError as e:
        if isinstance(e.reason, Inward):
            raise e.reason from None
        raise


class _GuardHTTP(urllib.request.HTTPHandler):
    def __init__(self, pin: bool, deadline: Optional[Deadline]):
        super().__init__()
        self.pin, self.deadline = pin, deadline

    def http_open(self, req):  # type: ignore[no-untyped-def]
        pin = self.pin and not _proxied(req)
        if self.pin and not pin:
            _precheck(req)
        return _unwrap(lambda: self.do_open(_connection(http.client.HTTPConnection, pin, self.deadline), req))


class _GuardHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, pin: bool, deadline: Optional[Deadline]):
        super().__init__()
        self.pin, self.deadline = pin, deadline

    def https_open(self, req):  # type: ignore[no-untyped-def]
        pin = self.pin and not _proxied(req)
        if self.pin and not pin:
            _precheck(req)
        return _unwrap(lambda: self.do_open(_connection(http.client.HTTPSConnection, pin, self.deadline), req,
                                            context=getattr(self, "_context", None)))


def opener(follow: Optional[str] = None, guard_private: bool = False, hops: int = 8,
           *handlers: Any, direct: bool = False, deadline: Optional[Deadline] = None) -> urllib.request.OpenerDirector:
    """An opener with environment proxies (none when `direct`), the redirect policy, with
    `guard_private` connections only to public addresses, and with `deadline` every socket
    shut down when it passes. `handlers` are added after."""
    chain: list = [urllib.request.ProxyHandler({} if direct else urllib.request.getproxies_environment()),
                   _Redirects(follow, hops)]
    if guard_private or deadline:
        chain += [_GuardHTTP(guard_private, deadline), _GuardHTTPS(guard_private, deadline)]
    return urllib.request.build_opener(*chain, *handlers)


def open_url(req: Any, timeout: float, deadline: Optional[Deadline] = None, follow: Optional[str] = None,
             guard_private: bool = False, hops: int = 8) -> Any:
    """Open `req` (a URL or Request) under the policy, the connect bounded by the deadline."""
    t = deadline.cap(timeout) if deadline else timeout
    if deadline:
        deadline.check("the request")
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    # a loopback host is reached directly: a proxy the environment names would carry this
    # machine's own traffic, and any key on it, to another one
    try:
        return opener(follow, guard_private, hops, direct=guard.is_loopback(url), deadline=deadline).open(req, timeout=t)
    except (OSError, http.client.HTTPException):
        if deadline:
            deadline.check("the request")       # a socket cut at the deadline fails as a broken pipe or EOF
        raise


def read(resp: Any, cap: int, deadline: Optional[Deadline] = None, chunk: int = 65536) -> bytes:
    """The body, at most `cap` bytes (more raises ValueError), checking the deadline after
    every chunk the socket hands over. read1 returns what has arrived rather than waiting
    for a full chunk, so a drip trips the deadline within one socket timeout."""
    out = bytearray()
    while True:
        if deadline:
            deadline.check("reading the response")
        try:
            part = resp.read1(chunk) if hasattr(resp, "read1") else resp.read(chunk)
        except (OSError, http.client.HTTPException):
            if deadline:
                deadline.check("reading the response")
            raise
        if not part:
            if deadline:
                deadline.check("reading the response")   # the socket was cut at the deadline, not ended
            return bytes(out)
        out += part
        if len(out) > cap:
            raise ValueError(f"response passed {cap} bytes")


def _selftest() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from unittest import mock

    seen: list = []
    creds: list = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Authorization")))
            creds.append((self.headers.get("Proxy-Authorization"), self.headers.get("Cookie")))
            if self.path == "/same":
                self.send_response(302); self.send_header("Location", "/end"); self.end_headers()
            elif self.path == "/away":
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{port}/end"); self.end_headers()
            elif self.path == "/hdrip":
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX-A: ")
                for _ in range(100):
                    try:
                        self.wfile.write(b"a"); self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.05)
            elif self.path == "/drip":
                self.send_response(200); self.send_header("Content-Length", "100"); self.end_headers()
                for _ in range(100):
                    try:
                        self.wfile.write(b"x"); self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.05)
            else:
                body = b"x" * (5000 if self.path == "/big" else 3)
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    with mock.patch.dict(os.environ, {"PANOPLY_DEADLINE": "", "http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
        req = urllib.request.Request(base + "/same", headers={"Authorization": "Bearer s"})
        assert read(open_url(req, 5, follow="same-origin"), 100) == b"xxx"
        assert seen[-1] == ("/end", "Bearer s"), seen   # same origin: the same server
        req = urllib.request.Request(base + "/away", headers={"Authorization": "Bearer s", "Proxy-Authorization": "Basic p",
                                                             "Cookie": "c=1"})
        assert read(open_url(req, 5, follow="any"), 100) == b"xxx"
        assert seen[-1] == ("/end", None), seen        # another origin: the key stays behind
        assert creds[-1] == (None, None), creds         # and so do the proxy key and the cookie
        for follow in (None, "same-origin"):
            try:
                open_url(base + "/away", 5, follow=follow)
                raise AssertionError("cross-origin redirect followed")
            except Redirected as e:
                assert e.url == f"http://localhost:{port}/end" and e.code == 302
        try:
            read(open_url(base + "/big", 5), 1000)
            raise AssertionError("cap ignored")
        except ValueError:
            pass
        d = Deadline(0.6)
        t0 = time.monotonic()
        try:
            read(open_url(base + "/drip", 5, deadline=d), 1000, d)
            raise AssertionError("drip outlived the deadline")
        except TimeoutError:
            assert time.monotonic() - t0 < 2, "deadline overshot"
        d = Deadline(0.6)
        t0 = time.monotonic()
        try:
            read(open_url(base + "/hdrip", 5, deadline=d), 1000, d)
            raise AssertionError("a header drip outlived the deadline")
        except (TimeoutError, OSError, http.client.HTTPException, urllib.error.URLError):
            assert time.monotonic() - t0 < 2, "header drip overshot the deadline"
        try:
            open_url(base + "/end", 5, guard_private=True)
            raise AssertionError("loopback reached under guard_private")
        except Inward:
            pass
        assert origin("https://H.example/x") == origin("https://h.example:443/y")
        assert origin("http://h.example/") != origin("https://h.example/")
        assert same_site("http://h.example/a", "https://h.example/b")
        assert not same_site("https://h.example/a", "http://h.example/b")      # never down
        assert not same_site("http://h.example/a", "https://h.example:8443/b")
    # host_port replaced augur's and grille's own copies, whose output is stored as a key's
    # confirmed host: these are those copies' answers, so the format cannot drift.
    for url, want in (("https://H.Example/x", "h.example:443"), ("http://h.example", "h.example:80"),
                      ("http://h.example:8080/", "h.example:8080"), ("http://h.example:99999", "h.example:0"),
                      ("ftp://h.example/", "h.example:0"), ("not a url", ":0"), ("", ":0"),
                      ("http://[::1]:11434", "::1:11434")):
        assert host_port(url) == want, (url, host_port(url))
    for raw, want in (("localhost:11434", "http://localhost:11434"), ("0.0.0.0", "http://127.0.0.1:11434"),
                      ("gpu-box", "http://gpu-box:11434"), (":8080", "http://127.0.0.1:8080"),
                      ("", "http://127.0.0.1:11434"), (' "0.0.0.0:8080/" ', "http://127.0.0.1:8080"),
                      ("::1/", "http://[::1]:11434"), ("h:1/a:b", "http://h:1/a:b"),
                      ("ollama.com", "https://ollama.com"), ("[::]:8080", "http://[::1]:8080"),
                      ("http://gpu-box", "http://gpu-box"), ("https://h.example/ollama/", "https://h.example/ollama"),
                      ("http://127.0.0.1:11434", "http://127.0.0.1:11434"), ("h:port", "h:port")):
        assert ollama_base(raw) == want, (raw, ollama_base(raw))
    with mock.patch.dict(os.environ, {"PANOPLY_DEADLINE": str(time.time() + 5)}):
        assert 4 < (Deadline(60).left() or 0) <= 5 and 4 < (Deadline().left() or 0) <= 5
    with mock.patch.dict(os.environ, {"PANOPLY_DEADLINE": str(time.time() - 5)}):
        assert Deadline().left() == 0, "a spent budget read as none"
    for raw in (str(time.time() + 5000), "soon", "nan"):
        with mock.patch.dict(os.environ, {"PANOPLY_DEADLINE": raw}):
            assert Deadline().left() is None, raw
    srv.shutdown()
    print("web selftest ok")


if __name__ == "__main__":
    _selftest()
