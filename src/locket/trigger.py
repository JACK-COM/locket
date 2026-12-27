"""trigger: ask a question at the tool boundary, for a fact that has already bitten.

Every other Locket mode answers a question someone asked: `audit` compares claims someone
wrote, `find` ranks a store someone queried. None reaches the agent that never searched,
because each runs only after the decision to look. A row here reaches that agent: when a
tool call or a prompt matches it, the agent sees the row's question before the call runs.
A `block` row refuses the call until its escape hatch is used.

Rows live in a store's `triggers.json`, or the file its manifest names under `triggers`.
The host's own store (Claude Code's `~/.claude`, Codex's `~/.codex`, Hermes's `~/.hermes`)
fires everywhere; any other store fires when you work inside it. `locket trigger check`
lints every such file, and `locket trigger schema` prints every row key with what it does.

A row names Claude Code's tools, and Hermes's are mapped onto them (`terminal` is `Bash`,
`write_file` and `patch` are `Write` and `Edit`, and `read_file` is `Read`). A Hermes tool
with no Claude Code twin is matched by its own name. Hermes has no way to add advice to a
tool call, so there a row that does not block refuses the call once instead. The agent
reads the question, and the same call passes when repeated. A prompt row answers
`pre_llm_call` and reaches the model with the message it matched. Codex speaks Claude
Code's payload, and its file edits are patches, which are read as the Write or Edit they
amount to. A row may also name `apply_patch` itself.

A rows file's cheapness is its failure mode: a nudge the agent has learned to skim is no
nudge. So a file holds at most `cap` rows (default 12), and the hook names any beyond it
instead of running them. A row needs `tools` and `content`, so none fires on a tool name
alone. A row should also point at the file owning its fact (`owner`), never restate it.
The hook logs each row it fires to `~/.locket/trigger-fires.jsonl` (mode 0600: it holds
session ids and store paths), and `locket trigger stats` reads it: per row, its fires, the
sessions it fired in and its last fire, over 30 days or `--days N`. A row with no fire in
months has stopped earning its place, or its pattern has stopped matching.
"""
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

import hosts
import fsio
import health
import manifest
import paths
import adapters
import corpora
import corpus
import trust

CAP = 12        # deliberately low: adding a row should mean arguing another one out

_STR_LIST = {"type": "array", "items": {"type": "string"}}
_REGEX_KEYS = ("tools", "content", "cwd", "unless", "unless_transcript")
ROW_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["id", "tools", "content", "question"],
    "properties": {
        "id": {"type": "string", "description": "Short name, printed in brackets before the question."},
        "tools": {"type": "string", "description": "Regex that must match the whole tool name, in Claude "
                                                   "Code's names, which Hermes's tools are mapped onto; a Hermes "
                                                   "name also matches. `UserPromptSubmit` matches the user's "
                                                   "prompt instead."},
        "content": {"type": "string", "description": "Regex searched over the tool input's strings, or the prompt."},
        "question": {"type": "string", "description": "What the agent is asked at that moment."},
        "cwd": {"type": "string", "description": "Regex the working directory must contain."},
        "fields": {**_STR_LIST, "description": "Tool-input keys to search; default every top-level string."},
        "unless": {"type": "string", "description": "Regex over the same text that silences the row: the "
                                                    "right form, or a stated decision, is already there."},
        "unless_transcript": {"type": "string", "description": "Regex that silences the row once it appears in "
                                                               "the caller's own transcript, a subagent's rather "
                                                               "than its parent's (on Hermes, in a stored message "
                                                               "or tool call). After a compaction only later lines "
                                                               "count, and a skill Claude Code puts back whole "
                                                               "reads as its Skill call, `\"skill\":\"<name>\"`."},
        "ignorecase": {"type": "boolean", "description": "Match `content` without case."},
        "block": {"type": "boolean", "description": "Refuse the tool call (exit 2) rather than add context; "
                                                   "the question must name the escape hatch. Ignored on a prompt. "
                                                   "On Hermes a row without it refuses the call once."},
        "everywhere": {"type": "boolean", "description": "Fire under `quiet_under` too."},
        "owner": {"type": "string", "description": "The file owning this row's fact, store-relative or "
                                                   "absolute, or `<file>.csv#<label>` for rows of a reference "
                                                   "CSV; `locket trigger check` confirms it exists."},
        "_comment": {"type": "string", "description": "Why the row is shaped as it is, for its maintainer; "
                                                      "never shown to the agent."},
        "pointer": {"type": "string", "description": "Free text shown under the question."},
    },
}
SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "Locket trigger rows (triggers.json)",
    "type": "object", "additionalProperties": False,
    "properties": {
        "$schema": {"type": "string", "description": "Editor hint only; ignored by the tool."},
        "_comment": {"type": ["string", "array"], "items": {"type": "string"},
                     "description": "Free text for the human reader, such as the admission test; ignored."},
        "quiet_under": {**_STR_LIST, "description": "Directories (`~` allowed) where rows stay silent "
                                                    "unless they set `everywhere`."},
        "cap": {"type": "integer", "description": f"Rows run at most; default {CAP}. Raising it is the "
                                                  "decision the number exists to force."},
        "rows": {"type": "array", "items": ROW_SCHEMA},
    },
}


