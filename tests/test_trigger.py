"""trigger's behaviour suite: rows, windows, caps, firing and the ask-once record."""
import json
import sys
import time
import unittest
from pathlib import Path

from tests.harness import fixture_env

import gate
import manifest
import paths
import trigger as tg
from adapters import hermes

def _suite():
    """Offline, in a throwaway home: firing, silencing, blocking, the cap, the quiet
    directories and the lint."""
    import io
    import tempfile
    with tempfile.TemporaryDirectory() as t:
        host, proj = Path(t) / "host", Path(t) / "proj"
        (host / "memory").mkdir(parents=True)
        (host / "memory/owner.md").write_text("The fact lives here.\n")
        (host / "RULINGS.csv").write_text("Ruling,Area\nNever do the thing.,practice\n")
        proj.mkdir()
        (proj / manifest.MANIFEST).write_text('{"triggers": "rules.json"}\n')
        transcript = Path(t) / "t.jsonl"
        transcript.write_text('{"skill": "loaded"}\n')
        (host / manifest.TRIGGERS).write_text(json.dumps({
            "quiet_under": [str(Path(t) / "quiet")],
            "rows": [
                {"id": "git-reset", "tools": "Bash", "content": r"git\s+reset\s+--hard",
                 "question": "This discards uncommitted work.", "owner": "memory/owner.md"},
                {"id": "blocker", "tools": "Bash", "content": "rm -rf /", "unless": "RM-OK:",
                 "block": True, "everywhere": True, "question": "Refused; add RM-OK: <reason>."},
                {"id": "once", "tools": "Read", "content": r"\.pdf$", "unless_transcript": '"skill": "loaded"',
                 "question": "Sift it first."},
                {"id": "prompt", "tools": "UserPromptSubmit", "content": "hermes", "ignorecase": True,
                 "block": True, "question": "Load the skill."},
                {"id": "hermes-raw", "tools": "browser_navigate|patch", "content": "https|zzz", "question": "Raw name."},
            ]}))
        (proj / "rules.json").write_text(json.dumps({"cap": 1, "rows": [
            {"id": "proj-row", "tools": "Write", "content": "enum", "question": "Name, not value.",
             "owner": str(host / "RULINGS.csv#practice")},
            {"id": "second", "tools": "Write", "content": "x", "question": "Never runs."}]}))

        other = Path(t) / "elsewhere"       # in no store but the host's
        other.mkdir()

        def run(tool, inp, cwd=other, **kw):
            return tg.fire({"tool_name": tool, "tool_input": inp, "cwd": str(cwd), **kw}, host=host)

        msg, block = run("Bash", {"command": "git reset --hard"})
        assert "[git-reset]" in msg and not block, msg
        assert f"-> {tg._show(host / 'memory/owner.md')}" in msg, "the owner was not shown"
        assert run("Bash", {"command": "git status"})[0] == "", "fired on a non-matching command"
        assert run("Bash", {"command": "rm -rf / now"}) == ("[blocker] Refused; add RM-OK: <reason>.", True)
        assert run("Bash", {"command": "rm -rf / RM-OK: test"})[0] == "", "`unless` did not silence"
        assert "[once]" in run("Read", {"file_path": "a.pdf"})[0], "a transcript-gated row did not fire"
        assert run("Read", {"file_path": "a.pdf"}, transcript_path=str(transcript))[0] == "", \
            "a transcript-gated row fired after its pattern was on record"
        msg, block = run("Write", {"file_path": "x.py", "content": "enum"}, cwd=proj)
        assert "[proj-row]" in msg and "[over-cap]" in msg and "second" in msg and "[second]" not in msg, msg
        assert "RULINGS.csv#practice" in msg, "a CSV owner lost its label"
        assert "[over-cap]" in run("Bash", {"command": "ls"}, cwd=proj)[0], "the over-cap notice went quiet"
        assert "[proj-row]" not in run("Write", {"content": "enum"})[0], "a project row fired outside its store"
        quiet = Path(t) / "quiet/sub"
        quiet.mkdir(parents=True)
        assert run("Bash", {"command": "git reset --hard"}, cwd=quiet)[0] == "", "a row fired under quiet_under"
        assert run("Bash", {"command": "rm -rf /"}, cwd=quiet)[1], "an `everywhere` row stayed quiet"
        msg, block = tg.fire({"hook_event_name": "UserPromptSubmit", "prompt": "Ask Hermes", "cwd": str(other)},
                          host=host)
        assert "[prompt]" in msg and not block, "a prompt row matched wrongly, or blocked a prompt"

        # Hermes: its tool names map onto the rows', a prompt arrives on pre_llm_call
        def herm(tool, inp, **kw):
            return tg.fire({"hook_event_name": "pre_tool_call", "tool_name": tool, "tool_input": inp,
                         "cwd": str(other), "session_id": "s1", **kw}, host=host)
        assert "[git-reset]" in herm("terminal", {"command": "git reset --hard"})[0], "terminal is not Bash"
        assert herm("terminal", {"command": "rm -rf /"})[1], "a block row did not block on Hermes"
        assert "[once]" in herm("read_file", {"path": "a.pdf"})[0], "read_file is not Read, or path was lost"
        assert "[proj-row]" in tg.fire({"hook_event_name": "pre_tool_call", "tool_name": "write_file",
                                     "tool_input": {"path": "x.py", "content": "enum"}, "cwd": str(proj)},
                                    host=host)[0], "write_file is not Write"
        assert "[hermes-raw]" in herm("browser_navigate", {"url": "https://x"})[0], \
            "a Hermes tool with no Claude Code twin was not matched by its own name"
        assert "[hermes-raw]" in herm("patch", {"path": "x.md", "new_string": "zzz"})[0], \
            "a row naming a mapped Hermes tool by its own name did not fire"
        saved_homes = dict(paths.PATHS.host_stores)
        paths.PATHS.host_stores.update(council=other, hermes=host)
        try:
            assert "[git-reset]" in tg.fire({"hook_event_name": "pre_tool_call", "tool_name": "terminal",
                                          "tool_input": {"command": "git reset --hard"}, "cwd": str(other)})[0], \
                "a Hermes call did not read Hermes's own rows"
        finally:
            paths.PATHS.host_stores.clear(); paths.PATHS.host_stores.update(saved_homes)
        import sqlite3
        con = sqlite3.connect(host / "state.db")
        con.execute("create table messages (session_id text, role text, content text, tool_calls text)")
        con.execute("""insert into messages values ('s1', 'tool', '{"skill": "loaded"}', null)""")
        con.commit()
        con.close()
        assert herm("read_file", {"path": "a.pdf"})[0] == "", "unless_transcript did not read state.db"
        assert "[once]" in herm("read_file", {"path": "a.pdf"}, session_id="s2")[0], \
            "another session's messages silenced a row"
        llm = lambda m: {"hook_event_name": "pre_llm_call", "session_id": "s1", "cwd": str(other),
                         "extra": {"user_message": m}}
        msg, block = tg.fire(llm("Ask Hermes"), host=host)
        assert "[prompt]" in msg and not block, "a Hermes prompt row did not fire, or blocked"
        assert "[prompt]" in tg.fire(llm([{"type": "text", "text": "hermes?"}, {"type": "image_url"}]), host=host)[0], \
            "a multimodal prompt's text was not read"

        def hook_out(payload):
            out, err = io.StringIO(), io.StringIO()
            saved_out, saved_err = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = out, err
            try:
                rc = tg.hook(io.StringIO(json.dumps(payload)), host=host)
            finally:
                sys.stdout, sys.stderr = saved_out, saved_err
            return rc, out.getvalue()
        rc, out = hook_out(llm("hermes"))
        assert rc == 0 and "[prompt]" in json.loads(out)["context"], "a prompt row's context was not stdout JSON"
        saved = paths.PATHS; paths.PATHS = saved.replace(pending_dir=Path(t) / "pending")
        try:
            advise = {"hook_event_name": "pre_tool_call", "tool_name": "terminal", "session_id": "s9",
                      "tool_input": {"command": "git reset --hard"}, "cwd": str(other)}
            rc, out = hook_out(advise)
            sent = json.loads(out)
            assert rc == 2 and sent["action"] == "block" and sent["message"].startswith(hermes.ONCE_NOTE) \
                and "[git-reset]" in sent["message"], "an advisory row did not refuse the Hermes call once"
            other_call = dict(advise, tool_input={"command": "git reset --hard HEAD"})
            assert hook_out(other_call)[0] == 2 and hook_out(other_call)[0] == 2, \
                "the repeat passed before state.db showed the question"
            con = sqlite3.connect(host / "state.db")
            con.execute("alter table messages add column timestamp real")
            con.execute("insert into messages values ('s9', 'tool', ?, null, ?)",
                        (json.dumps({"error": json.loads(out)["message"]}), time.time()))
            con.commit()
            con.close()
            assert hook_out(dict(advise, tool_input={"command": "git reset --hard ."}))[0] == 2, \
                "a different call passed on another call's record"
            assert hook_out(advise) == (0, ""), "the host's state.db showing the question did not lift it"
            rc, out = hook_out(dict(advise, tool_input={"command": "rm -rf /"}))
            assert rc == 2 and hermes.ONCE_NOTE not in json.loads(out)["message"], \
                "a block row was worded as refuse-once"
        finally:
            paths.PATHS = saved

        # Codex: Claude Code's payload with a turn id; an edit is a patch, read as the Write it amounts to
        cx = lambda tool, inp, **kw: {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp,
                                      "turn_id": "t1", "cwd": str(proj), **kw}
        patch = "*** Begin Patch\n*** Add File: x.py\n+enum\n*** End Patch"
        assert "[proj-row]" in tg.fire(cx("apply_patch", {"command": patch}), host=host)[0], \
            "a native Codex patch was not read as a Write"
        assert "[proj-row]" in tg.fire(cx("Bash", {"command": f"apply_patch <<'P'\n{patch}\nP"}), host=host)[0], \
            "a Codex patch through the shell was not read as a Write"
        rc, out = hook_out(cx("Bash", {"command": "rm -rf /"}, cwd=str(other)))
        deny = json.loads(out)["hookSpecificOutput"]
        assert rc == 0 and deny["permissionDecision"] == "deny" and "[blocker]" in deny["permissionDecisionReason"], \
            "a block row did not refuse the Codex call in the deny shape"
        rc, out = hook_out(cx("Bash", {"command": "git reset --hard"}, cwd=str(other)))
        assert rc == 0 and "[git-reset]" in json.loads(out)["hookSpecificOutput"]["additionalContext"], \
            "an advisory row did not reach Codex as context"

        assert tg.findings(host) == [] and tg.findings(other) == [], tg.findings(host)
        bad = json.loads((host / manifest.TRIGGERS).read_text())
        bad["rows"] += [{"id": "git-reset", "tools": "(", "content": "x", "question": "q",
                         "owner": "memory/gone.md", "blok": True},
                        {"id": "csv", "tools": "x", "content": "x", "question": "q", "owner": "RULINGS.csv#nope"}]
        (host / manifest.TRIGGERS).write_text(json.dumps(bad))
        found = "\n".join(tg.findings(host))
        for want in ("unknown key 'blok'", "appears twice", "tools is not a regex", "missing file: memory/gone.md",
                     "no row of RULINGS.csv carries: nope"):
            assert want in found, f"the lint missed {want!r}:\n{found}"
        assert "over-cap" not in found and "cap of 1" in "\n".join(tg.findings(proj)), "the cap went unlinted"
        (proj / "rules.json").unlink()
        assert "named by the manifest but missing" in "\n".join(tg.findings(proj))

        out = io.StringIO()
        saved = sys.stdout
        sys.stdout = out
        try:
            rc = tg.hook(io.StringIO("not json"))
        finally:
            sys.stdout = saved
        assert rc == 0 and out.getvalue() == "", "a bad payload was not ignored"
    return 0


