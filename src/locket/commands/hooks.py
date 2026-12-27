"""What a host calls at its boundaries: the write-time hooks (one JSON payload on stdin
each, never for manual use), the trigger hook, and the usage ledger's SessionEnd hook,
with the reports a person reads off the last two.
"""
import os
import signal
import sys
from contextlib import contextmanager
from pathlib import Path

import adapters
import bashguard
import gate
import grepassist
import health
import ledger
from commands import Tool, Verb


def hook_mode(payload):
    """The write gate on one normalised Write or Edit, delivered to the host. Reached
    from `hook`, and from `bashguard` when a shell call turned out to be a Codex patch."""
    ti = payload["tool_input"]
    d = gate.evaluate_write(str(ti.get("file_path", "")), ti, append=bool(ti.get("_append")),
                            autonomous=os.environ.get("CLAUDE_AUTONOMOUS") == "1", payload=payload)
    return adapters.emit(payload, d.message, d.blocking, "hook")


def _write():
    payload = adapters.read_payload()
    return 0 if payload is None else hook_mode(payload)


# Under the 5 seconds `adapters/claude_code.py` gives the shell guard, with room for Python to start
SHELL_SECONDS = 3.0
SHELL_TOO_SLOW = ("Locket could not finish checking this command in {s:g} seconds, so it is refused unchecked. "
                  "Split it, and write long text with Write or Edit. If the command is short, the machine is "
                  "busy: run it again.")


class _OutOfTime(BaseException):
    """Past every `except Exception` between the check and `_shell`."""


@contextmanager
def _limit(seconds):
    """Raises `_OutOfTime` in the block after `seconds`. A host runs the command once its hook times
    out, so a check that cannot finish has to end in a refusal here. Main thread only."""
    def stop(*_):
        raise _OutOfTime
    before = signal.signal(signal.SIGALRM, stop)
    # ⚠ once, never repeating: a second tick can land outside every `except` and end the hook in a traceback
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def _shell():
    """PreToolUse on Bash: the writes the write gate never sees."""
    payload = adapters.read_payload()
    if payload is None:
        return 0
    # a Codex patch sent through the shell is an edit, and the command around it is still a command
    patch = payload["tool_name"] in ("Write", "Edit")
    if not patch and payload["tool_name"] != "Bash":
        return 0
    try:
        with _limit(SHELL_SECONDS):
            msg, blocking = bashguard.decide(str(payload["tool_input"].get("_shell" if patch else "command", "")), payload.get("cwd"),
                                             autonomous=os.environ.get("CLAUDE_AUTONOMOUS") == "1")
    except _OutOfTime:
        msg, blocking = SHELL_TOO_SLOW.format(s=SHELL_SECONDS), True
    except Exception as e:  # noqa: BLE001  a guardrail must never break the shell
        health.health_error("bashguard", "decision", e)
        msg, blocking = None, False
    if patch and not blocking:
        return hook_mode(payload)
    return adapters.emit(payload, msg, blocking, "bashguard")


def _search():
    """PreToolUse on Grep or Bash: the store's ranked neighbours, before the search runs."""
    try:
        payload = adapters.read_payload()
    except Exception as e:  # noqa: BLE001  a payload normalise cannot read
        health.health_error("grepassist", "rank", e)
        return grepassist.log("?", "declined", f"error:{type(e).__name__}", "")
    if payload is None:
        return 0
    return adapters.emit(payload, grepassist.advise(payload), False, "grepassist")


def _entry(verb, fn):
    """`run` for a write-time hook: its run recorded, so one a host abandoned or whose
    catch-all swallowed an error shows in `locket doctor`. A verb outside
    `health.HEALTH_VERBS` would be counted under `?`."""
    assert verb in health.HEALTH_VERBS, verb

    def run(rest):
        with health.HookRun(verb):
            return fn()
    return run


def _retired(rest):
    sys.stdin.read()                        # an older Hermes config still calls `deliver`
    return 0


