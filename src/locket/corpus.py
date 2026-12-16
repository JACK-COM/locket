"""A store's content: the markdown files its walk covers, pruned on the way down and
bounded in count and bytes, its registered CSV rows, its claims keyed by file, and its
archive, whose claims are subtracted as provenance.
"""
import csv as _csv   # `csv` is corpus()'s flag
import fnmatch
import hashlib
import json
import os
import stat
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import claims
import corpora
import fsio
import health
import hosts
import manifest
import paths
import trust

# The skills this Locket ships. A host uses one by linking to it from its skills folder.
SKILLS = Path(__file__).resolve().parent / "skills"


def resolve(name: str) -> Optional[Path]:
    """A corpus path from a shorthand, a project-slug substring, or a literal path.

    Returns None and prints the candidates where the name matches no corpus or
    more than one. The substring matches against the slugified project directory
    (`-Users-me-Software-myapp-ios`), so `myapp`
    resolves it. A literal path comes back ABSOLUTE: `corpus_for` compares
    resolved parents, so a relative path handed on unresolved reported the
    write-time hook as NOT PROTECTED over a directory it guards.
    """
    if name in hosts.homes():
        return corpora.top_of(hosts.homes()[name])
    p = Path(name).expanduser()
    if p.is_dir():
        return corpora.top_of(p.resolve())
    listed, low = corpora.all_corpora(), name.lower()
    # A Claude Code project store also answers to its slug, though a named one is
    # listed only by name. The passes run exact key, exact slug, key substring,
    # slug substring, first non-empty wins: an exact slug then beats a longer
    # sibling slug containing it (`-…-DevDocs` opening `-…-DevDocs-Persona`), and
    # `devdocs` beside `devdocs-persona` is not ambiguous. Slugs come only from
    # `projects/`, or a registered `~/vault/memory` would answer to `vault`.
    slugs = {d.parent.name: d for d in listed.values() if d.parent.parent == hosts.claude() / "projects"}
    exact, part = (lambda k: k.lower() == low), (lambda k: low in k.lower())
    hits = {}
    for keyed, test in ((listed, exact), (slugs, exact), (listed, part), (slugs, part)):
        hits = {k: v for k, v in keyed.items() if test(k)}
        if hits:
            break
    if len(hits) == 1:
        return next(iter(hits.values()))
    if not hits:
        print(f"no corpus matches {name!r}. Known:", file=sys.stderr)
    else:
        print(f"{name!r} is ambiguous:", file=sys.stderr)
    for k, v in sorted((hits or corpora.all_corpora()).items()):
        print(f"  {k:70s} {len(md_files(v)):4d} files", file=sys.stderr)
    return None


def md_files(root: Path) -> list[Path]:
    """Every markdown file the corpus contains: the root's own, subdirectories
    included, then each joined store's own. Sorted by path, so a joined store's
    files sit together.

    ⚠ This must agree with `corpus_for`, which walks PARENTS and therefore covers
    subdirectories. A flat `glob("*.md")` here scores a subdirectory at write time
    against a corpus it is not a member of, so forks inside it are invisible while
    the nudge still fires on it. One walker, both ends.
    """
    return sorted(p for r in corpora.roots_of(root) for p in own_md(r))


def own_md(root: Path, pattern: str = "*.md", honor_excluded_files: bool = True) -> list[Path]:
    """The markdown physically under one store, by that store's own settings.
    `pattern` walks another file type the same way (the ledger sweep takes
    `*.csv`), and a sweep that must see a file the manifest hides from claims
    passes `honor_excluded_files=False`."""
    root = Path(root)
    return sorted(p for p in _walk_files(root, pattern)
                  if not (honor_excluded_files and corpora.excluded_file(root, p)))


def _shipped_skill(d: Path) -> bool:
    """Whether `d` is a link to one of the skills this Locket ships. The link is what puts
    the skill in use, so a store holding one reads it as it would read a copy."""
    return os.path.islink(d) and os.path.dirname(os.path.realpath(d)) == os.path.realpath(SKILLS)


