"""Which stores may act. A manifest is inert until a person trusts its store at a terminal;
trust is pinned to a digest of the store's configuration files, and any change but
Locket's own makes the store inert again: write_store_file writes a store's
configuration and moves the pin with the edit.
"""
import hashlib
import itertools
import json
import os
import re
import shlex
from pathlib import Path
from typing import Callable, Iterable, Optional

import _guard
import fsio
import hosts
import manifest
import paths


# The registry: manifest directories that `corpora`, `all` and a substring
# argument can find. The gate derives a corpus from the written path and needs
# no registry, but enumeration has nothing to derive from, and a whole-disk
# search for manifests is not an option. `init <dir>` writes the manifest if
# absent and registers the path; the manifest stays the authority that a
# directory IS a corpus, so a row whose manifest is gone is reported, never
# trusted. Lives in Locket's state directory, outside every corpus;
# `LOCKET_REGISTRY` points a test at a scratch one.
def _registry_data() -> dict:
    try:
        data = json.loads(paths.PATHS.registry.read_text())
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def registry() -> list[Path]:
    """Registered corpus paths, as `init` wrote them. [] where the file is absent
    or unreadable, so enumeration degrades to the host stores rather than dies."""
    rows = _registry_data().get("corpora")
    return [Path(x) for x in rows if isinstance(x, str)] if isinstance(rows, list) else []


def registry_pins() -> dict[str, str]:
    """{registered path: digest of its configuration when a person trusted it}. A row
    with no pin predates pinning and is trusted as it stands until `migrate` pins it."""
    pins = _registry_data().get("pins")
    return {str(k): v for k, v in pins.items() if isinstance(v, str)} if isinstance(pins, dict) else {}


def registry_parts() -> dict[str, dict]:
    """{registered path: {configuration file name: sha256 or "absent"}} as a person
    trusted it, so a change can be named file by file; a pin older than 0.20 has none."""
    parts = _registry_data().get("parts")
    return {str(k): v for k, v in parts.items() if isinstance(v, dict)} if isinstance(parts, dict) else {}


_DIGESTS: dict[str, tuple] = {}         # store: (stat signature, digest)


def _config_files(d: Path) -> list[Path]:
    """The files that make a store act: its manifest, its legacy sources file and its rows file."""
    m = manifest.manifest_data(d)
    return [manifest.manifest_file(d), d / manifest.LEGACY_MANIFEST, manifest.triggers_file(d, m.get("triggers"))]


def _file_digests(d: Path) -> dict[str, str]:
    out = {}
    for f in _config_files(d):
        try:
            with fsio.open_safe(f, binary=True) as fh:
                out[f.name] = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            out[f.name] = "absent"
    return out