class PatternTypes(unittest.TestCase):
    def test_a_pattern_that_is_no_string_reads_as_not_yet(self):
        # A hand-written row's `unless_transcript` is checked for presence only; a raise
        # here reached the hook's catch-all and failed every row in the store open.
        import sqlite3, tempfile
        with tempfile.TemporaryDirectory() as t:
            db, tr = Path(t) / "state.db", Path(t) / "t.jsonl"
            tr.write_text("anything\n")
            con = sqlite3.connect(db)
            con.execute("create table messages(session_id, content, tool_calls)")
            con.commit(); con.close()
            for bad in (5, ["x"]):
                self.assertFalse(hermes.session_has(db, "s", bad))
                self.assertFalse(tg._transcript_has(tr, bad))


class Compaction(unittest.TestCase):
    LOAD = '{"type":"user","message":"skills/software-dev/SKILL.md"}'
    PAT = r"skills/software-dev/SKILL\.md"

    def _has(self, *lines):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            tr = Path(t) / "t.jsonl"
            tr.write_text("\n".join(lines) + "\n")
            return tg._transcript_has(tr, self.PAT)

    def test_a_load_before_the_last_compaction_no_longer_counts(self):
        for boundary in ('{"type":"system","subtype":"compact_boundary"}',
                         '{"type":"compacted","payload":{}}'):
            self.assertFalse(self._has(self.LOAD, boundary, '{"type":"user"}'), boundary)

    def test_the_summary_naming_the_load_does_not_count(self):
        summary = '{"type":"user","isCompactSummary":true,"message":"skills/software-dev/SKILL.md"}'
        self.assertFalse(self._has(self.LOAD, '{"subtype":"compact_boundary"}', summary))

    def test_a_long_summary_with_its_flag_past_the_scan_cap_does_not_count(self):
        # Claude Code writes the flag after the message body, which can pass MAX_SCAN
        summary = ('{"type":"user","message":"skills/software-dev/SKILL.md ' + "x" * 70000
                   + '","isCompactSummary":true}')
        self.assertFalse(self._has(self.LOAD, '{"subtype":"compact_boundary"}', summary))

    def test_a_load_after_the_compaction_counts(self):
        self.assertTrue(self._has('{"subtype":"compact_boundary"}', self.LOAD))
        self.assertTrue(self._has(self.LOAD))
        self.assertTrue(self._has(self.LOAD, '{"subtype":"compact_boundary"}',
                                  '{"subtype":"compact_boundary"}', self.LOAD), "after the last of two")
        self.assertFalse(self._has('{"subtype":"compact_boundary"}', self.LOAD,
                                   '{"subtype":"compact_boundary"}'), "between two")