def _corpus_dirs(root: Path) -> Iterator[tuple[Path, list[str]]]:
    """Every directory one store's own walk enters: the root, then each member
    directory and everything below it, never descending into a dot-directory,
    an excluded directory or a nested store. Yields (dir, filenames).

    ⚠ Pruned on the way DOWN, never filtered after: the hook pays this walk on
    every memory write under a 10-second budget, and a host home holds tens of
    thousands of directories of session and job state beside a corpus of a few
    hundred files. A walk that entered them and filtered afterwards took 25 s on
    one council store, past the timeout, so the gate failed open. Anything that
    asks "what is under this store" walks through here, so what is skipped stays
    one decision.

    A subdirectory carrying its own manifest is a corpus of its own: `_root_of`
    resolves a write inside it to the inner store, so its files are not this
    store's. `init` refuses to nest, but a manifest written by hand can. A
    listed store below this one (a project memory under the council home carries
    no manifest) belongs to itself too, whatever the member list says.

    A linked directory is never entered, or a cloned repository could pull in files from
    elsewhere on disk; the one exception is a link to a skill Locket ships.

    ⚠ An unlistable directory yields nothing and its siblings still walk: a host
    root that is searchable but not listable must not take its members with it,
    or every write into the store passes unscored."""
    root = Path(root)
    s = corpora.settings(root)
    skip, mem = s["excluded_dirs"], s["members"]
    listed = {r for r in corpora.raw_corpora().values() if r != root and root in r.parents}

    def entered(name: str) -> bool:
        return name not in skip and not name.startswith(".")

    if mem is None:
        tops = [root]
    else:
        # The root's own files count; its other directories are host state.
        own = []
        try:
            with os.scandir(root) as it:
                for e in it:
                    try:
                        if not e.is_dir():
                            own.append(e.name)
                    except OSError:         # one entry that cannot be stat'd drops only itself
                        continue
        except OSError:
            pass
        own.sort()
        yield root, own
        # a member that is a symlink would walk wherever it points, outside the store
        real_root = os.path.realpath(root)
        tops = [root / n for n in sorted(mem)
                if all(entered(part) for part in Path(n).parts)
                and (root / n).is_dir() and not (root / n).is_symlink()
                # no component may be a link out: `link/sub` walked wherever `link` pointed
                and os.path.realpath(root / n).startswith(real_root + os.sep)]
    for top in tops:
        for dirpath, dirnames, filenames in os.walk(top):
            here = Path(dirpath)
            if here != root and (here in listed or manifest.MANIFEST in filenames):
                dirnames[:] = []
                continue
            dirnames[:] = sorted(d for d in dirnames if entered(d))
            yield here, sorted(filenames)
            for d in dirnames:
                if _shipped_skill(here / d):
                    for sub, subdirs, names in os.walk(here / d):
                        subdirs[:] = sorted(n for n in subdirs if entered(n))
                        yield Path(sub), sorted(names)


def has_content(root: Path, csv: bool = True) -> bool:
    """Whether a store, its joined stores included, holds anything to score: a non-empty
    markdown file its manifest does not exclude, or with `csv`, a non-empty registered CSV
    source. Stops at the first one, so a store with memory costs almost nothing to ask.
    `csv=False` asks what the meaning index can build from, which is markdown only."""
    def nonempty(p: Path) -> bool:
        try:
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False
    return any(any(nonempty(p) and not corpora.excluded_file(r, p) for p in _walk_files(r))
               or (csv and any(nonempty(Path(pth)) for pth, _t, _l in csv_sources(r)))
               for r in corpora.roots_of(root))


