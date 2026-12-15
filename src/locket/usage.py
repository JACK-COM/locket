"""usage: how many tokens your agents spent, against what a typical day spends.

Claude Code writes every response's token counts into its transcripts and deletes each
transcript after 30 days; Hermes keeps a running total per session in its state.db and
prunes sessions after 90. `locket usage record` copies both into one ledger,
`~/.locket/usage.csv`, one row per day, source, project, and model, so a day survives its
source. Each record folds every whole month that ended more than FOLD_AFTER days ago into
one row per month, source, project, and model, dated `YYYY-MM`, so the ledger grows by
month, not by day. The report reads daily rows only, and its widest window sits inside
that age. It is safe to run any number of times: it rewrites only the days its sources
still hold, and never replaces a day with a smaller one. A day half-deleted by its source
looks like a smaller one. `locket install --hooks` runs it when each Claude Code session
ends, and the report runs it first, so the ledger stays current without a scheduler.

`locket usage` reports the last 7 days (`today` for 1, `month` for 30) per source, against
the median day of the 28 before, and the projects that spent most. Token kinds are never
added together: a cache read costs a fraction of a fresh input token, and an output token
costs several times one. A single total would rank a cheap day above a dear one. The
cache-read share is the part of all input served from the cache, the one number you move
by how you work. A long session re-reads its context cheaply; a fresh one pays for it again.

It reports tokens only. A price table would go stale, and a subscription is not billed per
token; the host's plan limits have no source Locket can verify, and other hosts are not
read. `--claude DIR` and `--hermes DB` (or LOCKET_USAGE_CLAUDE and LOCKET_USAGE_HERMES)
point at a source somewhere else; a missing source is skipped with a line saying so.
"""
import csv
import datetime as dt
import glob
import io
import json
import os
import sqlite3
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import fsio
import health
import hosts
import paths

FIELDS = ("date", "source", "project", "model", "sessions", "responses",
          "input", "cache_write", "cache_read", "output", "reasoning")
KINDS = ("input", "cache_write", "cache_read", "output")
NUMS = FIELDS[4:]
PERIODS = {"today": 1, "week": 7, "month": 30}
BASELINE = 28       # days before the period whose median day is "typical"
MIN_BASELINE = 7    # fewer ledger days than this and there is no typical day yet
# Past the longest a source keeps a day (Hermes prunes at 90), so no source can return a day
# already folded: one read back would sit beside its month row and be counted twice.
FOLD_AFTER = 120
if max(PERIODS.values()) + BASELINE >= FOLD_AFTER:      # a report window must never reach a folded month
    raise RuntimeError("usage: widen FOLD_AFTER past the longest period plus its baseline")


def _is_day(r):
    return len(r["date"]) == 10


def _order(rows):
    return sorted(rows, key=lambda r: (r["date"], r["source"], r["project"], r["model"]))


def _unfolded(fresh, old):
    """`fresh` less every row whose month, source, project and model `old` already holds
    folded. A folded month keeps no days, so a day read back into it cannot be told from one
    already counted and is dropped; that happens when the clock steps forward past a fold and
    back. A project or model the month never held, and a month never folded (a new ledger, a
    source that keeps days longer than FOLD_AFTER), pass, and the fold takes them."""
    folded = {(r["date"], r["source"], r["project"], r["model"]) for r in old if not _is_day(r)}
    return [r for r in fresh if (r["date"][:7], r["source"], r["project"], r["model"]) not in folded]


def fold_cutoff(today=None):
    """The first day still kept daily: the first of the month after the last whole month that
    ended more than FOLD_AFTER days ago. Every daily row before it belongs to a folded month."""
    edge = (today or dt.date.today()) - dt.timedelta(days=FOLD_AFTER)
    return edge.replace(day=1).isoformat()


def fold(rows, today=None):
    """`rows` with every daily row before the cutoff summed into one row per month, source,
    project and model. Token counts and responses add exactly; `sessions` adds the daily
    counts, so a session that crossed midnight counts once per day it touched. Rows already
    folded pass through and absorb any daily row of their own month."""
    cut = fold_cutoff(today)
    kept, months = [], defaultdict(list)
    for r in rows:
        if _is_day(r) and r["date"] >= cut:
            kept.append(r)
        else:
            months[(r["date"][:7], r["source"], r["project"], r["model"])].append(r)
    folded = [{"date": d, "source": src, "project": proj, "model": m, **_sum(group)}
              for (d, src, proj, m), group in months.items()]
    return _order(kept + folded)


def _claude_dir(flag=None):
    if flag or os.environ.get("LOCKET_USAGE_CLAUDE"):
        return Path(flag or os.environ["LOCKET_USAGE_CLAUDE"]).expanduser()
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or hosts.claude()).expanduser() / "projects"