class RestoredSkills(unittest.TestCase):
    """After a compaction Claude Code puts back the text of each skill the Skill tool loaded,
    and records them on one `invoked_skills` line."""
    CUT = '{"type":"system","subtype":"compact_boundary"}'
    LOADED = r'"skill":\s*"software-dev"|"file_path":\s*"[^"]*skills/software-dev/SKILL\.md"'

    def _line(self, *skills, kind="invoked_skills"):
        return json.dumps({"attachment": {"type": kind, "skills": [
            {"name": name, "path": f"userSettings:{name}", "content": content} for name, content in skills]},
            "type": "attachment"}, separators=(",", ":"))

    def _has(self, *lines, pattern=LOADED):
        import tempfile
        with tempfile.TemporaryDirectory() as t:
            tr = Path(t) / "t.jsonl"
            tr.write_text("\n".join(lines) + "\n")
            return tg._transcript_has(tr, pattern)

    def test_a_skill_the_compaction_put_back_counts_as_loaded(self):
        self.assertTrue(self._has(self.CUT, self._line(("software-dev", "text"))))
        self.assertTrue(self._has(self.CUT, self._line(("software-dev", "text")), pattern=r'"skill":"software-dev"'),
                        "a pattern with no room for a space, as Claude Code writes the call")

    def test_a_skill_named_past_the_scan_cap_counts(self):
        self.assertTrue(self._has(self.CUT, self._line(("caveman", "x" * 70000), ("software-dev", "text"))))

    def test_a_skill_read_as_a_file_is_asked_for_again(self):
        read = '{"type":"assistant","message":{"input":{"file_path":"/h/skills/software-dev/SKILL.md"}}}'
        self.assertTrue(self._has(read))
        self.assertFalse(self._has(read, self.CUT, self._line(("caveman", "text"))))

    def test_a_skill_put_back_before_the_last_compaction_no_longer_counts(self):
        self.assertFalse(self._has(self.CUT, self._line(("software-dev", "text")), self.CUT))

    def test_a_skill_that_another_one_mentions_does_not_count(self):
        mention = ("caveman", "Load skills/software-dev/SKILL.md first")
        self.assertFalse(self._has(self.CUT, self._line(mention), pattern=r"skills/software-dev/SKILL\.md"))

    def test_a_line_of_another_shape_is_read_as_any_other(self):
        for line in ('MARK "invoked_skills"', '{"attachment":null,"k":"invoked_skills","t":"MARK"}',
                     '{"k":"invoked_skills","t":"MARK"}'):
            self.assertTrue(self._has(self.CUT, line, pattern="MARK"), line)

    def test_a_restoring_line_of_an_unknown_shape_leaves_the_row_firing(self):
        for skills in ("[5]", '[{"name":"software-dev"}]', '[{"content":"text"}]', "null"):
            line = '{"attachment":{"type":"invoked_skills","skills":%s},"t":"MARK"}' % skills
            self.assertFalse(self._has(self.CUT, line, pattern="MARK|software-dev"), line)
        self.assertFalse(self._has(self.CUT, '{"attachment":{"type":"invoked_skills"},"t":"MARK"}', pattern="MARK"))

    def test_a_skill_put_back_without_its_whole_text_is_asked_for_again(self):
        notes = ("; use Read on the skill path if you need the full text]",
                 ". Its Path is a label, not a file. " + "The full text is in SKILL.md there. " * 9)
        cut = ["x" * 19000 + "\n\n[... skill content truncated for compaction" + note for note in notes]
        for content in ("", " ", None, ["text"], *cut):
            self.assertFalse(self._has(self.CUT, self._line(("software-dev", content))), repr(content)[-40:])

    def test_a_line_separator_inside_a_skill_does_not_split_its_line(self):
        line = self._line(("software-dev", "one\u2028skills/caveman/SKILL.md")).replace("\\u2028", "\u2028")
        self.assertIn("\u2028", line)
        self.assertTrue(self._has(self.CUT, line))
        self.assertFalse(self._has(self.CUT, line, pattern=r"skills/caveman/SKILL\.md"))

    def test_a_quoted_line_does_not_count(self):
        quoted = self._line(("software-dev", "text"))
        for block in ({"type": "tool_result", "content": quoted}, {"type": "text", "text": quoted},
                      {"type": "tool_use", "input": json.loads(quoted)}):
            line = json.dumps({"type": "user", "message": {"content": [block]}}, separators=(",", ":"))
            self.assertFalse(self._has(self.CUT, line), block["type"])

    def test_another_attachment_that_lists_skills_does_not_count(self):
        other = self._line(("software-dev", "text"), kind="other")[:-1] + ',"k":"invoked_skills"}'
        self.assertFalse(self._has(self.CUT, other))

    def test_a_line_nested_past_what_the_parser_reads_is_read_as_any_other(self):
        deep = '{"k":"invoked_skills","t":"MARK","d":' + "[" * 300000 + "]" * 300000 + "}"
        self.assertTrue(self._has(self.CUT, deep, pattern="MARK"))

    def test_a_line_without_the_word_is_not_parsed(self):
        from unittest import mock
        with mock.patch.object(tg.json, "loads", side_effect=AssertionError("parsed")):
            self.assertTrue(self._has(self.CUT, '{"t":"MARK"}', pattern="MARK"))