def config_digest(d: fsio.StrPath) -> str:
    """sha256 over every file that makes a store act: its manifest, its legacy sources
    file and its rows file, each named, absent ones included. Trust is pinned to it,
    so a `git pull` that adds a block-all row or a source from elsewhere leaves the
    store inert until a person trusts what it now says."""
    d = Path(d)
    files = _config_files(d)
    parts: list[tuple] = []
    for f in files:
        try:
            st = os.lstat(f)                # ctime: a restored mtime cannot reset it
            parts.append((str(f), st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
        except OSError:
            parts.append((str(f), None))
    sig = tuple(parts)
    hit = _DIGESTS.get(str(d))
    if hit and hit[0] == sig:
        return hit[1]
    h = hashlib.sha256()
    for f in files:
        try:
            with fsio.open_safe(f, binary=True) as fh:
                body = fh.read()
        except OSError:
            body = None
        tag = b"absent" if body is None else str(len(body)).encode()
        h.update(f.name.encode() + b"\0" + tag + b"\0" + (body or b""))
    _DIGESTS[str(d)] = (sig, h.hexdigest())
    return h.hexdigest()


_TRUST_CACHE: dict[tuple, tuple] = {}    # registry state: (host inodes, pinned rows)


def trusted_ids() -> tuple:
    """Inodes of the host stores and every registered path, recomputed only when
    the registry file changes, because the walk asks once per manifest it meets."""
    try:
        st = paths.PATHS.registry.stat()
        key: tuple = (str(paths.PATHS.registry), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(paths.PATHS.registry), None, None)
    key += tuple(str(p) for p in hosts.homes().values())
    if key not in _TRUST_CACHE:
        host_ids = {fsio.inode(p) for p in hosts.homes().values()}
        host_ids.discard(None)
        pins = registry_pins()
        rows = {}
        for p in registry():
            ident = fsio.inode(p)
            if ident is not None:
                rows[ident] = pins.get(str(p))
        _TRUST_CACHE.clear()
        _TRUST_CACHE[key] = (host_ids, rows)
    return _TRUST_CACHE[key]


def registry_key() -> tuple:
    """The registry's state as `trusted_ids` last read it, refreshed first: a cache
    keyed on it is stale once a store is trusted or untrusted in another process."""
    trusted_ids()
    return next(iter(_TRUST_CACHE))


def trusted(d: fsio.StrPath) -> bool:
    """Whether directory `d` may act as a store: a host store, Claude Code's
    `projects/<slug>/memory`, or a path a human registered (`locket trust`,
    `locket init` at a terminal). A manifest anywhere else is inert, because a
    cloned repository carries whatever manifest its author wrote: trigger rows
    that block every tool call, ledger schemas, `sources` outside the directory."""
    return granted(Path(d))


def granted(d: Path) -> bool:
    """The real trust check, which the tests' fixture trust never replaces:
    `grant_trust` asks it, so a fixture is still registered for real."""
    ident = fsio.inode(d)
    if ident is None:
        return False
    host_ids, rows = trusted_ids()
    if ident in host_ids:
        return True
    if ident in rows:
        pin = rows[ident]
        return pin is not None and pin == config_digest(d)
    return d.name == "memory" and fsio.inode(d.parent.parent) == fsio.inode(hosts.claude() / "projects")


def changed_since_trust(d: fsio.StrPath) -> bool:
    """Whether `d` is registered but its configuration no longer matches its pin."""
    ident = fsio.inode(d)
    rows = trusted_ids()[1]
    return ident in rows and rows[ident] is not None and rows[ident] != config_digest(d)


def changed(d: fsio.StrPath) -> Optional[list[str]]:
    """The configuration files of a pinned store that differ from what a person trusted, or
    None while it matches or carries no pin. Every file where the pin predates per-file
    digests, and ["unreadable"] on any error: a check that cannot read must not pass."""
    try:
        d = Path(d).expanduser().resolve()
        if not changed_since_trust(d):
            return None
        then = next((v for k, v in registry_parts().items() if fsio.same(Path(k), d)), None)
        now = _file_digests(d)
        if not then:
            return sorted(now)
        return sorted(n for n in set(now) | set(then) if now.get(n) != then.get(n)) or sorted(now)
    except Exception:  # noqa: BLE001  read inside every hook; an error must refuse, never pass
        return ["unreadable"]


def changed_above(cwd: fsio.StrPath) -> Optional[tuple[Path, list[str]]]:
    """(store, changed files) for the nearest directory at or above `cwd` holding a manifest,
    when it is a pinned store whose configuration changed, else None. `corpora.phys_root_of`
    drops an untrusted store, so a changed one is found by its own walk; an error refuses."""
    try:
        d = Path(cwd).expanduser().resolve()
        for p in (d, *d.parents):
            if manifest.has_manifest(p):
                files = changed(p)
                return (p, files) if files else None
    except Exception:  # noqa: BLE001  read inside every hook; an error must refuse, never pass
        return Path(str(cwd)), ["unreadable"]
    return None


def unpinned_host(d: fsio.StrPath) -> bool:
    """A host store holding a manifest with no pin: trusted by path, so a change to its
    configuration acts at once. `locket trust <home>` at a terminal pins it."""
    d = Path(d)
    return (any(fsio.same(d, h) for h in hosts.homes().values()) and manifest.has_manifest(d)
            and not any(fsio.same(d, Path(k)) for k in registry_pins()))


def registry_stale() -> list[Path]:
    """Registered paths whose manifest is gone. Listed, never enumerated."""
    return [p for p in registry() if not manifest.has_manifest(p)]


def write_store_file(path: Path, text: str) -> None:
    """Write a file Locket owns inside a store (a manifest, a scaffolded ledger) by
    atomic rename, refusing a symlink at the path: a cloned repo's `locket.json`
    linked to `~/.claude/settings.json` must not turn `init` into an overwrite."""
    p = Path(path)
    if p.is_symlink():
        raise OSError(f"{p} is a symlink; Locket writes no file through one")
    # Locket's own edit to a manifest a person trusted keeps that trust: the pin moves
    # to what Locket wrote. Any other edit leaves the store inert until re-trusted.
    # A host store passes `granted` even when changed, so a changed store is never re-pinned
    # here: that would bless an edit no person read.
    repin = (p.name in (manifest.MANIFEST, manifest.LEGACY_MANIFEST) and granted(p.parent)
             and any(fsio.same(p.parent, r) for r in registry()) and not changed_since_trust(p.parent))
    try:                                    # an edited file keeps its mode; a new one takes the umask's
        mode = os.stat(p).st_mode & 0o777
    except FileNotFoundError:
        mask = os.umask(0)
        os.umask(mask)
        mode = 0o666 & ~mask
    fsio.replace_atomic(p, text, f".{p.name}.", mode)
    if repin:
        register(p.parent)


def pin_unpinned() -> Optional[list[Path]]:
    """Pin every registered store that has no pin yet (rows from before 0.12) to its
    configuration as it stands, once a person agrees: an unpinned row is untrusted,
    since a registry written by hand carries no pins. Returns the stores pinned, or
    None when a person was needed and none answered."""
    pins = registry_pins()
    todo = [r for r in registry() if str(r) not in pins and manifest.has_manifest(r)]
    if todo and not person_confirms(
            f"Pin {len(todo)} stores registered before 0.12 to their configuration as it stands?",
            [str(r) for r in todo[:8]], "pin them"):
        return None
    for r in todo:
        register(r)
    return todo


def _write_registry(rows: list, pins: Optional[dict[str, str]] = None,
                    parts: Optional[dict[str, dict]] = None) -> None:
    paths.PATHS.state.mkdir(parents=True, exist_ok=True)
    keep = sorted({str(p) for p in rows})
    pins = {k: v for k, v in (registry_pins() if pins is None else pins).items() if k in keep}
    parts = {k: v for k, v in (registry_parts() if parts is None else parts).items() if k in keep}
    fsio.replace_atomic(paths.PATHS.registry, json.dumps({"corpora": keep, "pins": pins, "parts": parts},
                                                         indent=2) + "\n", ".corpora.")


def register(root: fsio.StrPath) -> bool:
    """Add a corpus path to the registry, pinned to its configuration as it stands,
    or re-pin a row already there. True when the row was new."""
    root = Path(root).resolve()
    rows = registry()
    old = next((r for r in rows if fsio.same(root, r)), None)
    pins = registry_pins()
    pins.pop(str(old), None)
    pins[str(old or root)] = config_digest(root)
    parts = registry_parts()
    parts.pop(str(old), None)
    parts[str(old or root)] = _file_digests(root)
    _write_registry(rows if old else rows + [root], pins, parts)
    return old is None


def first_cwd(path: Path, limit: int = 60) -> Optional[str]:
    """The first `"cwd"` value in a session's JSON lines, or None."""
    try:
        with open(path, errors="ignore") as f:
            for line in itertools.islice(f, limit):
                if '"cwd"' not in line:
                    continue
                m = re.search(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"', line)
                if m:
                    return json.loads(f'"{m.group(1)}"')
    except (OSError, ValueError):
        pass
    return None


def unslug(slug: str, budget: int = 2000) -> Optional[str]:
    """The existing directory Claude Code slugified into `slug`, or None. The slug
    replaces every non-alphanumeric character with `-`, so `a-b` may be `a/b`,
    `a-b`, `a.b` or `a_b`; matched against the disk one component at a time."""
    def slugify(name: str) -> str:
        return re.sub(r"[^A-Za-z0-9]", "-", name)

    steps = [0]

    def walk(d: str, rest: str) -> Optional[str]:
        if not rest:
            return d
        steps[0] += 1
        if steps[0] > budget:
            return None
        try:
            names = os.listdir(d)
        except OSError:
            return None
        for n in sorted(names, key=len, reverse=True):
            sn = slugify(n)
            if rest == sn or rest.startswith(sn + "-"):
                p = os.path.join(d, n)
                if os.path.isdir(p):
                    hit = walk(p, rest[len(sn) + 1:])
                    if hit:
                        return hit
        return None

    return walk("/", slug[1:]) if slug.startswith("-") else None


def untrusted_stores(session_dirs: Iterable[str]) -> list[Path]:
    """Directories holding a manifest that is not trusted, found on the working
    directories hosts have opened sessions in (`adapters.session_cwds()`) and their
    parents up to the home directory. A directory no host has opened is not on it."""
    found, seen = set(), set()
    for cwd in session_dirs:
        d = Path(cwd)
        for p in (d, *d.parents):
            if p in seen:
                break
            seen.add(p)
            if p == paths.HOME or p == p.parent:
                break
            if manifest.has_manifest(p) and not granted(p):
                found.add(p)
    found.update(r for r in registry() if manifest.has_manifest(r) and changed_since_trust(r))
    return sorted(found)


def untrusted_note(start: fsio.StrPath) -> Optional[str]:
    """One line naming the nearest directory at or above `start`, below the home
    directory, whose manifest Locket ignores because no person trusted it or it changed
    since, so a verb run there says why it fell back to another store; None when there is none."""
    d = Path(start).expanduser().absolute()
    for p in (d, *d.parents):
        if p == paths.HOME or p == p.parent:
            return None
        if manifest.has_manifest(p) and not trusted(p):
            why = "changed since a person trusted it" if changed_since_trust(p) else "not trusted"
            return (f"note: {p} holds a {manifest.MANIFEST} that is {why}, so it acts as no store; "
                    f"a person runs  locket trust {p}  at a terminal to act on it")
    return None


def human_confirms(d: Path) -> bool:
    """True only when a person at a terminal types `yes`. Trust turns a passive
    manifest into one that can block tool calls and read files outside its
    directory, so it is never granted on an agent's word: a hook-run agent has
    no terminal, and a harmless-looking `locket init .` planted in a README must
    not be enough. A determined agent can fake a terminal (`script`, a pty); that
    is a deliberate circumvention, the same class as editing the registry by hand,
    which the write gate refuses separately."""
    return person_confirms(
        f"Trust {d} as a Locket store? Its manifest can then add trigger rows that refuse "
        f"tool calls, ledger schemas and source files. Only trust a directory you made or have read.",
        trust_summary(d), "trust it")


# The one gate for every setting an agent must not change on its own word: true only
# when a person at a terminal types `yes`. Shared with Augur and Grille.
person_confirms = _guard.person_confirms


def trust_summary(d: fsio.StrPath) -> list[str]:
    """What trusting `d` would switch on, one line each, read from the files
    themselves, so the person deciding sees the rows and paths, not a promise."""
    m = manifest.manifest_data(Path(d))
    out = [f"{manifest.manifest_file(Path(d)).name}: keys {', '.join(sorted(m)) or 'none'}"]
    for e in m.get("sources") or []:
        if isinstance(e, dict):
            out.append(f"source file: {e.get('path')}")
    for e in m.get("ledgers") or []:
        if isinstance(e, dict):
            out.append(f"ledger schema for: {e.get('path')}")
    rows = manifest.triggers_file(d, m.get("triggers"))
    try:
        data = json.loads(fsio.read_safe(rows))
        rws = [r for r in (data.get("rows") or []) if isinstance(r, dict)] if isinstance(data, dict) else []
        out.append(f"trigger rows: {len(rws)} in {rows}, "
                   f"{sum(1 for r in rws if r.get('block'))} of them blocking")
        for r in rws[:12]:
            out.append(f"{'BLOCKS' if r.get('block') else 'asks'} [{r.get('id', '?')}] when "
                       f"{r.get('tools')!s} matches /{r.get('content')!s}/: {r.get('question')!s}")
    except (OSError, ValueError):
        pass
    return out


def grant_trust(d: fsio.StrPath, confirm: Optional[Callable[[Path], bool]] = None) -> bool:
    """Register `d` once `confirm(d)` says a person agreed, printing the outcome.
    True when `d` is trusted afterwards."""
    d = Path(d).expanduser().resolve()
    # a host store is trusted by path, so it is pinned here as a registered store is
    if granted(d) and not unpinned_host(d) and not changed_since_trust(d):
        print(f"registry: {paths.PATHS.registry} (already listed)" if any(fsio.same(d, r) for r in registry())
              else f"trust: {d} is a store by convention on this host")
        return True
    changed = changed_since_trust(d)
    if not (confirm or human_confirms)(d):
        why = " Its configuration changed since it was trusted." if changed else ""
        print(f"trust: not granted.{why} Trust is given by a person at a terminal, not by an "
              f"agent; ask the user to run:\n  locket trust {shlex.quote(str(d))}")
        return False
    added = register(d)
    print(f"registry: {paths.PATHS.registry} (" + ("added" if added else "trust renewed for its current configuration"
                                        if changed else "already listed") + ")")
    return True


def forget(root: fsio.StrPath) -> bool:
    """Drop a path from the registry. True when a row was removed. The manifest
    and the cache inside the directory are the user's to delete; this only
    stops the listing naming it."""
    root = Path(root).expanduser().resolve()
    rows = registry()
    keep = [r for r in rows if not fsio.same(root, r)]
    if len(keep) == len(rows):
        return False
    _write_registry(keep)
    return True


def read_manifest(root: Optional[fsio.StrPath]) -> dict:
    """The manifest as a dict, or {} where it is absent, unreadable or untrusted.
    A broken manifest must degrade to the defaults rather than take a hook down
    with it, and an untrusted one is read as no manifest at all."""
    if root is None or not trusted(root):
        return {}
    return manifest.manifest_data(root)