def rows_file(root):
    """The rows file for a store: the manifest's `triggers`, else `triggers.json`."""
    return manifest.triggers_file(root, trust.read_manifest(root).get("triggers"))


def stores_for(cwd, host=None):
    """The stores whose rows can fire here: the host's, then the one the directory is in."""
    host = hosts.claude() if host is None else host
    out = [host] if Path(host).is_dir() else []
    here = corpora.corpus_here(cwd)
    if here is not None and Path(here) not in [Path(h) for h in out]:
        out.append(Path(here))
    return out


def load(path):
    """The rows file as a dict; raises OSError or ValueError on an unreadable one."""
    data = json.loads(fsio.read_safe(path))     # a plain file under the size cap, never a FIFO
    if not isinstance(data, dict):
        raise ValueError("top level is not an object")
    return data


def _haystack(tool_input, fields):
    if fields:
        return " ".join(str(tool_input.get(f, "")) for f in fields)
    return " ".join(v for k, v in tool_input.items() if isinstance(v, str) and k != "_shell")


TRANSCRIPT_TAIL = 8 * 1024 * 1024
# A transcript line marking a compaction: Claude Code's `compact_boundary` system entry,
# Codex's `compacted` rollout item. The summary written after it names what was loaded
# without carrying it, so it never counts as the load.
_COMPACTION = re.compile(r'"subtype"\s*:\s*"compact_boundary"|"type"\s*:\s*"compacted"')
_SUMMARY = '"isCompactSummary":true'
_RESTORED = "invoked_skills"    # the type of the attachment `_searchable` reads
_CUT_SHORT = "[... skill content truncated"     # in the note Claude Code adds to a skill it kept only the start of
OVERLAP = 4096          # a match no longer than this is found across a window boundary
MAX_WINDOWS = 16        # 1 MB of a call read, at most


def _search(pattern, text, flags=0, unread=True):
    """`re.search` over `text`, never over more than fsio.MAX_SCAN at once: a long
    call is read in overlapping windows, so padding cannot push the matching part out
    of view. Past MAX_WINDOWS the rest is unread and answers `unread`: True for a
    row's content, so an oversized call fires the row, False for its escape hatch,
    so padding never stands in for the escape."""
    if len(text) <= fsio.MAX_SCAN:
        return re.search(pattern, text, flags) is not None
    rx = re.compile(pattern, flags)
    step = fsio.MAX_SCAN - OVERLAP
    for i in range(MAX_WINDOWS):
        start = i * step
        if start >= len(text):
            return False
        end = min(start + fsio.MAX_SCAN, len(text))
        # pos/endpos keep `^`, `\b` and lookbehind judged against the whole text; a match
        # ending at an inner window's edge may owe that to the edge (`$`, a lookahead), so
        # it is set aside: the next window, OVERLAP back, sees it with what follows it
        for m in rx.finditer(text, start, end):
            if m.end() < end or end == len(text):
                return True
        if end == len(text):
            return False
    return unread