def skipped_files(root: Path) -> list[tuple[Path, str]]:
    """Files Locket would read in one store but passes over, as (path, why): markdown
    the walk meets, and the CSVs the manifest declares, each a symlink, a hard link,
    not a file, or (markdown only) past MAX_FILE_BYTES. For `doctor`, so a skip is
    reported once rather than reading as a store that holds nothing there."""
    out = []
    declared = [(e[0], True) for e in _own_csv_sources_unchecked(root)]
    walked = [(d / n, False) for d, names in _corpus_dirs(root) for n in names if fnmatch.fnmatch(n, "*.md")]
    for p, is_csv in walked + declared:
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode):
            out.append((p, "a symlink"))
        elif not stat.S_ISREG(st.st_mode):
            out.append((p, "not a plain file"))
        elif st.st_nlink != 1:
            out.append((p, "a hard link"))
        elif st.st_size > fsio.MAX_FILE_BYTES and not is_csv:
            out.append((p, f"over {fsio.MAX_FILE_BYTES // (1024 * 1024)} MB"))
    return out


def _own_csv_sources_unchecked(root: Path) -> list[tuple[Path]]:
    """The declared CSV paths, links included, so `skipped_files` can name the ones
    `_own_csv_sources` drops."""
    entries = trust.read_manifest(root).get("sources")
    out = []
    for e in entries if isinstance(entries, list) else []:
        if isinstance(e, dict) and isinstance(e.get("path"), str):
            pth = Path(e["path"]).expanduser()
            out.append((pth if pth.is_absolute() else Path(root) / pth,))
    return out


# (root, pattern) for each walk whose latest run stopped at the bound, so a caller can say
# its answer is partial (`roles --json` reports `complete`). Keyed by the root exactly as
# passed, unresolved, since the hooks walk under a time budget.
BOUNDED: set[tuple[Path, str]] = set()


def _walk_files(root: Path, pattern: str = "*.md") -> Iterator[Path]:
    """Every readable file under one store matching `pattern`, by the walk above.
    The match follows the platform's case rule, as `Path.glob` does. Only plain
    files (`_regular`): a symlink, dangling or not, is dropped, and so is a hard
    link. The walk stops past MAX_STORE_FILES or MAX_STORE_BYTES, records it, and adds
    (root, pattern) to BOUNDED; a walk that finishes takes it out again."""
    key = (Path(root), pattern)
    if BOUNDED:
        BOUNDED.discard(key)
    count = size = 0
    for d, names in _corpus_dirs(root):
        for n in names:
            p = d / n
            if not (fnmatch.fnmatch(n, pattern) and fsio.regular(p)):
                continue
            count += 1
            try:
                size += os.lstat(p).st_size
            except OSError:
                continue
            if count > fsio.MAX_STORE_FILES or size > fsio.MAX_STORE_BYTES:
                health.health_error("walk", "bound", OSError(
                    f"{root}: walk stopped past {fsio.MAX_STORE_FILES} files or {fsio.MAX_STORE_BYTES} bytes"))
                BOUNDED.add(key)
                return
            yield p


def csv_sources(root: Path) -> list[tuple[Path, str, Optional[str]]]:
    """Reference CSVs registered to this corpus: [(path, text column, label column)].

    From `sources` in `locket.json`, or the older standalone `reference-sources.json`,
    still read. Each entry is {path, text, label}: `text` names the column holding the
    claim, `label` the column that identifies a row in output (an Area). A missing
    file is skipped and a malformed manifest yields [], because this runs inside the
    write-time hook and a guardrail that dies on a bad file blocks the write it
    exists to advise on.
    """
    out: list[tuple[Path, str, Optional[str]]] = []
    seen = set()
    roots = corpora.roots_of(root)
    for r in roots:
        for pth, text, label in _own_csv_sources(r, roots):
            key = pth.resolve()               # two stores registering one CSV is one source
            if key not in seen:
                seen.add(key)
                out.append((pth, text, label))
    return out


