"""A manifest's `record_schemas`, checked past its JSON structure for `locket schema <dir>`:
a pattern that leaves the store, a schema's vocabulary, every regex, and an existing file
two patterns match. manifest.validate_manifest calls `validate`.
"""
import re
from pathlib import Path

import manifest
from records import ENTRIES, NO_MATCH, REMOVALS, TYPES, UNITS, _enum_values, _heading_level, glob_rx


def _rx_ok(rx: object, where: str, out: list[str]) -> None:
    if not isinstance(rx, str):
        return
    try:
        re.compile(rx)
    except re.error as e:
        out.append(f"{where}: regex {rx!r} does not compile ({e})")


def _type_ok(t: object) -> bool:
    return isinstance(t, str) and (t in TYPES or _enum_values(t) is not None)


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
    for i, g in enumerate(sch.get("legacy") or []):
        if isinstance(g, str) and glob_rx(g) is NO_MATCH:
            out.append(f"{where}.legacy[{i}]: {g!r} does not compile, so it matches nothing")
    if isinstance(sch.get("deletion"), dict):
        _rx_ok(sch["deletion"].get("unless"), f"{where}.deletion.unless", out)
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
        if glob_rx(pat) is NO_MATCH:
            out.append(f"record_schemas[{i}].pattern: {pat!r} does not compile, so it governs nothing")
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