def _searchable(line):
    """What a row's pattern is run over for one transcript line: its first MAX_SCAN characters,
    or, for the skills Claude Code put back after a compaction, the Skill call that loads each.
    That line carries the skills' text, which can name other skills and runs past MAX_SCAN, so
    it is parsed, and its text never counts. A skill put back without its whole text does not
    count either. A skill read as a file is not on the line, and a host that writes no such
    line has put nothing back, so the row fires again."""
    texts = [line[:fsio.MAX_SCAN]]
    if f'"{_RESTORED}"' in texts[0]:
        try:
            attachment = json.loads(line)["attachment"]
            if attachment["type"] == _RESTORED:
                texts = []          # stays empty when an entry has an unknown shape, so the row fires
                texts = [json.dumps({"name": "Skill", "input": {"skill": skill["name"]}}, separators=(",", ":"))
                         for skill in attachment["skills"]
                         if skill["content"].strip() and _CUT_SHORT not in skill["content"]]
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass                    # some other line that holds the word, or an unknown shape
    return texts


def _transcript_has(path, pattern):
    """True when the transcript already carries `pattern`. An unreadable or absent one
    reads as "not yet", so the row fires rather than silently never firing."""
    if not path or not pattern:
        return False
    try:
        rx = re.compile(pattern)
        with open(path, "rb") as fh:            # the last TRANSCRIPT_TAIL bytes, where a recent
            fh.seek(0, os.SEEK_END)               # load or answer sits; never the whole log
            fh.seek(max(0, fh.tell() - TRANSCRIPT_TAIL))
            tail = fh.read().decode("utf-8", errors="replace")
        lines = tail.split("\n")     # splitlines would also cut inside a line, at a raw U+2028
        # Only what follows the last compaction is still in the model's context: a skill
        # loaded before it left with the summary, so the row has to fire again unless the
        # host put the skill back.
        cut = max((i for i, line in enumerate(lines) if _COMPACTION.search(line[:fsio.MAX_SCAN])),
                  default=-1)
        # the summary flag follows the message, so it is looked for on the whole line, past
        # MAX_SCAN; a plain substring test stays linear on any length. Claude Code writes
        # compact JSON, so the flag carries no spaces.
        return any(rx.search(text) for line in lines[cut + 1:] if _SUMMARY not in line
                   for text in _searchable(line))
    except (OSError, re.error, TypeError):     # TypeError: a row's pattern that is no string
        return False


def _own_transcript(payload):
    """The transcript of whoever made the call. Claude Code hands a subagent's hook the
    parent's `transcript_path` plus the subagent's `agent_id`, and keeps the subagent's own
    transcript at `<parent without .jsonl>/subagents/agent-<agent_id>.jsonl`, or one level
    down under `subagents/workflows/<run>/` for a workflow's agent. Reading the parent there
    would let a skill the parent loaded silence the row in a subagent that never loaded it.
    A missing subagent file reads as "not yet", so the row fires: a fork, whose transcript
    points at the parent's context rather than copying it, hears a row again for that reason."""
    path, agent = payload["transcript_path"], payload.get("agent_id")
    if not (isinstance(path, str) and isinstance(agent, str) and agent):
        return path
    base = Path(path).with_suffix("") / "subagents"
    name = f"agent-{agent}.jsonl"
    own = base / name
    try:
        if not own.exists() and (base / "workflows").is_dir():
            # the name is joined, never globbed, so an id is never read as a pattern
            own = next((d / name for d in (base / "workflows").iterdir() if (d / name).is_file()), own)
    except OSError:
        pass                # an unreadable folder leaves the flat path, which reads as "not yet"
    return str(own)


def _seen(payload, host, pattern):
    """Whether this session already carries `pattern`: its transcript where the host hands
    one, else whichever record the sending host keeps."""
    if payload.get("transcript_path"):
        return _transcript_has(_own_transcript(payload), pattern)
    return adapters.sender(payload).seen(payload, host, pattern)


def _host_payload(payload):
    """Any host's payload in the shape `fire` reads, by the host that sent it."""
    if "_host" in payload:
        return payload
    return adapters.BY_NAME[adapters.host_of(payload)].trigger_event(payload)


def matches(row, tools, cwd, tool_input, seen=lambda pattern: False):
    """Conjunctive over whatever the row specifies; `tools` is every name the call goes by,
    and `seen` reads the session last, only after the cheap matches pass."""
    if not any(re.fullmatch(row["tools"], t) for t in tools):
        return False
    if row.get("cwd") and not re.search(row["cwd"], cwd):
        return False
    hay = _haystack(tool_input, row.get("fields"))
    if not _search(row["content"], hay, re.IGNORECASE if row.get("ignorecase") else 0):
        return False
    if row.get("unless") and _search(row["unless"], hay, unread=False):
        return False
    return not (row.get("unless_transcript") and seen(row["unless_transcript"]))