def _placed(pth: Path, roots: list[Path]) -> Path:
    """A registered CSV's path as the store's walk would spell it, so its key never turns
    on how the manifest spells it (`sub/../X.csv`, a linked folder). Only the folder is
    resolved: a CSV that is itself a link keeps its own name, and every read refuses it. One
    outside every store has no such spelling: it loses its `..` and keeps any linked folder."""
    real = Path(os.path.realpath(pth.parent)) / pth.name
    for r in roots:
        try:
            return Path(r) / real.relative_to(os.path.realpath(r))
        except ValueError:
            continue
    return real if ".." in pth.parts else pth


def _own_csv_sources(root: Path, roots: list[Path]) -> list[tuple[Path, str, Optional[str]]]:
    """The CSVs one physical store's manifest registers. A relative `path` resolves
    against that store's root; `roots` are every store it is joined with."""
    entries = trust.read_manifest(root).get("sources")
    if not isinstance(entries, list):
        m = Path(root) / manifest.LEGACY_MANIFEST
        if not m.is_file() or not trust.trusted(root):
            return []
        try:
            entries = json.loads(fsio.read_safe(m))
        except (json.JSONDecodeError, OSError):
            return []
    out = []
    try:
        for e in entries:
            pth = Path(e["path"]).expanduser()
            if not pth.is_absolute():
                pth = Path(root) / pth
            pth = _placed(pth, roots)
            if pth.exists() and not corpora.excluded_file(root, pth):
                out.append((pth, e["text"], e.get("label", "")))
    except (KeyError, TypeError):
        return []
    return out


# What a registered CSV that cannot be read raises: that file is skipped, never the corpus.
CSV_ERRORS = (OSError, _csv.Error, UnicodeDecodeError)


# How a CSV row is labelled. memfind fingerprints it, so a change here rebuilds every
# index once; rows reuse their vectors by text, so nothing is re-embedded.
# 3: `<csv key>#<area>`, the CSV's path in the store however the manifest spells it. 2 kept
# the manifest's spelling (`sub/../X.csv`); 1 was the bare file name.
ROW_LABELS = 3


def csv_keys(root: Path, sources: Optional[list[tuple[Path, str, Optional[str]]]] = None,
             roots: Optional[list[Path]] = None) -> dict[Path, str]:
    """{path: key} for every CSV the store registers. A row's label is `<key>#<label
    value>`, so the key is what keeps two CSVs apart: keyed on the file NAME, two
    `RULINGS.csv` in different directories merged into one table for `corpus`,
    `across` and `dupes` alike.

    Inside the store or a joined store the key is the one a markdown file gets (its
    path under the root, or `<label>/<path>`), and it never moves. A CSV registered
    from outside every root is keyed by its bare name, which reads the same on every
    machine, unless that name is taken by another CSV's key; then the outside one
    yields and takes its full path, so a collision costs a long label rather than a
    merged table, and a root `RULINGS.csv` keeps its label whatever is registered
    beside it. Two inside keys can still meet, as when a joined store's label shadows
    a real directory or two joined stores share a label; both then take their full
    paths. Pass the `sources` and `roots`
    a caller already holds; on the write hook each read counts."""
    rs = corpora.roots_of(root) if roots is None else roots
    inside: dict[Path, str] = {}
    outside: dict[Path, str] = {}
    for pth, _text, _label in (csv_sources(root) if sources is None else sources):
        key = corpora.corpus_key(Path(root), pth, rs)
        if Path(key).is_absolute():
            outside[pth] = pth.name
        else:
            inside[pth] = key
    held = Counter(inside.values())
    names = Counter(outside.values())
    keys = {p: (str(p) if held[k] > 1 else k) for p, k in inside.items()}
    keys.update({p: (str(p) if names[k] > 1 or k in held else k) for p, k in outside.items()})
    return keys