class SubagentTranscript(unittest.TestCase):
    """A subagent's hook carries the parent's `transcript_path` and its own `agent_id`;
    a row's `unless_transcript` must read the subagent's transcript, not the parent's."""
    PAT = r"skills/software-dev/SKILL\.md"
    LOAD = '{"type":"user","message":"skills/software-dev/SKILL.md"}\n'

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        t = Path(self._tmp.name)
        self.parent = t / "sess.jsonl"
        self.parent.write_text(self.LOAD)
        (t / "sess" / "subagents").mkdir(parents=True)
        self.child = t / "sess" / "subagents" / "agent-a1b2.jsonl"
        self.child.write_text('{"type":"user","message":"other work"}\n')

    def tearDown(self):
        self._tmp.cleanup()

    def _seen(self, **kw):
        return tg._seen({"transcript_path": str(self.parent), **kw}, None, self.PAT)

    def test_a_subagent_reads_its_own_transcript(self):
        self.assertEqual(gate.own_transcript({"transcript_path": str(self.parent), "agent_id": "a1b2"}),
                         str(self.child))
        self.assertFalse(self._seen(agent_id="a1b2"), "the parent's load silenced the subagent")

    def test_a_load_in_the_subagent_counts(self):
        self.child.write_text(self.LOAD)
        self.assertTrue(self._seen(agent_id="a1b2"))

    def test_the_main_session_reads_its_transcript(self):
        self.assertEqual(gate.own_transcript({"transcript_path": str(self.parent)}), str(self.parent))
        self.assertTrue(self._seen())

    def test_a_missing_subagent_transcript_fires(self):
        self.assertFalse(self._seen(agent_id="nofile"))

    def test_a_workflow_agent_reads_its_nested_transcript(self):
        nested = Path(self._tmp.name) / "sess" / "subagents" / "workflows" / "wf_1" / "agent-w9.jsonl"
        nested.parent.mkdir(parents=True)
        nested.write_text('{"type":"user","message":"other work"}\n')
        self.assertEqual(gate.own_transcript({"transcript_path": str(self.parent), "agent_id": "w9"}),
                         str(nested))
        self.assertFalse(self._seen(agent_id="w9"), "the parent's load silenced the workflow agent")
        nested.write_text(self.LOAD)
        self.assertTrue(self._seen(agent_id="w9"), "a load in the workflow agent did not count")

    def test_an_odd_agent_id_never_reads_the_parent(self):
        for bad in ("../x", "a/b", "*", "a" * 300):
            self.assertNotEqual(gate.own_transcript({"transcript_path": str(self.parent), "agent_id": bad}),
                                str(self.parent), repr(bad))
            self.assertFalse(self._seen(agent_id=bad), repr(bad))

    def test_a_payload_with_no_usable_agent_id_reads_the_parent(self):
        for none in ("", 7, None):
            self.assertEqual(gate.own_transcript({"transcript_path": str(self.parent), "agent_id": none}),
                             str(self.parent), repr(none))
        self.assertEqual(gate.own_transcript({"transcript_path": 7, "agent_id": "a1b2"}), 7)


