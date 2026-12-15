"""A store's manifest: its file names, the unchecked read, the schema it is validated
against, and the defaults a store without one gets. Trust is not decided here;
trust.py's _read_manifest is the read that acts.
"""
import json
import sys
from pathlib import Path, PurePosixPath

import fsio


# A per-corpus manifest, optional. Its presence makes ANY directory a corpus for
# the write-time gate and for a literal path, so a memory store on a host this
# file has never heard of is covered by writing one file into it; its absence
# means the host defaults below. Every key it may carry is listed once, under
# MANIFEST in USAGE; `settings`, `csv_sources` and `all_corpora` read them, and
# only from a trusted store (`trusted`). It is the only thing this tool owns
# inside a corpus; the index lives in ~/.locket/cache.
MANIFEST = "locket.json"


LEGACY_MANIFEST = "reference-sources.json"


def manifest_file(root: fsio.StrPath) -> Path:
    """The manifest path for `root`, for reading or writing."""
    return Path(root) / MANIFEST


TRIGGERS = "triggers.json"


def triggers_file(root: fsio.StrPath, named: object) -> Path:
    """The trigger rows file a manifest's `triggers` value names, under `root` unless
    absolute; `triggers.json` where it names none (absent, empty or not a string)."""
    p = Path(named).expanduser() if isinstance(named, str) and named else Path(TRIGGERS)
    return p if p.is_absolute() else Path(root) / p


def has_manifest(root: fsio.StrPath) -> bool:
    return manifest_file(root).is_file()


def manifest_data(root: fsio.StrPath) -> dict:
    """The manifest file's own contents, trusted or not: for `init` editing a
    file it is about to rewrite, never for acting on one."""
    m = manifest_file(root)
    if not m.is_file():
        return {}
    try:
        with fsio.open_safe(m, binary=True) as f:
            data = json.loads(f.read().decode("utf-8"))     # strict: a garbled name is no name
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):           # JSONDecodeError, and a non-UTF-8 file
        return {}


# The manifest's shape, as JSON Schema, in the one place the reader lives. `schema`
# writes it to ~/.locket/locket.schema.json for an editor to read by filename and
# `validate_manifest` checks a manifest against it at `init`, so an agent authoring
# one by hand gets the same hint an editor would. Every key optional; nothing here
# is required for a directory to be a store.
_STR_LIST = {"type": "array", "items": {"type": "string"}}


# One `record_schemas` schema; records.py reads it and `records_validate.validate` checks what JSON
# structure cannot: the vocabulary, every regex, and two patterns matching one file.
_RECORD_SECTION = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "at": {"type": "string", "description": "Regex of the heading opening a section of lines."},
        "heading": {"type": "string", "description": "Regex an added heading in the section matches whole; "
                    "for an entry-unit of heading, the pattern of each entry's heading."},
        "line": {**_STR_LIST, "description": "Regexes; an added line in the section matches one whole."},
        "entries": {"type": "string", "description": "Where a new entry goes: top, bottom, any, or "
                    "`after <heading-regex>`. Default any."},
        "entry-unit": {"type": "string", "description": "line (default) or heading, where each sibling "
                       "heading block is one entry."},
        "removal": {"type": "string", "description": "forbidden, allowed (default), or in-place, which lets a "
                    "line be rewritten where it stands."},
        "fold": {"type": "object", "additionalProperties": False, "required": ["tier", "below"],
                 "properties": {"tier": {"type": "string", "description": "The cycle whose runs may remove "
                                         "and reorder entries."},
                                "below": {"type": "string", "description": "Regex of the heading whose block "
                                          "stays untouched; the exemption starts after it."}}}}}


_RECORD_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "frontmatter": {"type": "object", "additionalProperties": False, "properties": {
            "keys": {"type": "object", "additionalProperties": {"type": "string"},
                     "description": "{key: type}: string, date, enum:[a, b, c*], skill-ref or op-ref."},
            "required": {**_STR_LIST, "description": "Keys a file must carry."}}},
        "headings": {**_STR_LIST, "description": "Regexes of headings a file must carry, in this order."},
        "sections": {"type": "array", "items": _RECORD_SECTION},
        "deletion": {"type": "object", "additionalProperties": False,
                     "description": "Lets a file deleted whole go without its lines judged as removals; "
                     "only the nest it leaves is judged. Absent, a deletion is judged line by line.",
                     "properties": {"unless": {"type": "string", "description": "Regex; a line of the "
                                               "deleted file matching it keeps the deletion judged."}}},
        "legacy": {**_STR_LIST, "description": "Store-relative files exempt from state and nest rules "
                   "until converted; the list only shrinks."},
        "nest": {"type": "object", "additionalProperties": False, "properties": {
            "key": {"type": "string", "description": "The frontmatter key naming the parent, `<file>#<phase>`. "
                    "Default parent. A nest reaches at most 8 levels."}}}}}