def csv_named(root: Path, name: str, bases: Optional[list[Path]] = None,
              sources: Optional[list[tuple[Path, str, Optional[str]]]] = None
              ) -> list[tuple[Path, str, str]]:
    """[(path, text column, key)] of the registered CSVs a written name means, the one
    resolver for every verb and check that takes a CSV by name. In order, the first
    rung that matches wins: the CSV's key exactly (`memory/RULINGS.csv`); a path that
    resolves, from any of `bases` (the store root by default), to a registered file
    (`./RULINGS.csv`, `~/x/R.csv`, `b/../a/R.csv`); a BARE file name, written with no
    path syntax at all, which matches every registered CSV of that name. `./X.csv` is
    a path, so it means the root's X.csv or nothing. More than one match is the caller's to refuse,
    never to pick from, and a path that resolves to nothing matches nothing."""
    srcs = csv_sources(root) if sources is None else sources
    keys = csv_keys(root, srcs)
    exact = [(p, t, keys[p]) for p, t, _l in srcs if keys[p] == name]
    if exact:
        return exact
    written = Path(name).expanduser()
    spots = {os.path.realpath(written if written.is_absolute() else Path(b) / written)
             for b in (bases or [root])}
    located = [(p, t, keys[p]) for p, t, _l in srcs if os.path.realpath(p) in spots]
    if located:
        return located
    return [(p, t, keys[p]) for p, t, _l in srcs if p.name == name]    # whole name: bare only


def _rows_of(pth: Path, textcol: str, labelcol: Optional[str], out: list[tuple[str, str]],
             max_bytes: Optional[int] = None, key: Optional[str] = None) -> None:
    """Append (label, text) for one registered CSV's rows to `out`; raises one of
    CSV_ERRORS. Into the caller's list, so the rows read before a bad one are kept.
    A declared CSV is never capped; pass `max_bytes` for one the store never declared.
    `key` is the CSV's key from `csv_keys`; without one the label falls back to the file name,
    which is only safe for a file read on its own."""
    prefix = key or pth.name
    with fsio.open_safe(pth, newline="", max_bytes=max_bytes) as fh:
        for r in _csv.DictReader(fh):
            t = (r.get(textcol) or "").strip()
            if not t:
                continue
            tag = (r.get(labelcol) or "").strip() if labelcol else ""
            out.append((f"{prefix}#{tag}", t))


def csv_rows_of(pth: Path, textcol: str) -> list[tuple[str, str]]:
    """[(label, text)] for one registered CSV's rows, keeping those read before any
    error, as `csv_rows` does for the whole set."""
    out: list[tuple[str, str]] = []
    try:
        _rows_of(pth, textcol, None, out)
    except CSV_ERRORS:
        pass
    return out


def csv_rows(root: Path) -> list[tuple[str, str]]:
    """[(label, text)] for every registered CSV row, in file order, labelled
    `<csv_key>#<label value>`. Errors in one file skip that file, never raise."""
    out: list[tuple[str, str]] = []
    sources = csv_sources(root)
    keys = csv_keys(root, sources)
    for pth, text, label in sources:
        try:
            _rows_of(pth, text, label, out, key=keys[pth])
        except CSV_ERRORS:
            continue
    return out


def corpus(root: Path, csv: bool = True) -> dict[str, str]:
    """{name: stripped body} for every claim source in the corpus.

    The registered CSVs are IN the corpus, grouped one pseudo-document per label
    (`CLAIMS.csv#dev-loop`), so a row copied into prose is a fork `audit` and the
    write-time gate can see. Measured the other way first: a store whose checks
    read markdown alone reported clean while thirty-two of thirty-three CSV rows
    restated a markdown sentence. `memfind` passes `csv=False` and indexes the
    rows as its own per-row units instead, or they would be embedded twice.
    """
    rs = corpora.roots_of(root)
    docs = {}
    for p in md_files(root):
        # One unreadable file (mode 000, or deleted since the walk) is skipped: raised,
        # it emptied the whole read inside the hook, whose catch-all let the write through.
        try:
            docs[corpora.corpus_key(root, p, rs)] = claims.strip(fsio.read_safe(p))
        except OSError:
            continue
    if csv:
        grouped = defaultdict(list)
        for label, text in csv_rows(root):
            grouped[label].append(claims.strip(text))
        for label, texts in grouped.items():
            docs[label] = "\n".join(texts)
    return docs