class FireLog(unittest.TestCase):
    """The hook appends one line per fired row; `fire` alone logs nothing; a log that
    cannot be written never costs the rows' message."""

    def _run(self, host, cwd, fn):
        import contextlib
        import io
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s1",
                   "agent_id": "a9", "tool_input": {"command": "git reset --hard"}, "cwd": str(cwd)}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = fn(payload, host)
        return rc, out.getvalue()

    def _store(self, t):
        host, cwd = Path(t) / "host", Path(t) / "work"
        host.mkdir()
        cwd.mkdir()
        (host / manifest.TRIGGERS).write_text(json.dumps({"rows": [
            {"id": "one", "tools": "Bash", "content": "git reset", "question": "First."},
            {"id": "two", "tools": "Bash", "content": "--hard", "question": "Second."},
            {"id": "none", "tools": "Bash", "content": "zzz", "question": "Never."}]}))
        return host, cwd

    def _hook(self, payload, host):
        import io
        return tg.hook(io.StringIO(json.dumps(payload)), host=host)

    def test_each_fired_row_is_one_line(self):
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            rc, out = self._run(host, cwd, self._hook)
            self.assertEqual(rc, 0)
            lines = [json.loads(x) for x in p.trigger_log.read_text().splitlines()]
            self.assertEqual([x["row"] for x in lines], ["one", "two"])
            self.assertEqual({(x["session"], x["agent"], x["tool"], x["event"]) for x in lines},
                             {("s1", "a9", "Bash", "PreToolUse")})
            self.assertTrue(all(x["store"] == str(host) and x["t"] for x in lines))

    def test_fire_alone_logs_nothing(self):
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            (msg, _block), _stdout = self._run(host, cwd, tg.fire)
            self.assertIn("[one]", msg)
            self.assertFalse(p.trigger_log.exists())

    def test_an_unwritable_log_keeps_the_message(self):
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            p.trigger_log.mkdir(parents=True)       # a directory where the log should be
            rc, out = self._run(host, cwd, self._hook)
            self.assertEqual(rc, 0)
            self.assertIn("[one]", out)
            self.assertIn("[two]", out)

    def test_a_failed_log_write_is_recorded(self):
        import tempfile
        from unittest import mock
        import health
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            p.trigger_log.mkdir(parents=True)
            with mock.patch.object(health, "health_error") as err:
                self._run(host, cwd, self._hook)
            self.assertEqual(err.call_args.args[:2], ("trigger", "log"))

    def test_a_call_that_fires_nothing_leaves_no_log(self):
        import io
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            tg.hook(io.StringIO(json.dumps({"tool_name": "Read", "tool_input": {}, "cwd": str(cwd)})), host=host)
            self.assertFalse(p.trigger_log.exists())

    def test_the_log_is_trimmed_past_its_cap(self):
        import tempfile
        from unittest import mock
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            p.trigger_log.parent.mkdir(parents=True, exist_ok=True)
            p.trigger_log.write_text("".join('{"row": "old%03d"}\n' % i for i in range(100)))
            with mock.patch.object(tg, "TRIGGER_LOG_CAP", 200):
                self._run(host, cwd, self._hook)
            rows = [json.loads(x)["row"] for x in p.trigger_log.read_text().splitlines()]
            self.assertLess(len(rows), 100)
            self.assertEqual(rows[-3:], ["old099", "one", "two"])

    def test_a_bare_payload_and_row_log_strings(self):
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host, cwd = self._store(t)
            tg.log_fires({}, [(host, 7)])
            x = json.loads(p.trigger_log.read_text())
            self.assertEqual((x["event"], x["tool"], x["session"], x["agent"], x["row"]),
                             ("PreToolUse", "", "", "", "7"))
            (host / manifest.TRIGGERS).write_text(json.dumps({"rows": [
                {"tools": "Bash", "content": "git", "question": "Q."}]}))
            fired: list = []
            tg.fire({"tool_name": "Bash", "tool_input": {"command": "git"}, "cwd": str(cwd)}, host, fired)
            self.assertEqual(fired, [(host, "trigger")])