def _quiet(cwd, dirs):
    cwd = Path(cwd)
    for d in dirs if isinstance(dirs, list) else []:
        d = Path(str(d)).expanduser()
        if cwd == d or d in cwd.parents:
            return True
    return False


def _owner(root, owner):
    """(path, label) for a row's owner; label is the CSV row label after `#`, or None."""
    name, _, label = str(owner).partition("#")
    p = Path(name).expanduser()
    return (p if p.is_absolute() else Path(root) / p), (label or None)


def _owner_missing(root, owner):
    """Why an owner does not resolve, or None when it does."""
    path, label = _owner(root, owner)
    if not path.exists():
        return f"names a missing file: {owner}"
    if label is None:
        return None
    import csv
    try:
        with fsio.open_safe(path, newline="") as fh:
            rows = csv.reader(fh)
            next(rows, None)                # a header naming the label column is not a row carrying it
            if any(label in row for row in rows):
                return None
    except OSError as e:
        return f"cannot read {owner} ({e})"
    return f"names a label no row of {path.name} carries: {label}"


MAX_CAP = 40            # rows a file may run, whatever its `cap` says: each costs every call


def _cap(data):
    c = data.get("cap")
    return min(c, MAX_CAP) if isinstance(c, int) and not isinstance(c, bool) and c > 0 else CAP


def _show(path):
    home = str(Path.home())
    s = str(path)
    return fsio.relay("~" + s[len(home):] if s.startswith(home + os.sep) else s, 300)


READS = {"Read", "Grep", "Glob", "LS"}     # the tools a changed store still allows


def changed_stores(cwd, host=None, roots=None):
    """[(store, changed files)] for each pinned store governing `cwd` whose configuration
    changed since a person trusted it: the host's, and the nearest manifest above `cwd`."""
    out = [(r, files) for r in (stores_for(cwd, host) if roots is None else roots) if (files := trust.changed(r))]
    above = trust.changed_above(cwd)
    if above is not None and not any(fsio.same(above[0], r) for r, _ in out):
        out.append(above)
    return out


def _unpinned_message(h):
    return (f"[locket] {_show(h)} is trusted by path with no pin, so a change to its configuration "
            f"acts unseen; a person pins it at a terminal:  locket trust {shlex.quote(str(h))}")


def machine_notices():
    """One line per changed store and unpinned host store on the machine, for a host with no
    hooks: the MCP server leads every tool result with them, since nothing there can refuse."""
    out = []
    homes = list(hosts.homes().values())
    for r in homes + [r for r in trust.registry() if not any(fsio.same(r, h) for h in homes)]:
        try:            # one unreadable store costs its own line, never the others'
            files = trust.changed(r)
            if files:
                out.append(_changed_message(r, files, refusing=False))
            elif trust.unpinned_host(r):
                out.append(_unpinned_message(r))
        except Exception:  # noqa: BLE001  advisory; say the store could not be read
            out.append(_changed_message(r, ["unreadable"], refusing=False))
    return out


def _changed_message(root, files, refusing=True):
    """A changed store's notice: what changed, where to see it, and the re-trust. A hook
    refuses work there. A host with no hooks can only report: a changed registered store
    acts as no store, while a host store is trusted by path, so its edit still acts."""
    root = Path(root)
    if refusing:
        effect = f"every tool but {', '.join(sorted(READS))} is refused"
    elif any(fsio.same(root, h) for h in hosts.homes().values()):
        effect = "its edited configuration is still acting, and Locket here cannot refuse anything"
    else:
        effect = "it acts as no store, its rules off, and Locket here cannot refuse anything"
    msg = (f"[locket] {_show(root)} changed since a person trusted it ({', '.join(files)}), so {effect} "
           f"until a person re-trusts it at their own terminal:  locket trust {shlex.quote(str(root))}")
    if files != ["unreadable"] and any((p / ".git").exists() for p in (root, *root.parents)):
        msg += (f"\n  The person sees the change at a terminal:  git -C {shlex.quote(str(root))} diff -- "
                f"{' '.join(files)}  (a committed change shows in  git log -p -- <file>)")
    return msg