def _hermes_db(flag=None):
    if flag or os.environ.get("LOCKET_USAGE_HERMES"):
        return Path(flag or os.environ["LOCKET_USAGE_HERMES"]).expanduser()
    return Path(os.environ.get("HERMES_HOME") or hosts.home("hermes")).expanduser() / "state.db"


def _project(cwd):
    if not cwd:
        return ""
    home = str(paths.HOME)
    return "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + "/") else cwd


def _day(ts):
    """The local calendar day of an ISO timestamp or epoch seconds, as YYYY-MM-DD."""
    if isinstance(ts, (int, float)):
        return dt.datetime.fromtimestamp(ts).date().isoformat()
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return t.astimezone().date().isoformat()


def _blank():
    return {k: 0 for k in NUMS} | {"_sessions": set()}


def read_claude(root, since=None, notes=None):
    """{(date, project, model): counts} from the transcripts under `root`, each response
    once. Claude Code writes a response's usage on every line of its content blocks, and
    a resumed session copies the lines it resumes, so a line counts only on the first
    sight of its message id and request id: without that, a day reads about 2.5 times
    its size. Only files touched on or after `since` (epoch seconds) are opened."""
    rows: defaultdict[tuple, dict] = defaultdict(_blank)
    if not root.is_dir():
        if notes is not None:
            notes.append(f"claude: no transcripts at {root}; skipped")
        return rows
    seen = set()
    for f in sorted(glob.glob(str(root / "**" / "*.jsonl"), recursive=True)):
        try:
            if since and os.path.getmtime(f) < since:
                continue
            fh = open(f, errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue            # cheap: most lines are tool output
                try:
                    d = json.loads(line)
                    msg = d["message"]
                    u = msg["usage"]
                except (ValueError, KeyError, TypeError):
                    continue
                model = msg.get("model") or ""
                if d.get("type") != "assistant" or not d.get("timestamp") or model == "<synthetic>":
                    continue
                key = (msg.get("id"), d.get("requestId"))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    r = rows[(_day(d["timestamp"]), _project(d.get("cwd")), model)]
                except ValueError:
                    continue
                r["_sessions"].add(d.get("sessionId"))
                r["responses"] += 1
                r["input"] += u.get("input_tokens") or 0
                r["cache_write"] += u.get("cache_creation_input_tokens") or 0
                r["cache_read"] += u.get("cache_read_input_tokens") or 0
                r["output"] += u.get("output_tokens") or 0
                r["reasoning"] += (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0
    return rows


def read_hermes(db, notes=None):
    """{(date, project, model): counts} from Hermes's state.db, a session counted on the day
    it started. `session_model_usage` holds every call per session and model, auxiliary
    ones (titles, compression, review) included, which the `sessions` row leaves out;
    a Hermes too old to have it is read from `sessions`. A subagent's calls sit on its
    own session, never its parent's. Read-only, and tolerant of a missing column."""
    rows: defaultdict[tuple, dict] = defaultdict(_blank)
    if not db.is_file():
        if notes is not None:
            notes.append(f"hermes: no state.db at {db}; skipped")
        return rows
    cols = {"input_tokens": "input", "cache_write_tokens": "cache_write", "cache_read_tokens": "cache_read",
            "output_tokens": "output", "reasoning_tokens": "reasoning", "api_call_count": "responses"}
    try:
        with fsio.sqlite_ro(db, timeout=5.0) as con:
            have = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
            per_model = {r[1] for r in con.execute("PRAGMA table_info(session_model_usage)")}
            if "started_at" not in have:
                raise sqlite3.OperationalError("no sessions.started_at")
            # joined as one list, so a table holding no token column still reads its sessions
            if {"session_id", "model"} <= per_model:
                use = [c for c in cols if c in per_model]
                sel = ["s.started_at", "s.cwd" if "cwd" in have else "NULL", "u.model", "u.session_id",
                       *("u." + c for c in use)]
                q = f"SELECT {', '.join(sel)} FROM session_model_usage u JOIN sessions s ON s.id = u.session_id"
            else:
                use = [c for c in cols if c in have]
                sel = ["started_at", "cwd" if "cwd" in have else "NULL", "model" if "model" in have else "NULL",
                       "id", *use]
                q = f"SELECT {', '.join(sel)} FROM sessions"
            for rec in con.execute(q):
                v = dict(zip(["started_at", "cwd", "model", "id", *use], rec, strict=True))
                r = rows[(_day(v["started_at"]), _project(v.get("cwd")), v.get("model") or "")]
                r["_sessions"].add(v.get("id"))
                for c in use:
                    r[cols[c]] += v[c] or 0
    except sqlite3.Error as e:
        if notes is not None:
            notes.append(f"hermes: {db} unreadable ({e}); skipped")
    return rows


def load(path=None):
    path = path or paths.PATHS.usage_ledger
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            rd = csv.DictReader(fh)
            if tuple(rd.fieldnames or ()) != FIELDS:
                raise SystemExit(f"{path}: columns are not {', '.join(FIELDS)}; move it aside to start a new ledger")
            return [{**r, **{k: int(r[k] or 0) for k in NUMS}} for r in rd]
    except FileNotFoundError:
        return []


def _fresh(source, found):
    return [{"date": d, "source": source, "project": p, "model": m, **{k: c[k] for k in NUMS},
             "sessions": len(c["_sessions"])} for (d, p, m), c in found.items()]


def merge(old, fresh, since_day=None):
    """The ledger after a record: each (source, day) the sources returned replaces the
    recorded one, unless it has fewer responses, which is a day its source has begun to
    delete. A day before `since_day` was not read this time and stays as recorded."""
    def by_day(rows):
        out = defaultdict(list)
        for r in rows:
            out[(r["source"], r["date"])].append(r)
        return out
    kept, new = by_day(old), by_day(fresh)
    for key, rows in new.items():
        if since_day and key[1] < since_day:
            continue
        if sum(r["responses"] for r in rows) >= sum(r["responses"] for r in kept.get(key, [])):
            kept[key] = rows
    return _order(r for rows in kept.values() for r in rows)


def record(claude=None, hermes=None, full=False, ledger=None, quiet=False):
    """Read both sources into the ledger. Claude transcripts are opened only when touched
    since the day before the last record, unless `full` or there is no ledger yet: a line
    dated on or after that day lives in a file modified on or after it."""
    ledger = ledger or paths.PATHS.usage_ledger
    notes: list[str] = []
    since = since_day = None
    if not full and ledger.is_file():
        start = dt.date.fromtimestamp(ledger.stat().st_mtime) - dt.timedelta(days=1)
        since_day = start.isoformat()
        since = time.mktime(start.timetuple())
    claude_rows = _fresh("claude", read_claude(_claude_dir(claude), since, notes))
    hermes_rows = _fresh("hermes", read_hermes(_hermes_db(hermes), notes))
    old = load(ledger)
    today = dt.date.today()
    claude_rows, hermes_rows = _unfolded(claude_rows, old), _unfolded(hermes_rows, old)
    rows = merge(old, [r for r in claude_rows if not since_day or r["date"] >= since_day], since_day)
    rows = fold(merge(rows, hermes_rows), today)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, FIELDS)
    w.writeheader()
    w.writerows(rows)
    for stale in ledger.parent.glob(".usage-*"):      # a writer killed before its rename
        try:
            if time.time() - stale.stat().st_mtime > health.HEALTH_TEMP_AGE:
                stale.unlink()
        except OSError:
            pass
    # bytes, so the text layer adds no newline translation to the csv module's \r\n
    fsio.replace_atomic(ledger, buf.getvalue().encode("utf-8"), ".usage-")
    if not quiet:
        for n in notes:
            print(n, file=sys.stderr)
        print(f"recorded {len(rows)} rows ({len(rows) - len(old):+d}) in {ledger}")
    return rows, notes


# --- report ---------------------------------------------------------------------

def _h(n):
    for unit, size in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(n) >= size:
            return f"{n / size:.1f}{unit}"
    return str(n)


def _share(t):
    fed = t["input"] + t["cache_write"] + t["cache_read"]
    return t["cache_read"] / fed if fed else None


def _sum(rows):
    t = {k: 0 for k in NUMS}
    for r in rows:
        for k in NUMS:
            t[k] += r[k]
    return t


def summarize(rows, days, today=None):
    """The period's totals by source and by project and model, and the typical day: the
    median over the BASELINE days before the period, counted from the ledger's first day,
    so a machine with a week of history is not compared against three empty ones."""
    today = today or dt.date.today()
    rows = [r for r in rows if _is_day(r)]              # a folded month is history, never a day
    start = today - dt.timedelta(days=days - 1)
    base_start = max(start - dt.timedelta(days=BASELINE),
                     min((dt.date.fromisoformat(r["date"]) for r in rows), default=start))
    in_period = [r for r in rows if start.isoformat() <= r["date"] <= today.isoformat()]
    per_day: defaultdict[str, dict[str, int]] = defaultdict(lambda: {k: 0 for k in NUMS})
    for r in rows:
        if base_start.isoformat() <= r["date"] < start.isoformat():
            for k in NUMS:
                per_day[r["date"]][k] += r[k]
    n_base = (start - base_start).days
    base_days = [per_day.get((base_start + dt.timedelta(days=i)).isoformat(), {k: 0 for k in NUMS})
                 for i in range(n_base)]
    typical = ({k: statistics.median(d[k] for d in base_days) for k in NUMS}
               if n_base >= MIN_BASELINE else None)
    group = lambda key: {v: _sum([r for r in in_period if key(r) == v])
                         for v in sorted({key(r) for r in in_period})}
    total = _sum(in_period)
    return {
        "from": start.isoformat(), "to": today.isoformat(), "days": days,
        "total": total, "per_day": {k: total[k] / days for k in NUMS},
        "cache_read_share": _share(total),
        "typical_day": typical, "typical_cache_read_share": _share(typical) if typical else None,
        "baseline_days": n_base,
        "by_source": group(lambda r: r["source"]),
        "by_project": group(lambda r: f'{r["source"]}  {r["project"] or "(no directory)"}'),
        "by_model": group(lambda r: f'{r["source"]}  {r["model"] or "(unknown)"}'),
        "by_day": group(lambda r: r["date"]),
    }


def _fit(name, width=33):
    """A project path cut from the left, whole components kept, so the part that tells
    two projects apart survives."""
    if len(name) <= width:
        return name
    src, _, path = name.partition("  ")
    keep = path.rsplit("/", 1)[-1]
    for part in reversed(path.split("/")[:-1]):
        if len(src) + len(part) + len(keep) + 5 > width:
            break
        keep = f"{part}/{keep}"
    return f"{src}  …/{keep}"[:width]


def render(s, by="project", top=8):
    head = f"{'':<34}{'responses':>10}{'input':>9}{'cache write':>13}{'cache read':>12}{'output':>9}"
    line = lambda name, t: (f"{_fit(name):<34}{t['responses']:>10,}{_h(t['input']):>9}"
                            f"{_h(t['cache_write']):>13}{_h(t['cache_read']):>12}{_h(t['output']):>9}")
    span = s["to"] if s["days"] == 1 else f'{s["from"]} to {s["to"]}'
    out = [f"locket usage: {span} ({s['days']} day{'s' * (s['days'] > 1)})", "", head]
    out += [line(src, t) for src, t in s["by_source"].items()] or ["  nothing recorded in this period"]
    if len(s["by_source"]) > 1:
        out.append(line("all", s["total"]))
    out.append("")
    typ, pd = s["typical_day"], s["per_day"]
    if typ is None:
        out.append(f"typical day: not enough history yet ({s['baseline_days']} of {MIN_BASELINE} days before this period)")
    else:
        ratio = lambda k: (f"{pd[k] / typ[k]:.1f}x" if typ[k] else "new")
        out.append(f"per day vs typical (median of the {s['baseline_days']} days before): "
                   + ", ".join(f"{k.replace('_', ' ')} {ratio(k)}" for k in KINDS))
    share, tshare = s["cache_read_share"], s["typical_cache_read_share"]
    if share is not None:
        out.append(f"cache-read share: {share:.0%} of input tokens came from the cache"
                   + (f" (typical {tshare:.0%})" if tshare is not None else ""))
    groups = s[f"by_{by}"]
    if groups:
        ranked = sorted(groups.items(), key=lambda kv: (kv[0] if by == "day" else -kv[1]["responses"]))
        out += ["", f"by {by}" + (f", top {top} by responses" if by != "day" and len(ranked) > top else "") + ":", head]
        out += [line(k, t) for k, t in (ranked if by == "day" else ranked[:top])]
    return "\n".join(out)


def main(argv):
    import argparse
    p = argparse.ArgumentParser(prog="locket usage", **fsio.PLAIN_HELP, description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("period", nargs="?", default="week", choices=[*PERIODS, "record"])
    p.add_argument("--by", choices=("project", "model", "day"), default="project")
    p.add_argument("--json", action="store_true", help="print the summary as JSON")
    p.add_argument("--claude", metavar="DIR", help="Claude Code's projects folder")
    p.add_argument("--hermes", metavar="DB", help="Hermes's state.db")
    p.add_argument("--full", action="store_true", help="record: reread every transcript")
    p.add_argument("--quiet", action="store_true", help="record: print nothing")
    a = p.parse_args(argv)
    if a.period == "record":
        record(a.claude, a.hermes, a.full, quiet=a.quiet)
        return 0
    rows, notes = record(a.claude, a.hermes, quiet=True)
    s = summarize(rows, PERIODS[a.period])
    if a.json:
        print(json.dumps({**s, "notes": notes}, indent=2))
    else:
        print(render(s, a.by))
        for n in notes:
            print(n)
    return 0


def hook():
    """SessionEnd: record, silently, and never fail the host's exit."""
    try:
        sys.stdin.read()
        record(quiet=True)
    except (Exception, SystemExit):  # noqa: BLE001  load() exits on a foreign ledger; neither may reach the host's shutdown
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
