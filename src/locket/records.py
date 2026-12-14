"""Record schemas: the shape a manifest's `record_schemas` declares for a structured
markdown file (an op, a research record, a cycle log), and `conformance`, which judges one
change to such a file against it.

A change is judged as a before-and-after pair, never as the act that made it, so the same
function serves the write gate (the file on disk against the text about to land) and
`locket conform --before` (a copy taken before a cycle against the file after it). The
two texts are diffed line by line after trailing whitespace is dropped, so a line present
on both sides is unchanged and a reformatting Write judges nothing.

Each finding carries its class, because the classes take different postures:

- `row`: a rule decidable from one changed line (a line shape, a heading pattern, a
  frontmatter value, a `Load [[skill]]` that names no skill). Refused in every session,
  the ledger-row precedent.
- `position`: where a new entry went, or an entry removed or rewritten against its
  section's `removal`. Warns in a supervised session, where refusing sends a legitimate fix
  to the shell, which nothing sees; refused under CLAUDE_AUTONOMOUS.
- `state`: a rule over the whole file after the change (required headings in order,
  required frontmatter keys). Only a finding the change introduces counts, so a file
  already off its schema never locks every later edit; a `legacy` file is exempt.
- `nest`: an op's place among its siblings (its parent resolves and names it, one op
  claims it, no loop, at most MAX_DEPTH levels). Warns supervised, refused autonomous.
"""
import difflib
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Optional

import corpora
import fsio
import manifest
import trust

ROW, PLACE, STATE, NEST = "row", "position", "state", "nest"
CLASSES = (ROW, PLACE, STATE, NEST)

