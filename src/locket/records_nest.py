"""Nest rules for ops: an op's place among its siblings. Its `parent: <file>#<phase>`
resolves inside the store and that phase line names it, one op claims it, the chain up has
no loop and stays within records.MAX_DEPTH, and every child pointing at it is still named.
Read from the text being judged for the file itself and from disk for its siblings. A
state rule, run by records.conformance, which imports this module late since it reads
records' Doc and phase grammar.
"""
import re
from pathlib import Path
from typing import Optional

import fsio
from records import MAX_DEPTH, NEST, OP_REF, PHASE, Doc, Finding, schema_for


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


def _points_at(ref: str, child: Path, store: Path, target: Path) -> bool:
    """Whether an op-ref's file part names `target`, which need not exist, inside the store."""
    try:
        t = target.resolve()
        return store.resolve() in t.parents and any((c / ref).resolve() == t for c in (child.parent, store))
    except (OSError, RuntimeError, ValueError):
        return False


def deletion_rules(before: Doc, schema: dict, path: Path, store: Path) -> list[Finding]:
    """What deleting the op at `path`, whose text was `before`, leaves in its nest: a parent
    whose phase naming it is still open, and a child still pointing at it. The close order
    is the child's last phase, then the parent's phase, then deleting the child."""
    nest = schema.get("nest")
    if not isinstance(nest, dict):
        return []
    key = str(nest.get("key") or "parent")
    out: list[Finding] = []
    docs = sibling_docs(schema, path)
    m = OP_REF.fullmatch(before.front().get(key, ("", 0))[0])
    if m:
        parent, n = _resolve(m.group(1), path, store), int(m.group(2))
        line = phase_line(docs.get(parent) or Doc(fsio.read_or_empty(parent)), n) if parent else None
        pm = PHASE.fullmatch(line) if line else None
        if parent and pm and pm.group(1) == " " and _names(pm.group(0), path.name):
            out.append(Finding(NEST, 0, f"deleted while phase {n} of {parent.name} is open; "
                                        f"tick the parent's phase first"))
    for q, d in docs.items():
        cm = OP_REF.fullmatch(d.front().get(key, ("", 0))[0])
        if cm and _points_at(cm.group(1), q, store, path):
            out.append(Finding(NEST, 0, f"deleted, but child {q.name} still points at it; close the child first"))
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