def cache_dir(root: Path) -> Path:
    """`~/.locket/cache/<digest of the store's real path>/`. Outside the corpus on
    purpose: a cache inside it is a file anyone shipping the directory controls, so
    a cloned repo could plant ranked text for every hook to print, or symlink the
    cache onto a file the next build would overwrite."""
    real = os.path.realpath(str(root))
    return paths.PATHS.cache / hashlib.sha256(real.encode()).hexdigest()[:16]


def ready_cache_dir(root: Path) -> Path:
    """`cache_dir(root)`, made 0700 where missing; raises RuntimeError where it is a
    link or a directory another user owns, since every write into it is a rename."""
    d = cache_dir(root)
    d.parent.mkdir(parents=True, exist_ok=True)
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError(f"refusing the cache directory {d}: not a directory this user owns")
    return d


CLAIM_CACHE = "claims.json"


def _splitter_version() -> str:
    """CLAIMS_VERSION and a digest of claims.py, so a change to the stop list, the token
    pattern or the strip misses every entry even where nobody bumped the number."""
    try:
        digest = hashlib.sha256(Path(claims.__file__).read_bytes()).hexdigest()[:16]
    except OSError:
        digest = ""
    return f"{claims.CLAIMS_VERSION}:{digest}"


SPLITTER = _splitter_version()
# A file modified this recently is never cached: a filesystem keeps mtime at a coarse
# tick (milliseconds on Linux), so a same-size rewrite inside one tick would leave the
# old claims standing under an unchanged fingerprint. Git calls this "racily clean".
RACY_NS = 2_000_000_000


def _file_claims(p: Path) -> list[claims.Claim]:
    return list(claims.claims(claims.strip(fsio.read_safe(p))))


def _csv_claims(pth: Path, textcol: str, labelcol: Optional[str],
                key: Optional[str] = None) -> list[tuple[str, list[claims.Claim]]]:
    """[(label, claims)] per row of one registered CSV, rows with no claim kept, so
    every label `corpus()` would carry is still a file in the index. A file that
    stops parsing keeps the rows before the fault, as `csv_rows` does."""
    rows: list[tuple[str, str]] = []
    try:
        _rows_of(pth, textcol, labelcol, rows, key=key)
    except CSV_ERRORS:
        pass
    return [(label, list(claims.claims(claims.strip(t)))) for label, t in rows]


class ClaimCache:
    """Each file's claims, kept in `<cache_dir>/claims.json` and reused while the
    file's size, mtime and inode are unchanged, so a hook stops re-reading and
    re-tokenising the corpus and the archive on every write.

    Only an optimisation: an unreadable or foreign cache reads as empty, a failed
    save is dropped, and nothing in it decides anything the files would not."""

    def __init__(self, root: Path):
        self.root, self.path = root, cache_dir(root) / CLAIM_CACHE
        self.entries, self.dirty = self._load(), False

    def _load(self) -> dict:
        try:
            with fsio.open_safe(self.path, max_bytes=None) as f:
                data = json.load(f)
            if data.get("version") == SPLITTER and isinstance(data.get("files"), dict):
                return data["files"]
        except (OSError, ValueError, AttributeError):
            pass
        return {}

    def claims_of(self, key: str, path: Path, make: Callable[..., Any], *args: Any) -> Any:
        """`make(*args)`, or what it returned while `path` stood as it stands now.
        Raises what the stat or `make` raises, so a caller skips that file."""
        st = os.stat(path)                      # before the read: a later write moves it
        fp = [st.st_size, st.st_mtime_ns, st.st_ino]
        hit = self.entries.get(key)
        if isinstance(hit, list) and len(hit) == 2 and hit[0] == fp:
            try:
                return _decode(hit[1], rows="\0" in key)       # a CSV's key carries its columns
            except ValueError:
                pass                            # a damaged entry is a miss, remade below
        value = make(*args)
        if time.time_ns() - st.st_mtime_ns > RACY_NS:
            self.entries[key], self.dirty = [fp, _encode(value)], True
        elif key in self.entries:
            del self.entries[key]
            self.dirty = True
        return value

    def save(self) -> None:
        """Write the cache when it changed, dropping files that are gone."""
        if not self.dirty:
            return
        live = {k: v for k, v in self.entries.items() if os.path.exists(k.split("\0", 1)[0])}
        try:
            ready_cache_dir(self.root)
            fsio.replace_atomic(self.path, json.dumps({"version": SPLITTER, "files": live}),
                                 ".claims.json.")
            self.entries, self.dirty = live, False
        except (OSError, RuntimeError):
            pass