# An op's phase line and a skill named for loading in one. Ops are the only nested
# records, so the nest rules and the phase-tick message read this one grammar.
PHASE = re.compile(r"- \[([ xX])\] (\d+)\.[ \t]*(.*)")
LOAD = re.compile(r"\bLoad \[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
OP_REF = re.compile(r"(\S+?)#(\d+)")
HEADING = re.compile(r"(#{1,6})[ \t]+\S")
FENCE = re.compile(r"(`{3,}|~{3,})")
FM_LINE = re.compile(r"([A-Za-z_][\w-]*):[ \t]*(.*)")

ENTRIES = ("top", "bottom", "any")
UNITS = ("line", "heading")
REMOVALS = ("forbidden", "allowed", "in-place")
TYPES = ("string", "date", "skill-ref", "op-ref")
MAX_DEPTH = 8           # levels a nest may reach; fixed, not configurable
MAX_LINES = 10_000      # past this either side of a write, the gate gives no verdict: 20k identical
                        # lines took the matcher 8 s against a 10 s hook budget

# The record branch's two leads. The gate rewrites the warning's into the refusal's when
# the corpus branch refuses the same write, so both live here, once.
RECORD_WARN = "in ways that warn in a supervised session"
RECORD_STOP = "and the write is refused for the reason below"


class Finding(NamedTuple):
    cls: str        # one of CLASSES
    line: int       # 1-based, in the text after the change (before it, for a removal); 0 for the file
    text: str

    def shown(self) -> str:
        return f"[{self.cls}] " + (f"line {self.line}: " if self.line else "") + self.text


# ---------------------------------------------------------------- which schema governs a file

@lru_cache(maxsize=256)
def glob_rx(pattern: str) -> re.Pattern:
    """A store-relative glob as a regex over a posix path: `*` and `?` stop at a `/`,
    `**/` spans any number of directories, `[...]` is a class. `Path.glob` reads the
    same pattern the same way, so the overlap check and the gate agree."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        c = pattern[i]
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[" and "]" in pattern[i + 2:]:
            j = pattern.index("]", i + 2)
            body = pattern[i + 1:j]
            out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


class Governed(NamedTuple):
    schema: dict
    pattern: str
    root: Path          # the store whose manifest declares the pattern
    rel: str            # the file's path relative to that store


def schema_for(path: fsio.StrPath) -> Optional[Governed]:
    """The record schema governing `path`, or None: the first `record_schemas` entry,
    in any trusted store composing the corpus the path sits in, whose pattern matches the
    path relative to that store. The path need not exist."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if len(str(p)) > fsio.PATH_MAX:
        return None
    phys = corpora.phys_root_of(p.parent)
    if phys is None:
        return None
    for r in corpora.roots_of(corpora.top_of(phys)):
        entries = trust.read_manifest(r).get("record_schemas")
        if not isinstance(entries, list):
            continue
        try:
            rel = p.relative_to(r).as_posix()
        except ValueError:
            continue
        for e in entries:
            if (isinstance(e, dict) and isinstance(e.get("pattern"), str) and isinstance(e.get("schema"), dict)
                    and manifest.inside(e["pattern"]) and glob_rx(e["pattern"]).match(rel)):
                return Governed(e["schema"], e["pattern"], r, rel)
    return None


def governed_files(root: Path) -> dict[Path, Governed]:
    """Every existing file a `record_schemas` pattern governs in the corpus `root`."""
    out: dict[Path, Governed] = {}
    for r in corpora.roots_of(corpora.top_of(root)):
        for e in trust.read_manifest(r).get("record_schemas") or []:
            if not (isinstance(e, dict) and isinstance(e.get("pattern"), str) and manifest.inside(e["pattern"])):
                continue
            for f in sorted(r.glob(e["pattern"])):
                if f.is_file() and f not in out:
                    g = schema_for(f)
                    if g is not None:
                        out[f] = g
    return out


# ---------------------------------------------------------------- validation (locket schema <dir>)

def _rx_ok(rx: object, where: str, out: list[str]) -> None:
    if not isinstance(rx, str):
        return
    try:
        re.compile(rx)
    except re.error as e:
        out.append(f"{where}: regex {rx!r} does not compile ({e})")


def _type_ok(t: object) -> bool:
    return isinstance(t, str) and (t in TYPES or _enum_values(t) is not None)


def _enum_values(t: str) -> Optional[list[str]]:
    """The values of an `enum:[a, b, c*]` type, or None for any other type text."""
    m = re.fullmatch(r"enum:\[(.*)\]", t.strip())
    return [v.strip() for v in m.group(1).split(",") if v.strip()] if m else None


def _check_section(s: dict, where: str, out: list[str]) -> None:
    unit = s.get("entry-unit", "line")
    if unit not in UNITS:
        out.append(f"{where}.entry-unit: {unit!r} is not one of {', '.join(UNITS)}")
    if unit == "heading" and not s.get("heading"):
        out.append(f"{where}: an entry-unit of heading needs `heading`, the pattern its entries' headings take")
    elif unit == "heading" and isinstance(s.get("heading"), str) and not _heading_level(s["heading"]):
        out.append(f"{where}.heading: {s['heading']!r} must open with its level's `#` run (`## ...`), "
                   f"which names the entries' heading level")
    if unit == "line" and not s.get("at"):
        out.append(f"{where}: a section of lines needs `at`, the regex of the heading opening it")
    ent = s.get("entries", "any")
    if isinstance(ent, str) and ent.startswith("after "):
        _rx_ok(ent[6:], f"{where}.entries", out)
    elif ent not in ENTRIES:
        out.append(f"{where}.entries: {ent!r} is not one of {', '.join(ENTRIES)} or `after <heading-regex>`")
    if s.get("removal", "allowed") not in REMOVALS:
        out.append(f"{where}.removal: {s.get('removal')!r} is not one of {', '.join(REMOVALS)}")
    for k in ("at", "heading"):
        _rx_ok(s.get(k), f"{where}.{k}", out)
    for i, rx in enumerate(s.get("line") or []):
        _rx_ok(rx, f"{where}.line[{i}]", out)
    if isinstance(s.get("fold"), dict):
        _rx_ok(s["fold"].get("below"), f"{where}.fold.below", out)


def check_schema(sch: dict, where: str) -> list[str]:
    """Findings for one schema's vocabulary: a type, unit, removal or entries value this
    module does not read, and every regex that does not compile."""
    out: list[str] = []
    fm: dict = sch["frontmatter"] if isinstance(sch.get("frontmatter"), dict) else {}
    for k, t in (fm.get("keys") or {}).items():
        if not _type_ok(t):
            out.append(f"{where}.frontmatter.keys.{k}: {t!r} is not one of {', '.join(TYPES)} or enum:[...]")
    for k in fm.get("required") or []:
        if k not in (fm.get("keys") or {}):
            out.append(f"{where}.frontmatter.required: {k!r} is not among the keys")
    for i, rx in enumerate(sch.get("headings") or []):
        _rx_ok(rx, f"{where}.headings[{i}]", out)
    for i, s in enumerate(sch.get("sections") or []):
        if isinstance(s, dict):
            _check_section(s, f"{where}.sections[{i}]", out)
    return out


def validate(entries: object, root: Path) -> list[str]:
    """Findings for a manifest's `record_schemas` past its JSON structure: a pattern that
    leaves the store, a schema's vocabulary and regexes, and an existing file two patterns
    match, since only the first would govern it."""
    if not isinstance(entries, list):
        return []
    out: list[str] = []
    hits: dict[str, list[int]] = {}
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            continue
        pat, sch = e.get("pattern"), e.get("schema")
        if isinstance(sch, dict):
            out += check_schema(sch, f"record_schemas[{i}].schema")
        if not isinstance(pat, str):
            continue
        if not manifest.inside(pat):
            out.append(f"record_schemas[{i}].pattern: {pat!r} leaves the store")
            continue
        try:
            for f in root.glob(pat):
                if f.is_file():
                    hits.setdefault(f.relative_to(root).as_posix(), []).append(i)
        except (OSError, ValueError, NotImplementedError) as ex:
            out.append(f"record_schemas[{i}].pattern: {pat!r} cannot be walked ({ex})")
    for rel, idx in sorted(hits.items()):
        if len(idx) > 1:
            out.append(f"record_schemas: {rel} matches patterns {', '.join(f'[{i}]' for i in idx)}; "
                       f"only the first governs it")
    return out


# ---------------------------------------------------------------- reading a record

class Doc:
    """A record's lines with trailing whitespace dropped, its frontmatter span and its
    heading levels (0 for a line that is no heading; a fenced block holds none)."""

    def __init__(self, text: str):
        lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")]
        if lines and lines[-1] == "":
            lines.pop()
        self.lines = lines
        self.fm: Optional[tuple[int, int]] = None
        if lines and lines[0] == "---":
            end = next((i for i in range(1, len(lines)) if lines[i] in ("---", "...")), None)
            if end is not None:
                self.fm = (1, end)
        self.body = self.fm[1] + 1 if self.fm else 0
        self.level = [0] * len(lines)
        fence: Optional[str] = None         # the opening run of the fence we are inside
        for i in range(self.body, len(lines)):
            f = FENCE.match(lines[i].lstrip())
            if f and fence is None:
                fence = f.group(1)
                continue
            if fence is not None:
                # only a bare run of the same mark, at least as long, closes a fence
                if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) \
                        and not lines[i].lstrip()[len(f.group(1)):].strip():
                    fence = None
                continue
            m = HEADING.match(lines[i])
            if m:
                self.level[i] = len(m.group(1))

    def front(self) -> dict[str, tuple[str, int]]:
        """{key: (value, line index)} of the frontmatter; quotes around a value dropped."""
        out: dict[str, tuple[str, int]] = {}
        if self.fm:
            for i in range(*self.fm):
                m = FM_LINE.fullmatch(self.lines[i])
                if m and m.group(1) not in out:
                    out[m.group(1)] = (_unquote(m.group(2)), i)
        return out

    def block_end(self, h: int) -> int:
        """The index past heading `h`'s block: the next heading at its level or above."""
        lv = self.level[h]
        return next((i for i in range(h + 1, len(self.lines)) if 0 < self.level[i] <= lv), len(self.lines))

    def first_heading(self, rx: str, start: int = 0) -> Optional[int]:
        return next((i for i in range(max(start, self.body), len(self.lines))
                     if self.level[i] and _search(rx, self.lines[i])), None)