class Stats(unittest.TestCase):
    """`locket trigger stats` over the fire log: every row listed, fires counted in the
    window, and what the log cannot show said plainly."""

    def _store(self, t):
        host = Path(t) / "host"
        host.mkdir()
        (host / manifest.TRIGGERS).write_text(json.dumps({"rows": [
            {"id": "busy", "tools": "Bash", "content": "x", "question": "Q."},
            {"id": "silent", "tools": "Bash", "content": "y", "question": "Q."}]}))
        return host

    def _stats(self, host, *args):
        import contextlib
        import io
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(tg, "_named_roots", return_value=[host]), contextlib.redirect_stdout(out):
            rc = tg.stats(list(args))
        return rc, out.getvalue()

    def _row(self, out, rid):
        return next(line.split() for line in out.splitlines() if line.rstrip().endswith(rid)
                    or f" {rid}  (" in line)

    def _log(self, p, host, lines):
        p.trigger_log.parent.mkdir(parents=True, exist_ok=True)
        p.trigger_log.write_text("".join((x if isinstance(x, str) else json.dumps({"store": str(host), **x})) + "\n"
                                         for x in lines))

    def test_counts_rows_and_lists_a_silent_one(self):
        import tempfile
        import health
        now = health.utc()
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": now, "row": "busy", "session": "s1"},
                                {"t": now, "row": "busy", "session": "s1"},
                                {"t": now, "row": "busy", "session": "s2"},
                                {"t": "2001-01-01T00:00:00Z", "row": "busy", "session": "old"},
                                {"t": now, "row": "gone", "session": "s1"},
                                "not json"])
            rc, out = self._stats(host)
            self.assertEqual(rc, 0)
            self.assertEqual(self._row(out, "busy")[:4], ["3", "2", "1.5", now[:10]])
            self.assertEqual(self._row(out, "silent")[:4], ["0", "0", "-", "-"])
            self.assertIn("gone  (no longer in the file)", out)
            self.assertIn("Over 30 days, from", out)
            self.assertIn("1 malformed line(s)", out)

    def test_a_missing_log_and_an_empty_log(self):
        import tempfile
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            rc, out = self._stats(host)
            self.assertEqual(rc, 0)
            self.assertEqual(self._row(out, "silent")[:2], ["0", "0"])
            self.assertIn("No fire logged yet", out)
            self._log(p, host, [])
            self.assertIn("No fire logged yet", self._stats(host)[1])

    def test_a_window_wider_than_the_log_says_so(self):
        import tempfile
        import health
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(), "row": "busy", "session": "s1"}])
            self.assertIn("reaches back only to", self._stats(host, "--days", "90")[1])

    def test_only_this_stores_fires_count_however_its_path_was_spelled(self):
        import os
        import tempfile
        import health
        now = health.utc()
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            link = Path(t) / "link"
            os.symlink(host, link)
            self._log(p, host, [{"t": now, "row": "busy", "session": "s1"},
                                {"t": now, "row": "busy", "session": "s2", "store": str(link)},
                                {"t": now, "row": "busy", "session": "s3", "store": str(Path(t) / "other")}])
            self.assertEqual(self._row(self._stats(host)[1], "busy")[:2], ["2", "2"])

    def test_days_widens_the_window(self):
        import tempfile
        import time
        import health
        old = health.utc(time.time() - 45 * 86400)
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": old, "row": "busy", "session": "s1"}])
            self.assertEqual(self._row(self._stats(host)[1], "busy")[0], "0")
            self.assertEqual(self._row(self._stats(host, "--days", "90")[1], "busy")[0], "1")

    def test_subagents_of_one_session_count_apart(self):
        import tempfile
        import health
        now = health.utc()
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": now, "row": "busy", "session": "s1", "agent": "a"},
                                {"t": now, "row": "busy", "session": "s1", "agent": "b"}])
            self.assertEqual(self._row(self._stats(host)[1], "busy")[:3], ["2", "1", "1.0"])

    def test_a_rows_value_that_is_no_list_is_named_not_raised(self):
        import tempfile
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            (host / manifest.TRIGGERS).write_text(json.dumps({"rows": 5}))
            rc, out = self._stats(host)
            self.assertEqual(rc, 0)
            self.assertIn("unreadable", out)

    def test_a_row_past_the_cap_is_marked(self):
        import tempfile
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            data = json.loads((host / manifest.TRIGGERS).read_text())
            (host / manifest.TRIGGERS).write_text(json.dumps({**data, "cap": 1}))
            out = self._stats(host)[1]
            self.assertIn("silent  (over the cap, not running)", out)
            self.assertNotIn("busy  (over", out)

    def test_an_invalid_row_takes_no_place_under_the_cap(self):
        """`fire` skips a row it cannot run before it counts, so `stats` and the lint count the same."""
        import tempfile
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            rows = json.loads((host / manifest.TRIGGERS).read_text())["rows"]
            (host / manifest.TRIGGERS).write_text(json.dumps({"cap": 1, "rows": [{"id": "broken"}, rows[0]]}))
            out = self._stats(host)[1]
            self.assertIn("broken  (invalid, not running)", out)
            self.assertNotIn("busy  (", out)
            self.assertNotIn("cap of", "\n".join(tg.findings(host)))

    def test_a_bad_days_value_is_refused(self):
        import contextlib
        import io
        for bad in (["--days"], ["--days", "0"], ["--days", "x"], ["--days", "100000000000000000000"]):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(tg.stats(bad), 1, bad)

    def test_an_untrusted_store_is_not_read(self):
        import contextlib
        import io
        import tempfile
        from unittest import mock
        import corpus
        import trust
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            err = io.StringIO()
            with mock.patch.object(corpus, "resolve", return_value=host), \
                    mock.patch.object(trust, "trusted", return_value=False), contextlib.redirect_stderr(err):
                self.assertEqual(tg.stats([str(host)]), 1)
            self.assertIn("is not trusted", err.getvalue())