def _encode(value: list) -> list:
    """Claims as JSON: a token set as one space-joined string (tokens hold no space),
    a CSV's rows as [label, claims] pairs."""
    if value and isinstance(value[0][1], list):
        return [[label, _encode(cl)] for label, cl in value]
    return [[s, " ".join(sorted(ts))] for s, ts in value]


def _decode(value: object, rows: bool = False) -> list:
    """`_encode` reversed; raises ValueError on any other shape, so a cache that parses
    as JSON but is not one this code wrote reads as a miss, never as a crash."""
    if not isinstance(value, list):
        raise ValueError("claim cache entry is not a list")
    out: list = []
    for pair in value:
        if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str)):
            raise ValueError("claim cache entry is malformed")
        if rows and isinstance(pair[1], list):
            out.append((pair[0], _decode(pair[1])))
        elif not rows and isinstance(pair[1], str):
            out.append((pair[0], set(pair[1].split())))
        else:
            raise ValueError("claim cache entry is malformed")
    return out


_CACHES: "dict[str, ClaimCache]" = {}


def claim_cache(root: Path) -> "ClaimCache":
    """One ClaimCache per store per process, so the corpus and archive reads of one
    write share a load, and a long-running server keeps it warm."""
    key = str(cache_dir(root))                  # the path, so a test's scratch PATHS never shares one
    if key not in _CACHES:
        _CACHES[key] = ClaimCache(root)
    return _CACHES[key]


def claim_index(root: Path, csv: bool = True) -> claims.ClaimIndex:
    """`corpus(root, csv)` as a ClaimIndex under the same names, its claims from the
    claim cache, for the scorers that read every claim of every file."""
    rs = corpora.roots_of(root)
    cache, index = claim_cache(root), claims.ClaimIndex()
    for p in md_files(root):
        try:
            index.add(corpora.corpus_key(root, p, rs), cache.claims_of(str(p), p, _file_claims, p))
        except OSError:
            continue
    if csv:
        grouped: dict[str, list] = {}
        sources = csv_sources(root)
        keys = csv_keys(root, sources, rs)
        for pth, text, label in sources:
            prefix = keys[pth]
            # the label prefix is part of the cache key, so an entry cached under the
            # older name-only labels is never served back
            key = "\0".join([str(pth), text, label or "", prefix])
            try:
                rows = cache.claims_of(key, pth, _csv_claims, pth, text, label, prefix)
            except OSError:
                continue
            for label, cl in rows:
                grouped.setdefault(label, []).extend(cl)
        for label, cl in grouped.items():
            index.add(label, cl)
    cache.save()
    return index