def _unquote(v: str) -> str:
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"" else v


def _search(rx: str, line: str) -> bool:
    try:
        return re.search(rx, line[:fsio.MAX_SCAN]) is not None
    except re.error:
        return False


def _full(rx: str, line: str) -> bool:
    try:
        return len(line) <= fsio.MAX_SCAN and re.fullmatch(rx, line) is not None
    except re.error:
        return False


def _heading_level(rx: str) -> int:
    """The heading level an entry pattern names: the `#` run it opens with."""
    m = re.match(r"\^?((?:\\?#)+)", rx)
    return m.group(1).count("#") if m else 0


class Region(NamedTuple):
    start: int          # first line the section owns
    end: int            # past its last
    entries_from: int   # first line that can hold an entry; before it, a new entry is out of place
    level: int          # the entry heading level, for a section of headings; else 0


def regions(doc: Doc, sections: list[dict]) -> list[Optional[Region]]:
    """Each section's span in `doc`, or None where its heading or anchor is absent. A
    section of lines runs from its `at` heading to the next heading at that level or
    above; a section of headings from its `after` anchor's block (else its first entry)
    to the next heading above the entry level."""
    out: list[Optional[Region]] = []
    for s in sections:
        ent = str(s.get("entries", "any"))
        anchor = ent[6:] if ent.startswith("after ") else None
        if s.get("entry-unit", "line") == "heading":
            lv = _heading_level(str(s.get("heading", "")))
            if anchor is not None:
                a = doc.first_heading(anchor)
                start = doc.block_end(a) if a is not None else None
            else:
                start = next((i for i in range(doc.body, len(doc.lines))
                              if doc.level[i] == lv and _full(str(s["heading"]), doc.lines[i])), None)
            if start is None or not lv:
                out.append(None)
                continue
            end = next((i for i in range(start, len(doc.lines)) if 0 < doc.level[i] < lv), len(doc.lines))
            out.append(Region(start, end, start, lv))
            continue
        h = doc.first_heading(str(s.get("at", ""))) if s.get("at") else None
        if h is None:
            out.append(None)
            continue
        end = doc.block_end(h)
        frm = h + 1
        if anchor is not None:
            a = next((i for i in range(h, end) if _search(anchor, doc.lines[i])), None)
            frm = a + 1 if a is not None else frm
        out.append(Region(h + 1, end, frm, 0))
    return out


def owners(doc: Doc, regs: list[Optional[Region]]) -> list[Optional[int]]:
    """The index of the section owning each line, the first listed winning an overlap."""
    own: list[Optional[int]] = [None] * len(doc.lines)
    for k, r in enumerate(regs):
        if r is None:
            continue
        for i in range(r.start, r.end):
            if own[i] is None:
                own[i] = k
    return own