class LogFiles(unittest.TestCase):
    """`fsio.trim_log` and `fsio.append_line`, shared by the trigger and grep-assist logs."""

    def test_a_trim_under_the_cap_or_mid_row(self):
        import tempfile
        import fsio
        with tempfile.TemporaryDirectory() as t:
            log = Path(t) / "l"
            log.write_bytes(b"aaaa\nbbbb\ncccc\n")
            fsio.trim_log(log, 100, ".x-")
            self.assertEqual(log.read_bytes(), b"aaaa\nbbbb\ncccc\n")
            fsio.trim_log(log, 1, ".x-")          # the seek lands mid-row
            self.assertEqual(log.read_bytes(), b"cccc\n")
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_append_makes_its_directory(self):
        import tempfile
        import fsio
        with tempfile.TemporaryDirectory() as t:
            log = Path(t) / "no" / "dir" / "l"
            fsio.append_line(log, "x\n")
            self.assertEqual(log.read_text(), "x\n")

    def test_a_stale_path_stat_never_empties_the_log(self):
        import tempfile
        from unittest import mock
        import fsio
        with tempfile.TemporaryDirectory() as t:
            log = Path(t) / "l"
            log.write_bytes(b"aaaa\nbbbb\n")
            real = Path.stat

            def stale(self, *a, **k):     # a size from before a rival trim renamed the log
                return mock.Mock(st_size=10_000) if self == log else real(self, *a, **k)
            with mock.patch.object(Path, "stat", stale):
                fsio.trim_log(log, 100, ".x-")
            self.assertEqual(log.read_bytes(), b"aaaa\nbbbb\n")


class TriggerBehaviour(unittest.TestCase):
    def test_behaviour(self):
        with fixture_env():
            _suite()


if __name__ == "__main__":
    unittest.main()