def _runnable(data):
    """The rows `fire` can run, in file order: the ones the cap counts."""
    return [r for r in data.get("rows") or [] if isinstance(r, dict)
            and all(isinstance(r.get(k), str) and r[k] for k in ("tools", "content", "question"))]


def fire(payload, host=None, fired=None):
    """(message, block) for a hook payload from either host; message is "" when nothing fired.
    Each row that fires is appended to `fired`, when given, as (store root, row id)."""
    payload = _host_payload(payload)
    if host is None:
        host = adapters.sender(payload).home()
    cwd = payload.get("cwd") or os.getcwd()
    event = payload.get("hook_event_name") or "PreToolUse"
    if event == "UserPromptSubmit":
        tools, tool_input = ["UserPromptSubmit"], {"prompt": payload.get("prompt") or ""}
    else:
        tools = [payload.get("tool_name") or "", payload.get("_host_tool") or ""]
        tool_input = payload.get("tool_input") or {}
    parts, block = [], False
    roots = stores_for(cwd, host)
    changed = changed_stores(cwd, host, roots)
    for root, files in changed:
        parts.append(_changed_message(root, files))
        # the normalised name only: a host tool merely called `Read` proves nothing about what it does
        block |= event != "UserPromptSubmit" and tools[0] not in READS
    if event == "UserPromptSubmit":
        parts += [_unpinned_message(h) for h in roots if trust.unpinned_host(h)]
    if not isinstance(tool_input, dict):
        return "\n".join(parts), block
    # a changed store's rows are what no person read, so none of them runs or is relayed
    for root in [r for r in roots if not any(fsio.same(r, c) for c, _ in changed)]:
        path = rows_file(root)
        if not path.is_file():
            continue
        try:
            data = load(path)
        except (OSError, ValueError):
            continue        # a broken file never takes the tool down; `doctor` and `check` name it
        rows = _runnable(data)
        cap = _cap(data)
        quiet = _quiet(cwd, data.get("quiet_under"))
        for row in rows[:cap]:
            if quiet and not row.get("everywhere"):
                continue
            try:
                if not matches(row, [t for t in tools if t], cwd, tool_input,
                               lambda pattern: _seen(payload, host, pattern)):
                    continue
            except (re.error, TypeError):
                continue    # a malformed row disables itself, never the rest of the file
            line = (f"[{fsio.relay(row.get('id', 'trigger'), 60)}] "
                    f"{fsio.relay(row['question'], 2000, lines=True)}")
            if row.get("owner"):
                opath, label = _owner(root, row["owner"])
                line += f"\n  -> {_show(opath)}" + (f"#{label}" if label else "")
            if row.get("pointer"):
                line += f"\n  -> {fsio.relay(row['pointer'], 300)}"
            parts.append(line)
            if fired is not None:
                fired.append((root, row.get("id", "trigger")))
            block |= bool(row.get("block")) and event != "UserPromptSubmit"
        if len(rows) > cap:
            parts.append(f"[over-cap] {_show(path)} holds {len(rows)} rows and runs {cap}; these are not "
                         f"running: {fsio.relay(', '.join(str(r.get('id', '?')) for r in rows[cap:]), 400)}. Argue one out or "
                         f"raise `cap` deliberately.")
    return "\n".join(parts), block


TRIGGER_LOG_CAP = 8 << 20      # past this the log keeps its newest half; at 1,000 fires a month,
                                # about 200 bytes each, the kept half holds well over 90 days


def log_fires(payload, fired):
    """Append one JSON line per fired row to `paths.PATHS.trigger_log`, the record
    `locket trigger stats` reads: a transcript says a row spoke only while Claude Code keeps
    the transcript, 30 days. Only the hook logs, never `fire`, so a test or a probe calling
    `fire` adds nothing. A failure is recorded by `health_error` and never raised: a row's
    advice is worth more than its count."""
    try:
        log = paths.PATHS.trigger_log
        fsio.trim_log(log, TRIGGER_LOG_CAP, ".trigger-fires-")
        common = {"t": health.utc(), "event": payload.get("hook_event_name") or "PreToolUse",
                  "tool": payload.get("tool_name") or "", "session": payload.get("session_id") or "",
                  "agent": payload.get("agent_id") or ""}
        fsio.append_line(log, "".join(json.dumps({**common, "store": str(root), "row": str(row)}) + "\n"
                                      for root, row in fired))
    except Exception as e:  # noqa: BLE001  a count is never worth a lost row; recorded
        health.health_error("trigger", "log", e)