MANIFEST_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "$id": "locket.schema.json",
    "title": "Locket manifest (locket.json)",
    "description": "Per-corpus configuration for Locket (memscan.py and memfind.py). "
                   "Every key is optional and a missing key takes the tool's default; "
                   "`locket --help` MANIFEST is the authority.",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "$schema": {"type": "string", "description": "Editor hint only; ignored by the tool."},
        "_comment": {"type": "string", "description": "Free text for the human reader; ignored by the tool."},
        "name": {"type": "string",
                 "description": "What do `corpora` and a store argument call this store? Default: the "
                                "directory's basename. Host stores and project memories ignore it."},
        "members": {**_STR_LIST,
                    "description": "Which top-level directories are corpus? The rest of the root is "
                                   "host state. Root-level markdown is always in. Replaces the default."},
        "excluded_dirs": {**_STR_LIST,
                          "description": "Which directories, at any depth, are not corpus? Replaces the "
                                         "default (archive, in-flight, harness-logs, discovery-research)."},
        "excluded_files": {**_STR_LIST,
                           "description": "Which single files are not corpus? Corpus-relative paths or "
                                          "globs, invisible to every mode, the index and the write-time "
                                          "gate. For a file that holds no claims, such as a draft or a template."},
        "index_files": {**_STR_LIST,
                        "description": "Which files POINT at other files? A line restating its target "
                                       "is not a fork. Surface role, by basename; replaces the default."},
        "ledger_surfaces": {**_STR_LIST,
                            "description": "Which markdown files grow by appending entries? Never scored "
                                           "for forks. Not `ledgers`, which checks CSV row shape. Surface "
                                           "role, by basename; replaces the default."},
        "holding_spaces": {**_STR_LIST,
                           "description": "Which files stage entries on their way to a durable home? "
                                          "Scored only against themselves, yet fully corpus, unlike an "
                                          "excluded file. Surface role, by basename; replaces the default."},
        "whole_read_exempt": {**_STR_LIST,
                              "description": "Which files may outgrow a whole read? The size sweep skips "
                                             "them and nothing else does: a mixed surface never read whole "
                                             "by its own contract, or a file a project instrument already "
                                             "caps. Default: none."},
        "code_roots": {**_STR_LIST,
                       "description": "Where do `cites` path:line citations resolve? Directories, "
                                      "absolute or relative to the store."},
        "sources": {
            "type": "array",
            "description": "Which CSVs hold claims? Their rows are scored for forks like "
                           "any sentence in the corpus.",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["path", "text"],
                      "properties": {
                          "path": {"type": "string", "description": "The CSV, absolute or store-relative."},
                          "text": {"type": "string", "description": "Column holding the claim sentence."},
                          "label": {"type": "string", "description": "Column that names a row in output (an Area)."}}}},
        "ledgers": {
            "type": "array",
            "description": "What shape must a CSV ledger's rows take? A row outside its "
                           "schema is refused at write time; forks are `sources`' business.",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["path"],
                      "properties": {
                          "path": {"type": "string", "description": "Basename glob or store-relative path of the ledger."},
                          "extends": {"type": "string",
                                      "description": "A built-in's glob this entry merges onto though its path falls outside it."},
                          "columns": {**_STR_LIST, "description": "The exact header, in order."},
                          "required": {**_STR_LIST, "description": "Columns that may not be empty."},
                          "caps": {"type": "object", "additionalProperties": {"type": "integer"},
                                   "description": "{column: maximum characters}."},
                          "enum": {"type": "object", "additionalProperties": _STR_LIST,
                                   "description": "{column: allowed values}; include \"\" where empty is allowed."},
                          "pattern": {"type": "object", "additionalProperties": {"type": "string"},
                                      "description": "{column: regex the whole value must match}."}}}},
        "record_schemas": {
            "type": "array",
            "description": "What shape must a structured markdown record keep? A list of {pattern, schema}; "
                           "a write that breaks a row-local rule is refused, a misplaced or removed entry "
                           "warns (refused under CLAUDE_AUTONOMOUS). `locket conform --show <file>` renders one.",
            "items": {"type": "object", "additionalProperties": False, "required": ["pattern", "schema"],
                      "properties": {
                          "pattern": {"type": "string", "description": "A glob relative to the store root: "
                                      "`*` stops at a slash, `**/` spans directories. The first match governs."},
                          "schema": _RECORD_SCHEMA}}},
        "triggers": {"type": "string",
                     "description": "Which rows file does `locket trigger` read for this store? Store-relative "
                                    "or absolute. Default: triggers.json at the store root."},
        "belongs_to": {"type": "string",
                       "description": "Which corpus does this directory JOIN? Its name as `corpora` lists it; "
                                      "written by `init <dir> --parent <name>`."},
    },
}