def diff(a: list[str], b: list[str]) -> tuple[list[int], list[int], list[tuple[int, int]]]:
    """(added after-indices, removed before-indices, rewritten (before, after) pairs). A
    replaced run pairs line for line as rewrites in place; its surplus is added or removed.

    Blank lines are left out of the match: no rule judges one, and a long record's
    hundreds of identical blanks drove the matcher quadratic (28 s on 40k lines). The
    common head and tail are trimmed first, being unchanged by definition."""
    ia = [i for i, ln in enumerate(a) if ln.strip()]
    ib = [j for j, ln in enumerate(b) if ln.strip()]
    xa, xb = [a[i] for i in ia], [b[j] for j in ib]
    p = 0
    while p < len(xa) and p < len(xb) and xa[p] == xb[p]:
        p += 1
    q = 0
    while q < len(xa) - p and q < len(xb) - p and xa[-1 - q] == xb[-1 - q]:
        q += 1
    added: list[int] = []
    removed: list[int] = []
    rewritten: list[tuple[int, int]] = []
    sm = difflib.SequenceMatcher(None, xa[p:len(xa) - q], xb[p:len(xb) - q], autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        i1, i2, j1, j2 = i1 + p, i2 + p, j1 + p, j2 + p
        k = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        rewritten.extend((ia[i], ib[j]) for i, j in zip(range(i1, i1 + k), range(j1, j1 + k), strict=True))
        if tag in ("delete", "replace"):
            removed.extend(ia[i] for i in range(i1 + k, i2))
        if tag in ("insert", "replace"):
            added.extend(ib[j] for j in range(j1 + k, j2))
    return added, removed, rewritten


# ---------------------------------------------------------------- the rules

def _fits(line: str, level: int, s: dict) -> Optional[str]:
    """Why `line` breaks section `s`'s row-local shape, or None where it fits."""
    unit = s.get("entry-unit", "line")
    if unit == "heading" and level and level == _heading_level(str(s.get("heading", ""))):
        rx = str(s.get("heading"))
        return None if _full(rx, line) else f"an entry heading off its pattern /{rx}/: {fsio.relay(line, 120)}"
    if unit == "line" and level and s.get("heading"):
        rx = str(s["heading"])
        return None if _full(rx, line) else f"a heading off its pattern /{rx}/: {fsio.relay(line, 120)}"
    shapes = s.get("line") or []
    if shapes and not any(_full(str(rx), line) for rx in shapes):
        return f"fits no line shape of its section ({' | '.join(f'/{x}/' for x in shapes)}): {fsio.relay(line, 120)}"
    return None


def _type_problem(t: str, value: str, store: Path) -> Optional[str]:
    if "\x00" in value:
        return "carries a NUL character"
    if t == "string":
        return None if value else "is empty"
    if t == "date":
        try:
            date.fromisoformat(value)
            return None if re.fullmatch(r"\d{4}-\d\d-\d\d", value) else f"{value!r} is not YYYY-MM-DD"
        except ValueError:
            return f"{value!r} is not a YYYY-MM-DD date"
    if t == "skill-ref":
        return _skill_problem(value.strip("[]"), store)
    if t == "op-ref":
        return None if OP_REF.fullmatch(value) else f"{value!r} is not <file>#<phase number>"
    vals = _enum_values(t) or []
    ok = any(value == v or (v.endswith("*") and value.startswith(v[:-1]) and len(value) > len(v) - 1)
             for v in vals)
    return None if ok else f"{value!r} is not one of {' | '.join(vals)}"


def _skill_problem(name: str, store: Path) -> Optional[str]:
    name = name.strip()
    if not name or not re.fullmatch(r"[\w.:-]+", name) or ".." in name:
        return f"{name!r} is not a skill name"
    if ":" in name:                     # a plugin's skill (`plugin:skill`) lives outside the store
        return None
    return None if (store / "skills" / name / "SKILL.md").is_file() else \
        f"[[{name}]] names no skill (no skills/{name}/SKILL.md in {store})"


def _frontmatter_row(doc: Doc, i: int, schema: dict, store: Path) -> Optional[str]:
    fm = schema.get("frontmatter")
    if not isinstance(fm, dict):
        return None
    line = doc.lines[i]
    if not line.strip() or line[:1] in " \t" or line.startswith("- ") or line.startswith("#"):
        return None                       # a continuation, a list item or a comment
    m = FM_LINE.fullmatch(line)
    if not m:
        return f"frontmatter line is not `key: value`: {fsio.relay(line, 120)}"
    keys = fm.get("keys") or {}
    if m.group(1) not in keys:
        return f"frontmatter key {m.group(1)!r} is not in the schema ({', '.join(keys)})"
    why = _type_problem(str(keys[m.group(1)]), _unquote(m.group(2)), store)
    return f"frontmatter {m.group(1)}: {why}" if why else None


def _row_rules(doc: Doc, own: list[Optional[int]], sections: list[dict], changed: list[int],
               schema: dict, store: Path) -> list[Finding]:
    out = []
    for j in changed:
        line = doc.lines[j]
        if not line.strip():
            continue
        if doc.fm and doc.fm[0] <= j < doc.fm[1]:
            why = _frontmatter_row(doc, j, schema, store)
        elif (k := own[j]) is not None:
            why = _fits(line, doc.level[j], sections[k])
        else:
            why = None
        if why:
            out.append(Finding(ROW, j + 1, why))
        if own[j] is not None and PHASE.fullmatch(line):     # a governed phase line
            for name in LOAD.findall(line):
                bad = _skill_problem(name, store)
                if bad:
                    out.append(Finding(ROW, j + 1, f"Load {bad}"))
    return out


def _fold_line(s: dict, doc: Doc, i: int, tier: Optional[str]) -> bool:
    """Whether line `i` lies in the span section `s`'s fold tier may remove and reorder."""
    fold = s.get("fold")
    if not (tier and isinstance(fold, dict) and fold.get("tier") == tier and fold.get("below")):
        return False
    b = doc.first_heading(str(fold["below"]))
    return b is not None and i >= doc.block_end(b)


def _removal_rules(a: Doc, b: Doc, oa: list[Optional[int]], ob: list[Optional[int]], sections: list[dict],
                   removed: list[int], rewritten: list[tuple[int, int]], tier: Optional[str]) -> list[Finding]:
    out = []
    for i in removed:
        k = oa[i]
        if k is None or not a.lines[i].strip() or sections[k].get("removal", "allowed") == "allowed":
            continue
        if not _fold_line(sections[k], a, i, tier):
            out.append(Finding(PLACE, i + 1, f"removes a line from a section whose removal is "
                                             f"{sections[k].get('removal')}: {fsio.relay(a.lines[i], 120)}"))
    for i, j in rewritten:
        k = ob[j] if ob[j] is not None else oa[i]
        if k is None or sections[k].get("removal", "allowed") != "forbidden" or not a.lines[i].strip():
            continue
        if not _fold_line(sections[k], a, i, tier):
            out.append(Finding(PLACE, j + 1, f"rewrites a line in a section whose removal is forbidden: "
                                             f"{fsio.relay(a.lines[i], 120)}"))
    return out


def _entries(doc: Doc, r: Region, s: dict) -> list[int]:
    """The line opening each entry of a section, in order."""
    if s.get("entry-unit", "line") == "heading":
        return [i for i in range(r.entries_from, r.end) if doc.level[i] == r.level]
    return [i for i in range(r.entries_from, r.end) if doc.lines[i].strip() and not doc.level[i]]


def _position_rules(b: Doc, regs: list[Optional[Region]], sections: list[dict], added: set[int],
                    tier: Optional[str]) -> list[Finding]:
    out = []
    for k, s in enumerate(sections):
        r, where = regs[k], str(s.get("entries", "any"))
        if r is None or where == "any":
            continue
        heads = _entries(b, r, s)
        if where.startswith("after ") and s.get("entry-unit", "line") == "heading":
            # an entry inserted above its anchor sits outside the section altogether
            heads_rx = str(s.get("heading"))
            for j in sorted(added):
                if j < r.start and b.level[j] == r.level and _full(heads_rx, b.lines[j]):
                    out.append(Finding(PLACE, j + 1, f"a new entry above its anchor /{where[6:]}/"))
        new = [j for j in heads if j in added and not _fold_line(s, b, j, tier)]
        old = [j for j in heads if j not in added]
        for j in new:
            if where == "bottom" and any(o > j for o in old):
                out.append(Finding(PLACE, j + 1, "a new entry that is not at the bottom of its section"))
            elif where != "bottom" and any(o < j for o in old):
                spot = "at the top of its section" if where == "top" else f"directly after /{where[6:]}/"
                out.append(Finding(PLACE, j + 1, f"a new entry that is not {spot}"))
    return out


def _state_rules(doc: Doc, schema: dict, path: Path, store: Path,
                 docs: Optional[dict[Path, Doc]] = None) -> list[Finding]:
    out = []
    fm = schema.get("frontmatter")
    if isinstance(fm, dict):
        have = doc.front()
        for k in fm.get("required") or []:
            if not have.get(k, ("", 0))[0]:
                out.append(Finding(STATE, 0, f"frontmatter key {k!r} is required"))
    at = doc.body
    for rx in schema.get("headings") or []:
        h = doc.first_heading(str(rx), at)
        if h is None:
            out.append(Finding(STATE, 0, f"required heading /{rx}/ is missing or out of order"))
        else:
            at = h + 1
    try:
        return out + nest_rules(doc, schema, path, store, docs)
    except Exception as e:  # noqa: BLE001  a nest that cannot be read loses its findings, never the others
        import health
        health.health_error("hook", "nest", e)
        return out


def conformance(before: str, after: str, schema: dict, path: fsio.StrPath, store: fsio.StrPath,
                tier: Optional[str] = None, legacy: Optional[bool] = None) -> list[Finding]:
    """Every finding the change from `before` to `after` draws under `schema`, for the
    record at `path` in `store`. `tier` is the cycle that made the change, for a section's
    fold exemption; None in a session. `legacy` defaults to whether the file is listed in
    the schema's `legacy`, which exempts it from state and nest rules."""
    a, b = Doc(before), Doc(after)
    if a.lines == b.lines:
        return []
    path, store = Path(path), Path(store)
    sections = [s for s in schema.get("sections") or [] if isinstance(s, dict)]
    added, removed, rewritten = diff(a.lines, b.lines)
    ra, rb = regions(a, sections), regions(b, sections)
    oa, ob = owners(a, ra), owners(b, rb)
    changed = sorted(set(added) | {j for _i, j in rewritten})
    out = _row_rules(b, ob, sections, changed, schema, store)
    out += _removal_rules(a, b, oa, ob, sections, removed, rewritten, tier)
    out += _position_rules(b, rb, sections, set(added), tier)
    if legacy is None:
        legacy = is_legacy(schema, path, store)
    if not legacy and b.lines:              # a deleted file has no state to judge
        docs = sibling_docs(schema, path) if isinstance(schema.get("nest"), dict) else {}
        was = {f.text for f in _state_rules(a, schema, path, store, docs)} if a.lines else set()
        out += [f for f in _state_rules(b, schema, path, store, docs) if f.text not in was]
    return out


def is_legacy(schema: dict, path: Path, store: Path) -> bool:
    """Whether `legacy` lists the file, each entry a glob over its path relative to the
    store. A path outside the store is never legacy."""
    try:
        rel = Path(path).absolute().relative_to(Path(store).absolute()).as_posix()
    except ValueError:
        return False
    return any(isinstance(x, str) and glob_rx(x).match(rel) for x in schema.get("legacy") or [])


CHECKBOX = re.compile(r"- \[[ xX]\] \S")


def positionless(added: str, schema: dict, store: fsio.StrPath) -> list[Finding]:
    """Row-local findings for lines with no position (a Codex patch's `+` lines). Only a
    line that plainly belongs to a section is judged, since where it lands is unknown: a
    frontmatter line of a declared key (its value), a heading at an entry-unit section's
    level (that section's pattern), and a checkbox line (some section's line shapes, and a
    phase line's `Load [[skill]]`). Prose, other headings and other keys pass unjudged."""
    store = Path(store)
    sections = [s for s in schema.get("sections") or [] if isinstance(s, dict)]
    fm: dict = schema["frontmatter"] if isinstance(schema.get("frontmatter"), dict) else {}
    keys = fm.get("keys") or {}
    entry_heads = [s for s in sections if s.get("entry-unit") == "heading" and s.get("heading")]
    shaped = [s for s in sections if s.get("line")]
    out = []
    for line in added.split("\n"):
        line = line.rstrip()
        m = FM_LINE.fullmatch(line)
        h = HEADING.match(line)
        if m and m.group(1) in keys:
            why = _type_problem(str(keys[m.group(1)]), _unquote(m.group(2)), store)
            if why:
                out.append(Finding(ROW, 0, f"frontmatter {m.group(1)}: {why}"))
        elif h:
            mine = [s for s in entry_heads if _heading_level(str(s["heading"])) == len(h.group(1))]
            if mine and not any(_full(str(s["heading"]), line) for s in mine):
                out.append(Finding(ROW, 0, f"an entry heading off its pattern: {fsio.relay(line, 120)}"))
        elif CHECKBOX.match(line) and shaped:
            if not any(_full(str(rx), line) for s in shaped for rx in s["line"]):
                out.append(Finding(ROW, 0, f"fits no line shape in this schema: {fsio.relay(line, 120)}"))
            elif PHASE.fullmatch(line):
                out += [Finding(ROW, 0, f"Load {bad}") for bad in
                        (_skill_problem(n, store) for n in LOAD.findall(line)) if bad]
    return out


# ---------------------------------------------------------------- nest rules (ops)

def _resolve(ref: str, child: Path, store: Path, writing: Optional[Path] = None) -> Optional[Path]:
    """The file an op-ref's file part names, beside `child` or at the store root, inside
    the store; `writing` counts as existing, being the file about to land."""
    for c in (child.parent / ref, store / ref):
        try:
            q = c.resolve()
            if (q.is_file() or q == writing) and store.resolve() in q.parents:
                return q
        except (OSError, RuntimeError, ValueError):     # ValueError: a NUL in the name
            continue
    return None


def _names(line: str, name: str) -> bool:
    return re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", line) is not None


def phase_line(doc: Doc, n: int) -> Optional[str]:
    for ln in doc.lines[doc.body:]:
        m = PHASE.fullmatch(ln)
        if m and int(m.group(2)) == n:
            return ln
    return None


def _phase_lines(doc: Doc) -> list[str]:
    return [ln for ln in doc.lines[doc.body:] if PHASE.fullmatch(ln)]


def sibling_docs(schema: dict, path: Path) -> dict[Path, Doc]:
    """The other files beside `path` that this same schema governs, each read once."""
    try:
        sibs = sorted(q.resolve() for q in path.parent.glob("*" + path.suffix)
                      if q.is_file() and q.resolve() != path.resolve())
    except (OSError, ValueError):
        return {}
    out = {}
    for q in sibs:
        g = schema_for(q)
        if g is not None and g.schema == schema:
            out[q] = Doc(fsio.read_or_empty(q))
    return out


def nest_rules(doc: Doc, schema: dict, path: Path, store: Path,
               docs: Optional[dict[Path, Doc]] = None) -> list[Finding]:
    """An op's place in its nest, read from `doc` for this file and from disk for the
    others: its parent resolves and that phase names it, one op names it, the chain up has
    no loop and stays within MAX_DEPTH, and every child pointing here is still named.
    `docs` is `sibling_docs`, built once by a caller judging two texts."""
    nest = schema.get("nest")
    if not isinstance(nest, dict):
        return []
    key = str(nest.get("key") or "parent")
    out: list[Finding] = []
    docs = sibling_docs(schema, path) if docs is None else docs
    ref = doc.front().get(key, ("", 0))[0]
    m = OP_REF.fullmatch(ref) if ref else None
    if m:
        parent, n = _resolve(m.group(1), path, store), int(m.group(2))
        if parent is None:
            out.append(Finding(NEST, 0, f"{key} {ref!r} resolves to no file in the store"))
        else:
            pdoc = docs.get(parent) or Doc(fsio.read_or_empty(parent))
            line = phase_line(pdoc, n)
            if line is None:
                out.append(Finding(NEST, 0, f"{key} {parent.name} has no phase {n}"))
            elif not _names(line, path.name):
                out.append(Finding(NEST, 0, f"phase {n} of {parent.name} does not name {path.name}; "
                                            f"write the parent's phase line first"))
        out += _walk(path, ref, key, store, docs)
    claims = {q: [ln for ln in _phase_lines(d)] for q, d in docs.items()}
    claim = [q.name for q, lines in claims.items() if any(_names(ln, path.name) for ln in lines)]
    if len(claim) > 1:
        out.append(Finding(NEST, 0, f"{path.name} is claimed by {len(claim)} ops ({', '.join(claim)}); one may"))
    mine = _phase_lines(doc)
    for q in docs:                          # an op this file claims that another already does
        if any(_names(ln, q.name) for ln in mine):
            also = [o.name for o, lines in claims.items() if o != q and any(_names(ln, q.name) for ln in lines)]
            if also:
                out.append(Finding(NEST, 0, f"{q.name} is already claimed by {', '.join(also)}; one op may"))
    for q, d in docs.items():
        cm = OP_REF.fullmatch(d.front().get(key, ("", 0))[0])
        if cm and _resolve(cm.group(1), q, store) == path.resolve():
            line = phase_line(doc, int(cm.group(2)))
            if line is None or not _names(line, q.name):
                out.append(Finding(NEST, 0, f"child {q.name} points at phase {cm.group(2)}, which no longer "
                                            f"names it; close the child first"))
    return out


def _walk(path: Path, ref: str, key: str, store: Path, docs: dict[Path, Doc]) -> list[Finding]:
    seen, chain, cur, depth = {path.resolve()}, [path.name], path, 0
    while ref:
        m = OP_REF.fullmatch(ref)
        nxt = _resolve(m.group(1), cur, store, writing=path.resolve()) if m else None
        if nxt is None:
            return []
        depth += 1
        chain.append(nxt.name)
        if nxt in seen:
            return [Finding(NEST, 0, "the nest loops: " + " -> ".join(chain))]
        if depth > MAX_DEPTH:
            return [Finding(NEST, 0, f"the nest is deeper than {MAX_DEPTH} levels: " + " -> ".join(chain))]
        seen.add(nxt)
        d = docs.get(nxt) or Doc(fsio.read_or_empty(nxt))
        cur, ref = nxt, d.front().get(key, ("", 0))[0]
    return []


# ---------------------------------------------------------------- the phase-tick nudge

def tick_message(before: str, after: str, path: fsio.StrPath, store: fsio.StrPath) -> Optional[str]:
    """Where a change ticks a phase (`- [ ] N.` to `- [x] N.` in place), the next open
    phase's text and the skills its `Load [[skill]]` names, as a nudge; else None."""
    a, b = Doc(before), Doc(after)
    _, _, rewritten = diff(a.lines, b.lines)
    ticked = []
    for i, j in rewritten:
        pa, pb = PHASE.fullmatch(a.lines[i]), PHASE.fullmatch(b.lines[j])
        if pa and pb and pa.group(1) == " " and pb.group(1) in "xX" and pa.group(2) == pb.group(2):
            ticked.append((j, pb.group(2)))
    if not ticked:
        return None
    last, num = ticked[-1]
    open_ = [(i, m) for i, m in ((i, PHASE.fullmatch(ln)) for i, ln in enumerate(b.lines) if i >= b.body)
             if m is not None and m.group(1) == " "]
    nxt = next(((i, m) for i, m in open_ if i > last), open_[0] if open_ else None)
    name = Path(path).name
    if nxt is None:
        return f"Phase {num} of {name} is checked, and every phase is now checked."
    m = nxt[1]
    out = [f"Phase {num} of {name} is checked. The next phase is {m.group(2)}: {fsio.relay(m.group(3), 400)}"]
    skills = LOAD.findall(m.group(3))
    if skills:
        out.append("Load its skills now, before starting it: " + ", ".join(
            f"[[{s}]] (skills/{s}/SKILL.md)" for s in skills))
    return "\n".join(out)


# ---------------------------------------------------------------- the write gate's branch

def _after(prior: str, ti: dict, append: bool) -> Optional[str]:
    """The file's text once the write lands, or None where it cannot be known: an Edit
    whose `old_string` is absent, or present more than once without `replace_all`."""
    if append:
        entry = ti.get("content") if ti.get("content") is not None else ti.get("new_string")
        return prior.rstrip("\n") + "\n" + str(entry or "") if prior else str(entry or "")
    if ti.get("content") is not None:
        return str(ti["content"])
    old, new = str(ti.get("old_string") or ""), str(ti.get("new_string") or "")
    if not old:
        return new if not prior else None   # an Edit with no anchor creates the file
    count = prior.count(old)
    if count == 0 or (count > 1 and not ti.get("replace_all")):
        return None
    return prior.replace(old, new) if ti.get("replace_all") else prior.replace(old, new, 1)


def blocks(findings: list[Finding], autonomous: bool) -> bool:
    """Row-local and state findings refuse in every session; position and nest findings
    only under CLAUDE_AUTONOMOUS."""
    return any(f.cls in (ROW, STATE) or (autonomous and f.cls in (PLACE, NEST)) for f in findings)


def message(g: Governed, path: fsio.StrPath, findings: list[Finding], blocking: bool) -> str:
    name = Path(path).name
    src = f"{name}, schema {g.pattern!r} in {manifest.MANIFEST} at {g.root}"
    lead = (f"A record write breaks its schema and is refused ({src}):" if blocking else
            f"A record write is off its schema {RECORD_WARN} ({src}):")
    shown = [f.shown() for f in findings[:12]] + ([f"... {len(findings) - 12} more"] if len(findings) > 12 else [])
    return (lead + "\n  - " + "\n  - ".join(fsio.relay(s, 300) for s in shown)
            + f"\nRow-local and state rules refuse in every session; position, removal and nest rules warn "
              f"here and refuse under CLAUDE_AUTONOMOUS. `locket conform --show {path}` prints the schema. "
              f"Edit a record with the edit tools: a shell write to it is seen by no check.")


def gate_decision(path: str, ti: dict, append: bool, autonomous: bool,
                  patch: bool = False) -> Optional[tuple[Optional[str], bool]]:
    """(message, blocking) for a Write or Edit to a file a record schema governs, or None
    where none governs it or no verdict can be reached. Reads the file itself. `patch`
    marks a Codex patch, whose lines have no position."""
    g = schema_for(path)
    if g is None:
        return None
    p = Path(path)
    try:
        prior = fsio.read_safe(p) if p.exists() else ""
    except OSError:
        return None                         # unreadable: no before, so no verdict
    if patch:
        findings = positionless(str(ti.get("new_string") or ""), g.schema, g.root)
        return (message(g, path, findings, True), True) if findings else None
    after = _after(prior, ti, append)
    if after is None or max(prior.count("\n"), after.count("\n")) > MAX_LINES:
        return None
    findings = conformance(prior, after, g.schema, p, g.root)
    blocking = blocks(findings, autonomous)
    tick = None if blocking else tick_message(prior, after, p, g.root)
    msg = "\n\n".join(x for x in (message(g, path, findings, blocking) if findings else None, tick) if x)
    return (msg or None), blocking


# ---------------------------------------------------------------- `locket conform --show`

def show(g: Governed, path: fsio.StrPath) -> str:
    """The schema governing `path`, readably."""
    s = g.schema
    out = [f"{path}", f"  governed by {g.pattern!r} in {manifest.manifest_file(g.root)}"]
    fm = s.get("frontmatter") if isinstance(s.get("frontmatter"), dict) else None
    if fm:
        req = set(fm.get("required") or [])
        out.append("frontmatter (between --- lines at the top)")
        for k, t in (fm.get("keys") or {}).items():
            out.append(f"  {k:<14} {t}{', required' if k in req else ''}")
    if s.get("headings"):
        out.append("headings, required in this order")
        out += [f"  /{rx}/" for rx in s["headings"]]
    for k, sec in enumerate(s.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        unit = sec.get("entry-unit", "line")
        where = f"headings /{sec.get('heading')}/" if unit == "heading" else f"the section under /{sec.get('at')}/"
        out.append(f"section {k + 1}: {where}")
        out.append(f"  entries: {sec.get('entries', 'any')}; each entry is a {unit}; "
                   f"removal: {sec.get('removal', 'allowed')}")
        if unit == "line" and sec.get("heading"):
            out.append(f"  a heading inside it matches /{sec['heading']}/")
        for rx in sec.get("line") or []:
            out.append(f"  a line matches /{rx}/")
        if isinstance(sec.get("fold"), dict):
            out.append(f"  the {sec['fold'].get('tier')} tier may remove and reorder entries below "
                       f"/{sec['fold'].get('below')}/")
    if s.get("legacy"):
        out.append("legacy (exempt from state and nest rules until converted): " + ", ".join(s["legacy"]))
    if isinstance(s.get("nest"), dict):
        n = s["nest"]
        out.append(f"nest: `{n.get('key', 'parent')}: <file>#<phase>` names the parent; its phase line names "
                   f"this file, one op names it, no loop, at most {MAX_DEPTH} levels")
    out.append("Line and heading shapes match the whole line; section, heading and anchor locators "
               "match anywhere in a heading. Row-local and state rules refuse a write in every session; "
               "position, removal and nest rules warn in a supervised one and refuse under CLAUDE_AUTONOMOUS.")
    return "\n".join(out)