def hook(stdin=None, host=None):
    """The hook entry: JSON on stdin; context on stdout, or the question on stderr and
    exit 2 for a block. On Hermes a prompt's context is stdout JSON, and a tool call is
    answered through `adapters.emit`, which refuses it once for a row that does not block.
    Any failure exits 0, because a hook that breaks the tool it guards is worse than none."""
    with health.HookRun("trigger"):
        try:
            payload = json.load(stdin or sys.stdin)
            if not isinstance(payload, dict):
                return 0
            payload = _host_payload(payload)
            fired: list[tuple[Path, str]] = []
            message, block = fire(payload, host, fired)
            if fired:
                log_fires(payload, fired)
        except Exception as e:  # noqa: BLE001  a guardrail must never break the host's call; recorded
            health.health_error("trigger", "fire", e)
            return 0
        if not message:
            return 0
        return adapters.sender(payload).trigger_reply(payload, message, block, host)


def findings(root):
    """Every problem in a store's rows file, as lines; [] when clean or absent."""
    path = rows_file(root)
    named = trust.read_manifest(root).get("triggers")
    if not path.is_file():
        return [f"{_show(path)}: named by the manifest but missing"] if named else []
    try:
        data = load(path)
    except (OSError, ValueError) as e:
        return [f"{_show(path)}: unreadable ({e})"]
    import _manifest_schema
    out = [f"{_show(path)}: {f}" for f in _manifest_schema.check_value(data, SCHEMA, "")]
    rows = [r for r in data.get("rows") or [] if isinstance(r, dict)]
    cap, runnable = _cap(data), len(_runnable(data))
    if runnable > cap:
        out.append(f"{_show(path)}: {runnable} rows against a cap of {cap}; the last {runnable - cap} never run")
    seen = set()
    for i, r in enumerate(rows):
        rid = r.get("id") or f"rows[{i}]"
        if rid in seen:
            out.append(f"{_show(path)}: id {rid!r} appears twice")
        seen.add(rid)
        for k in _REGEX_KEYS:
            if isinstance(r.get(k), str):
                try:
                    re.compile(r[k])
                except re.error as e:
                    out.append(f"{_show(path)}: {rid}.{k} is not a regex ({e})")
        if isinstance(r.get("owner"), str):
            why = _owner_missing(root, r["owner"])
            if why:
                out.append(f"{_show(path)}: {rid}.owner {why}")
    return out


def _named_roots(name):
    """The stores `check` and `stats` read: `name`'s alone, else every store that can fire
    from here and each host's own. None, with the reason printed, for an unknown or
    untrusted store."""
    if name:
        root = corpus.resolve(name)
        if root is None:
            return None
        if not trust.trusted(root):
            print(f"{root} is not trusted, so its rows file is not read; a person trusts it with  "
                  f"locket trust {root}", file=sys.stderr)
            return None
        return [root]
    roots = stores_for(os.getcwd())
    for h in adapters.HOSTS:               # every other host's own store, after this one's
        other = h.home()
        if other.is_dir() and other not in roots:
            roots.insert(1, other)
    return roots


def check(argv):
    """`locket trigger check [corpus]`: lint the rows files that can fire from here, or one store's."""
    roots = _named_roots(argv[0] if argv else None)
    if roots is None:
        return 1
    problems, files = [], 0
    for root in roots:
        path = rows_file(root)
        if path.is_file():
            files += 1
            try:
                n = str(len(load(path).get("rows") or []))
            except (OSError, ValueError, AttributeError, TypeError):
                n = "?"
            print(f"{_show(path)}: {n} rows")
        problems += findings(root)
    for p in problems:
        print(p)
    print(f"checked {files} rows file(s) in {', '.join(_show(r) for r in roots) or 'no store'}: "
          + (f"{len(problems)} problem(s)" if problems else "clean"))
    return 1 if problems else 0