def _check(value: object, schema: dict, path: str, out: list[str]) -> None:
    """Structural check of `value` against the manifest schema's subset of JSON Schema,
    through panoply-lib's checker, a generated copy beside this file."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import _manifest_schema
    _manifest_schema.check_value(value, schema, path, out)


def validate_manifest(root: fsio.StrPath) -> list[str]:
    """Findings for the manifest at `root` against MANIFEST_SCHEMA; [] when clean
    or absent. Structure only: a key the reader would silently ignore, a wrong
    type, a malformed source or ledger entry. Whether the values are right is
    the modes' business."""
    m = manifest_file(root)
    if not m.is_file():
        return []
    try:
        data = json.loads(fsio.read_safe(m))
    except (json.JSONDecodeError, OSError) as e:
        return [f"manifest does not parse: {e}"]
    out: list[str] = []
    _check(data, MANIFEST_SCHEMA, "", out)
    for i, entry in enumerate(data.get("ledgers") or [] if isinstance(data, dict) else []):
        x = entry.get("extends") if isinstance(entry, dict) else None
        if x is not None and x not in LEDGER_SCHEMAS:
            out.append(f"ledgers[{i}].extends: {x!r} is no built-in; one of {', '.join(LEDGER_SCHEMAS)}")
    if isinstance(data, dict) and data.get("record_schemas") is not None:
        import records_validate             # records imports this module
        out += records_validate.validate(data["record_schemas"], Path(root).expanduser())
    return out


def inside(rel: object) -> bool:
    """Whether a manifest's relative path stays inside its store: not absolute, no
    `..`. A member `/` walked the whole disk inside the write hook."""
    p = PurePosixPath(str(rel).replace("\\", "/"))
    return bool(str(rel).strip()) and not p.is_absolute() and ".." not in p.parts and not str(rel).startswith("~")


# Files whose job is to POINT at other files. A hook line restating its target is
# doing its job; only a FALSE, decaying or uninformative restatement is a defect.
# SELF.md and SHORT_TERM.md are deliberately absent: they carry no index lines, and
# treating them as indexes mislabels the promotion-flow duplication between them.
INDEX_FILES = {"MEMORY.md", "ARCHIVE.md", "CURATION-INDEX.md", "CURATION-SOURCES-INDEX.md",
               "FRONTEND-INDEX.md", "PLATFORM-INDEX.md"}


# Files that accumulate ENTRIES rather than stating facts. Appending to one is the
# discipline rather than a breach of it, so both sets are exempt from the ordinary
# corpus-wide nudge. The stake is higher than noise: the hook exits 2, and the
# cycles write these on a schedule with no session in front of them, so a wrong
# nudge here is a blocked cycle that cannot report its own failure.
#
# LEDGER: chronology is the whole value, entries repeat by design, nothing is
# checked. HOLDING: a staging area whose entries are promoted or discarded after
# observation, so a DUPLICATE ENTRY is a defect (Peer ruling 2026-08-15) while a
# new one is the file doing its job. A holding space is therefore scored against
# ITSELF and nothing else: restating an item it already holds fires, and turning
# over an observation about a fact that lives in MEMORY.md does not.
LEDGER_SURFACES = {"HARNESS.md", "CHECKPOINTS.md", "EXPLORATIONS.md"}


HOLDING_SPACES = {"SHORT_TERM.md", "OPEN_QUESTIONS.md", "MEMORY-proposed.md",
                  "PROMOTIONS.md"}


# --- Ledger CSVs: schema-checked append surfaces ------------------------------
# A ledger is queried, never loaded whole, so it may grow freely; what it may not
# do is grow a row past the shape a query can scan. The schema is the one thing
# about a ledger that is decidable at write time (§2d: an instrument blocks only
# on a question it can decide), so a row over a cap, outside an enum or off its
# pattern is REFUSED, where every prose check only warns. The built-in schemas are
# the session-history ledger every project keeps and the rulings and claims
# ledgers a store keeps once it has earned them (`RULINGS.csv` in a single store,
# `RULINGS-<Project>.csv` in a project, so one glob covers both). Each is keyed by
# a basename glob and applies wherever the file is, corpus or not, because the
# project root a ledger sits in is usually no store at all. Rulings and claims
# carry no text cap: their rows range past 2,000 characters in live stores, and a
# store that wants one sets it in its manifest. `Category` and `Area` take one
# lowercase key or several joined by `|`, because `Area=X` is how every pointer
# queries them; only a claim carries a `Source`. A manifest's `ledgers` list
# adds a schema for any other CSV in that store, or adjusts a built-in for its
# own file by naming the same glob or a path under it, merging onto it
# (`_merge_schema`). This constant is each schema's one home: `usage()` renders
# it into the help, and the project-dev skill points here rather than restating it. The date takes an optional UTC time, because
# a local-evening session lands on the next UTC day and a bare date cannot say
# which side of midnight it came from. `repo` names the repository the hash
# resolves in (`group/sub/repo` allowed), `issue` is one tracker-agnostic ticket
# key (`#12`, `ENG-42`) and `pr` a GitHub PR or GitLab MR (`#155`, `!155`).
_LEDGER_KEYS = r"[a-z][a-z0-9-]*(?:\|[a-z][a-z0-9-]*)*"