def _check_tool(args, session):
    """The write-time hook, on request, through the hook's own gate: the registry and
    config refusals, a CSV's schema and source rows, the one-authority nudge and the 2e
    question, over the text about to be written. It cannot stop the write, so what the
    hook would refuse comes back as advice saying the write should not land."""
    text = str(args.get("text") or "")
    path = str(args.get("path") or "")
    old = str(args.get("old_text") or "")
    if not text or not path:
        raise ValueError("text and path are required")
    p = Path(path).expanduser()
    # Three shapes, and the caller has to say which, because a filesystem connector
    # writes whole files and the hook cannot see the operation behind them:
    # `old_text` is an edit; `append` is an entry going on the end; otherwise `text`
    # is the whole new file, so a rewrite in place scores as nothing added, which
    # is the discipline being followed and must not draw a nudge naming the file.
    ti = {"old_string": old, "new_string": text} if old else {"content": text}
    d = gate.evaluate_write(str(p), ti, append=bool(args.get("append")) and not old,
                            payload={"_host": "mcp", "_asked": session.asked})
    if d.message:
        return (d.message.replace("the write is refused", "the write should not land")
                .replace(ledger.LEAD_WARNING, "About to write:")
                .replace(ledger.LEAD_BLOCKING, "About to write:"))
    return {
        "outside": (f"{p} is not inside a memory store this tool knows, so nothing to check. Call "
                    f"locket_corpora; a folder becomes a store once a person runs  locket trust <folder>."),
        "ledger": "No concerns: every row fits the ledger's schema.",
        "record": "No concerns: the change fits the record's schema.",
        "csv": (f"No concerns: {p.name} has no ledger schema, and no row it adds restates "
                f"a claim a registered store already carries."),
        "error": "The check failed inside Locket, so this text is unchecked; `locket doctor` reports the error.",
    }.get(d.checked, "No concerns: nothing here already owns this text, and the session has asked the store.")


def _doc_guide(module):
    """`locket help <verb>`: the verb's `-h`, then its module docstring past the title."""
    def guide(own):
        import importlib
        own()
        print("\n" + (importlib.import_module(module).__doc__ or "").split("\n\n", 1)[-1].rstrip())
        return 0
    return guide


def _trigger(rest):
    import trigger
    return trigger.main(rest)


def _usage(rest):
    import usage
    return usage.hook() if rest == ["hook"] else usage.main(rest)


VERBS = (
    Verb("trigger", "[check [corpus] | stats [corpus] [--days N] | schema]",
         "when a tool call or prompt matches a row in a store's triggers.json, the tool-boundary hook "
         "asks the agent the row's question; `check` lints those files, `stats` counts each row's fires "
         "from the hook's log, `schema` prints the rows' schema",
         "locket trigger check                  the rows that can fire from here\n"
         "locket trigger check council          one store's rows\n"
         "locket trigger stats --days 90        each row's fires, sessions and last fire\n"
         "locket trigger schema                 the JSON Schema a triggers.json row follows\n"
         "locket help trigger                   how rows are written and when they fire",
         run=_trigger, guide=_doc_guide("trigger")),
    Verb("usage", "[today | week | month | record] [--by project|model|day] [--json]",
         "reports the tokens Claude Code and Hermes spent, per source and project, against a typical day; "
         "keeps a ledger that outlives the transcripts",
         "locket usage                          the last 7 days, per project\n"
         "locket usage today                    today; `month` is the last 30 days\n"
         "locket usage month --by model         30 days, per model; `--by day` is one row a day\n"
         "locket usage --json                   the same summary as JSON\n"
         "locket usage record                   copy new sessions into the ledger now (the\n"
         "                                      SessionEnd hook does this on its own)",
         run=_usage, guide=_doc_guide("usage")),
    Verb("hook", hidden=True, run=_entry("hook", _write),
         mcp=Tool("Run the write-time checks on text you are about to write into a "
                  "memory file: which file already owns it, and whether this session "
                  "has asked the store yet. Advisory; read it, then write.", _check_tool,
                  {"text": {"type": "string", "description":
                            "The text about to be written: the whole new file, or with "
                            "`append` true just the entry being added to the end."},
                   "path": {"type": "string", "description": "Absolute path of the memory file."},
                   "old_text": {"type": "string", "description":
                                "For an edit, the text being replaced; `text` is then its replacement."},
                   "append": {"type": "boolean", "description":
                              "True when `text` is an entry appended to the file rather than "
                              "the whole new file (default false)."}},
                  name="locket_check_before_write")),
    Verb("bashguard", hidden=True, run=_entry("bashguard", _shell)),
    Verb("grepassist", hidden=True, run=_entry("grepassist", _search)),
    Verb("deliver", hidden=True, run=_retired),
)

# The PreToolUse entry points, which `memscan.py <verb>` reaches without the CLI.
ENTRIES = {v.name: v for v in VERBS if v.hidden}