def archived_claims(root: Path) -> claims.ClaimIndex:
    """Every claim already filed under `<corpus>/archive/`, as a ClaimIndex.

    Read as a PROVENANCE record, never as corpus: `archive` stays in
    EXCLUDED_DIRS, so nothing here is ever scored against or reported as a fork.
    prime-memory-discipline.md §4 requires superseded text be archived BEFORE it is
    rewritten over, so a claim found here was moved or rewritten rather than
    forked, and that is the whole signal.

    ⚠ This makes the archive load-bearing for the write gate. Pruning it, or
    filing a paraphrase where §4 asks for verbatim, silently narrows what the
    gate will forgive.
    """
    cache, index = claim_cache(root), claims.ClaimIndex()
    for p in sorted(_archive_md(root)):
        try:
            index.add(str(p), cache.claims_of(str(p), p, _file_claims, p))
        except OSError:
            continue
    cache.save()
    return index


def _archive_md(root: Path) -> Iterator[Path]:
    """Markdown under every directory named `archive` inside the store's members
    (`memory/archive/` under the council home, `archive/` in a flat store) and
    inside each joined store's, so a move out of any member surface keeps its
    provenance. Skips a nested store, a dot-directory and any other excluded
    directory on the way down."""
    for r in corpora.roots_of(root):
        yield from _own_archive_md(r)


def _own_archive_md(root: Path) -> Iterator[Path]:
    # Each `archive/` is found as a child of a directory the walk enters, because
    # the walk prunes `archive` itself while it stays in `excluded_dirs`. An
    # archive carrying its own manifest is a nested store, not provenance. A host
    # root's own `archive/` is host state like its other directories.
    root = Path(root)
    hosted = corpora.settings(root)["members"] is not None
    for d, _ in _corpus_dirs(root):
        if hosted and d == root:
            continue
        a = d / "archive"
        if a.is_dir() and not a.is_symlink() and not manifest.has_manifest(a):
            found = []
            for dirpath, _dirnames, filenames in os.walk(a):     # never through a linked directory
                found += [Path(dirpath) / n for n in filenames
                          if n.endswith(".md") and fsio.regular(Path(dirpath) / n)]
                if len(found) > fsio.MAX_STORE_FILES:
                    health.health_error("walk", "bound", OSError(f"{a}: archive past {fsio.MAX_STORE_FILES} files"))
                    break
            yield from sorted(found[:fsio.MAX_STORE_FILES])


def subtract_archived(added: str, arch: claims.ClaimIndex) -> str:
    """`added` with every claim that is already archived removed.

    The gate asks "is this text novel?" as a proxy for "is this fact new?", and
    the proxy breaks whenever text MOVES. Provenance separates the two, and it is
    a subtraction rather than a new threshold: a pure relocation reduces to
    nothing and exits on the length check without the live corpus ever being
    read, while a move carrying one new sentence is still scored on that
    sentence.

    ⚠ Returns STRIPPED text and strips internally, because `corpus()` stores
    stripped bodies. Comparing raw text against them matches nothing and no-ops
    silently while looking exactly like a working patch, so owning the strip here
    is what makes that mismatch impossible rather than merely tested for.

    Granularity is the CLAIM, which is the unit `score_against` consumes.
    Subtracting whole LINES cannot work at either setting, and both were measured
    against a real relocation: dropping a line on any archived claim carries an
    unrelated new claim out of reach of the scorer, and dropping it only when
    every claim is archived misses a compressed rewrite entirely, where each line
    mixes reused and new material. ⚠ This is why the holding-space path must NOT
    use this function: `_entry_lines` groups by line to keep a dated entry
    attached to its date, and re-emitting claims severs the two.

    Cost is added claims by archived claims, 0.27s against a 6,539-claim archive
    for a 25KB whole-file write and near-nil for an ordinary edit. It grows with
    the archive, which only ever grows.
    """
    if not arch:
        return claims.strip(added)
    if not isinstance(arch, claims.ClaimIndex):
        arch = claims.ClaimIndex([("", [("", ts) for ts in arch])])
    return "\n".join(s for s, ts in claims.claims(claims.strip(added))
                     if not arch.holds(ts, claims.FIRE_FLOOR))