LEDGER_SCHEMAS: dict[str, dict] = {
    "HISTORY-*-Sessions.csv": {
        "columns": ["date", "title", "summary", "area", "repo", "commit_hash", "issue", "pr"],
        "required": ["date", "title", "summary"],
        "caps": {"title": 90, "summary": 240},
        "pattern": {"date": r"20\d\d-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d)?Z)?",
                    "repo": r"(?:[\w.-]+(?:/[\w.-]+)*)?",
                    "commit_hash": r"(?:[0-9a-f]{7,40})?",
                    "issue": r"(?:\S{1,40})?",
                    "pr": r"(?:[#!]\d+)?"},
    },
    "RULINGS*.csv": {
        "columns": ["Ruling", "Category", "Area", "Date"],
        "required": ["Ruling", "Category", "Area", "Date"],
        "pattern": {"Category": _LEDGER_KEYS, "Area": _LEDGER_KEYS, "Date": r"20\d\d-\d\d-\d\d"},
    },
    "CLAIMS*.csv": {
        "columns": ["Claim", "Category", "Area", "Source", "Date"],
        "required": ["Claim", "Category", "Area", "Source", "Date"],
        "pattern": {"Category": _LEDGER_KEYS, "Area": _LEDGER_KEYS, "Date": r"20\d\d-\d\d-\d\d"},
    },
}


# --- Project file names: the naming table -------------------------------------
# A project root is a folder holding a `PROMPT-*-Session-Summary.md`. A new `.md` or
# `.csv` file created directly in one carries a prefix from this table or is exempt,
# else the write is refused: a filename is decidable from the path. This
# constant is the table's one home; `usage()` renders it and project-dev points here.
# Each prefix maps to what the file holds and its end state.
PROJECT_FILES: dict[str, tuple[str, str]] = {
    "PROMPT-": ("where the project stands (PROMPT-<Project>-Session-Summary.md)", "none"),
    "SKILL-": ("what to load before which work (SKILL-<project>-conventions.md)", "none"),
    "BACKLOG-": ("parked work, deferred ideas, open questions; read by relevance", "none"),
    "REVIEW-": ("text flagged for deletion review, verbatim, with what breaks if it goes",
                "empty, then deleted"),
    "IMPL-": ("one feature's plan", "last phase ships"),
    "SPEC-": ("how a thing is: rules, a protocol, a design, a data contract", "the thing is retired"),
    "BRIEF-": ("a pack handed to another agent or session", "its run completes"),
    "DRAFT-": ("outgoing text: a letter, a post, a reply", "sent"),
    "RSCH-": ("research findings and evidence", "superseded or angle closed"),
    "AUDIT-": ("a one-shot assessment and its findings", "hand-off delivered"),
    "VALIDATION-": ("an idea's validation record", "verdict given"),
    "DOSSIER-": ("an idea's gauntlet dossier (DOSSIER-<slug>-<date>)", "verdict given"),
    "TEMPLATE-": ("a skeleton to copy", "none"),
    "INDEX-": ("script-generated; regenerate, never edit", "none"),
    "HISTORY-": ("one row per session (HISTORY-<Project>-Sessions.csv)", "none; append-only"),
    "RULINGS-": ("decisions, as rows", "none"),
    "CLAIMS-": ("verified facts, as rows", "none"),
    "LEDGER-": ("any other append-only record", "none"),
}
# Shipped docs, fixed single-file names and host instruction files: never prefixed.
# README and LICENSE match by stem in any case (`readme.md`, `README-dev.md`), never as
# a bare prefix, so `READMEFOO.md` is still refused. Fixed names match exactly, so
# `MEMORY.md.csv` is refused; only INSTALL- is a prefix.
PROJECT_FILE_EXEMPT = frozenset({"MEMORY.md", "SHORT_TERM.md", "CLAUDE.md", "AGENTS.md",
                                 "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md",
                                 "CODE_OF_CONDUCT.md"})


def project_name_ok(name: str) -> bool:
    """Whether a file name may be created in a project root: a table prefix or an exemption."""
    stem = name.split(".")[0].upper()
    return (name in PROJECT_FILE_EXEMPT or name.startswith((*PROJECT_FILES, "INSTALL-"))
            or stem.split("-")[0] in ("README", "LICENSE"))


SCHEMA_KEYS = ("columns", "required", "caps", "enum", "pattern")