def read_fires(log, since):
    """(lines at or after `since`, the log's first timestamp, malformed line count) from the
    fire log; a missing log reads as empty, and an unreadable one as empty with count -1."""
    kept: list[dict] = []
    first: "str | None" = None
    bad = 0
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return kept, first, bad
    except OSError as e:
        print(f"{_show(log)} is unreadable ({e.strerror}); its fires are not counted.", file=sys.stderr)
        return kept, first, -1
    for line in text.splitlines():
        try:
            rec = json.loads(line)
            t = rec["t"]
            if not isinstance(t, str):
                raise ValueError(t)
        except (ValueError, KeyError, TypeError):
            bad += 1
            continue
        first = t if first is None else min(first, t)
        if t >= since:
            kept.append(rec)
    return kept, first, bad


def stats(argv):
    """`locket trigger stats [corpus] [--days N]`: per row, how often it fired, in how many
    sessions, and when last, from the log the hook writes. A fire is a row speaking, never a
    row obeyed. `per agent` divides fires by the agents that heard them, a session and each of
    its subagents counting apart, since each reads its own transcript: a row meant to go quiet
    once its skill loads that fires several times per agent has an `unless_transcript` missing
    how agents load it, or keeps losing the load to compaction. On Hermes a row that does
    not block refuses the call once and fires again on the retry, so it counts twice."""
    days, rest = 30, []
    it = iter(argv)
    for a in it:
        if a == "--days":
            try:
                days = int(next(it))
            except (StopIteration, ValueError):
                days = 0
            if not 1 <= days <= 36500:
                print("usage: locket trigger stats [corpus] [--days N], N a whole number of days",
                      file=sys.stderr)
                return 1
        else:
            rest.append(a)
    roots = _named_roots(rest[0] if rest else None)
    if roots is None:
        return 1
    since = health.utc(time.time() - days * 86400)
    log = paths.PATHS.trigger_log
    lines, first, bad = read_fires(log, since)
    for root in roots:
        path = rows_file(root)
        if not path.is_file():
            continue
        try:
            data = load(path)
            ids = [str(r.get("id", "trigger")) for r in data.get("rows") or [] if isinstance(r, dict)]
            runnable = [str(r.get("id", "trigger")) for r in _runnable(data)]
            cap = _cap(data)
        except (OSError, ValueError, TypeError):
            print(f"{_show(path)}: unreadable; `locket trigger check` names why")
            continue
        # the same store however its path was spelled when the hook logged it (a symlink, a case)
        ours = {s for s in {r.get("store") for r in lines} if isinstance(s, str) and fsio.same(s, root)}
        mine = [r for r in lines if r.get("store") in ours]
        print(_show(path))
        print(f"  {'fires':>6} {'sessions':>8} {'per agent':>9}  {'last':<10}  row")
        for rid in ids + sorted({str(r.get("row")) for r in mine} - set(ids)):
            hits = [r for r in mine if str(r.get("row")) == rid]
            sessions = {r.get("session") for r in hits}
            agents = {(r.get("session"), r.get("agent")) for r in hits}
            last = max((r["t"] for r in hits), default="-")[:10]
            per = f"{len(hits) / len(agents):.1f}" if hits else "-"
            note = ("  (no longer in the file)" if rid not in ids
                    else "  (invalid, not running)" if rid not in runnable
                    else "  (over the cap, not running)" if runnable.index(rid) >= cap else "")
            print(f"  {len(hits):>6} {len(sessions):>8} {per:>9}  {last:<10}  "
                  f"{fsio.relay(rid, 60)}{note}")
    if bad < 0:
        print(f"{_show(log)} could not be read, so every count above is zero.")
    elif first is None:
        print(f"No fire logged yet in {_show(log)}.")
    elif first > since:
        print(f"Over {days} days, but {_show(log)} reaches back only to {first[:10]}.")
    else:
        print(f"Over {days} days, from {since[:10]}.")
    if bad > 0:
        print(f"{bad} malformed line(s) in {_show(log)} skipped.")
    return 0


def main(argv):
    if argv[:1] == ["check"]:
        return check(argv[1:])
    if argv[:1] == ["stats"]:
        return stats(argv[1:])
    if argv[:1] == ["schema"]:
        print(json.dumps(SCHEMA, indent=2))
        return 0
    if argv or sys.stdin.isatty():
        print("usage: locket trigger [check [corpus] | stats [corpus] [--days N] | schema]; with no argument it is the hook, "
              "JSON on stdin", file=sys.stderr)
        return 1
    return hook()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
