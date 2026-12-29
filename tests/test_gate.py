"""gate: what a write adds, how the decision scores it against the store, and the 2e
question gate, which reads the archive only once the question is known to be unasked."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.harness import DOCS, StoreCase, fixture_env

import claims
import corpus
import gate
import ledger
import manifest

NOVEL = ("Cold-soaked turbines need a longer motoring cycle before light-off on the "
         "northern routes, because the oil viscosity at the scavenge pump stalls the "
         "starter below minus thirty. ")
UNASKED = {"_host": "mcp", "_asked": False}
ASKED = {"_host": "mcp", "_asked": True}


# `hook_decision` returns (message, blocking); most cases below assert on the message, and
# the blocking branch has its own case.
def hd(*a, **k):
    return gate.hook_decision(*a, **k)[0]


PRIOR = "The hangar rate structure is quote-gated on this airframe entirely.\n"
NOVEL_RESERVE = ("Turbine hot-section inspections fall due on calendar time as well as hours, "
                 "and an owner flying below the annual utilisation assumption pays the "
                 "reserve twice over the life of the engine program regardless. " * 2)
RESTATED = ("The default execution path is the dossier pipeline run interactively "
            "for every one of these. " * 4)
HELD = ("The incubator is holding the observation that autonomous cycles skip "
        "reconsolidation whenever the surface is already large. ")
STEM = "Promotion target if this holds across further instances: "
BODY = HELD + STEM + "Ramp availability shifts seasonally with transient traffic volumes. "


class ArchiveReads(unittest.TestCase):
    def setUp(self):
        env = fixture_env()
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / manifest.MANIFEST).write_text(json.dumps({"index_files": [], "ledger_surfaces": []}))
        (self.root / "facts.md").write_text("Silhouette glyphs scale by wingspan across the comparison cards.\n")
        self.reads = 0
        real = corpus.archived_claims

        def counted(root):
            self.reads += 1
            return real(root)
        patch = mock.patch.object(corpus, "archived_claims", counted)
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_write_reads_the_archive_once(self):
        d = gate.evaluate_write(str(self.root / "new.md"), {"content": NOVEL * 2}, payload=UNASKED)
        self.assertTrue(d.blocking and d.checked == "store", d)
        self.assertEqual(self.reads, 1)

    def test_an_asked_session_never_reads_it_for_the_2e_gate(self):
        msg = gate.memfind_gate(ASKED, "new.md", {}, NOVEL * 2, "", self.root)
        self.assertIsNone(msg)
        self.assertEqual(self.reads, 0)

    def test_a_short_write_reads_nothing(self):
        d = gate.evaluate_write(str(self.root / "new.md"), {"content": NOVEL[:120]}, payload=UNASKED)
        self.assertEqual((d.message, d.blocking, self.reads), (None, False, 0))


class Decisions(unittest.TestCase):
    def setUp(self):
        env = fixture_env()
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / manifest.MANIFEST).write_text(json.dumps({"index_files": [], "ledger_surfaces": []}))

    def test_a_check_that_raises_lets_the_write_through(self):
        d = gate.evaluate_write(str(self.root / "a\0b.md"), {"content": NOVEL * 2}, payload=UNASKED)
        self.assertEqual(d, gate.Decision(None, False, "error"))

    def test_an_autonomous_write_is_never_asked_the_question(self):
        d = gate.evaluate_write(str(self.root / "new.md"), {"content": NOVEL * 2}, autonomous=True,
                                payload=UNASKED)
        self.assertEqual((d.message, d.blocking), (None, False))

    def test_an_edit_in_a_subdirectory_never_stands_in_for_a_root_file_of_its_name(self):
        (self.root / "MEMORY.md").write_text(NOVEL * 2)
        sub = self.root / "sub"
        sub.mkdir()
        (sub / "MEMORY.md").write_text("A line about the hangar door schedule, kept short.\n")
        d = gate.evaluate_write(str(sub / "MEMORY.md"), {"old_string": "A line about the hangar door",
                                                         "new_string": NOVEL * 3}, payload=ASKED)
        self.assertTrue(d.message and "MEMORY.md" in d.message, d)

    def test_an_append_is_checked_against_the_ledger_header(self):
        hist = self.root / "HISTORY-Proj-Sessions.csv"
        hist.write_text("date,title,summary,area,repo,commit_hash,issue,pr\n2026-09-20,Ok,Fine.,api,x,5ab427a,,\n")
        good = gate.evaluate_write(str(hist), {"content": "2026-09-21,Two,Fine.,api,x,6bc5380,,\n"}, append=True)
        self.assertEqual((good.blocking, good.checked), (False, "ledger"), good)
        bad = gate.evaluate_write(str(hist), {"content": "not-a-date,Two,Fine.,api,x,6bc5380,,\n"}, append=True)
        self.assertTrue(bad.blocking and "date" in bad.message, bad)


class AddedText(unittest.TestCase):
    def test_only_added_material_is_scored(self):
        big = "x" * 900
        assert gate.added_text({}, big, "") == big                                     # new or empty file
        assert gate.added_text({"old_string": "y" * 800}, big, "y" * 800) is None       # in-place rewrite
        assert gate.added_text({"old_string": "y" * 20}, big, "z") == big               # inserted block
        # an Edit that inserts BETWEEN two anchor lines: both anchors must be subtracted
        anchored = gate.added_text({"old_string": "TOP LINE\nBOTTOM LINE"},
                              "TOP LINE\n" + big + "\nBOTTOM LINE", "z")
        assert "TOP LINE" not in anchored and "BOTTOM LINE" not in anchored, anchored
        # a whole-file Write: an append LEAVES THE OLD BODY INTACT, a reconsolidation
        # does not. This is the dominant append shape at session close.
        prior = "The hangar rate structure is quote-gated on this airframe entirely.\n"
        assert gate.added_text({}, prior + big, prior).strip() == big                   # appended
        assert gate.added_text({}, "wholly rewritten body " + big, prior) is None       # reconsolidated


class HookDecision(unittest.TestCase):
    def setUp(self):
        self.ctx = (DOCS, PRIOR, NOVEL_RESERVE, RESTATED, dict(DOCS, t=PRIOR), HELD, STEM, BODY)

    def test_an_append_is_scored_by_its_delta(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # ★ THE HARD CASE, and the reason the containment test alone is not the fix:
        # the prior body is IN the text and is already in the corpus, so scoring the
        # whole text self-matches at 1.00 and names the file being written on every
        # append. Only the delta may reach the scorer.
        assert hd("t", {}, prior + novel, prior, lambda: docs3) is None, \
            "an append whose DELTA is novel must not fire on its own prior body"
        assert hd("t", {}, prior + restated, prior, lambda: docs3), \
            "an append whose delta restates another file MUST fire"
        assert hd("MEMORY.md", {}, prior + restated, prior, lambda: docs3) is None
        assert hd("CHECKPOINTS.md", {}, prior + restated, prior, lambda: docs3) is None

    def test_a_rewrite_is_not_scored_against_what_it_retires(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # ★ THE SECOND HARD CASE: an in-place rewrite that EXTENDS what it replaces.
        # A markdown paragraph is one physical line, so the extended paragraph is
        # never byte-identical and survives `added_text`'s anchor subtraction; the
        # replaced span must therefore leave the corpus before scoring.
        # `marked` lives ONLY in doc `t`, so any hit on it is the file matching
        # itself; a retiring sentence another doc also asserts would be a true
        # positive and prove nothing. ⚠ It carries MARKDOWN deliberately, because the
        # corpus holds stripped bodies and this case fails without the strip.
        marked = "The `hangar` rate structure is **quote-gated** on this airframe entirely.\n"
        docs_md = dict(docs, t=claims.strip(marked))
        assert hd("t", {"old_string": marked}, marked + novel, marked,
                             lambda: docs_md) is None, \
            "a rewrite must not be scored against the passage it is retiring"
        # and the guard must still bite: the same rewrite restating ANOTHER file fires.
        # `restated * 2` because an Edit must also clear the 400-character delta gate
        # in `added_text`; a single `restated` sits just under it and would pass this
        # assertion for the wrong reason.
        assert hd("t", {"old_string": prior}, prior + restated * 2, prior,
                             lambda: docs3), \
            "a rewrite whose new material restates another file MUST still fire"

    def test_a_holding_space_scores_itself(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # a holding space is scored against ITSELF: a repeated entry fires, and an entry
        # restating a fact that lives elsewhere in the corpus does not, because turning
        # over something already known is the surface's job.
        assert hd("SHORT_TERM.md", {}, body + held * 2, body,
                             lambda: docs3), "a repeated entry in a holding space must fire"
        assert hd("SHORT_TERM.md", {}, body + restated, body,
                             lambda: docs3) is None, "a holding space must not score against the corpus"
        # the file's own furniture must not fire: a stem shared by three entries says
        # nothing about whether a fourth entry is new.
        assert hd("SHORT_TERM.md", {}, body + stem * 3 + stem + novel, body + stem * 3,
                             lambda: docs3) is None, "a shared stem is not a duplicate entry"

    def test_a_dated_series_is_chronology(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # a dated measurement series is chronology, not repetition: the same sentence
        # carrying a later date and a different figure must be allowed to land, while
        # the undated twin of the same sentence must still fire.
        # ⚠ Each reading must clear the floor (`gate.MIN_ADDED`) in `hook_decision` on its
        # own, or both assertions below pass for the wrong reason: a short `added`
        # never reaches the scorer, so the carve-out would look correct untested.
        tail = ("bytes on this reading of the ledger growth series, measured against the "
                "previous reading and recorded here so the trend stays visible.\n")
        r1 = ("Measurement update, 2026-08-13 (conscious cycle 312): the checkpoints ledger "
              "reached 300232 " + tail)
        r2 = ("Measurement update, 2026-08-16 (weekly-synthesis cycle 10): the checkpoints ledger "
              "reached 341539 " + tail)
        assert len(r1) > 200 and len(r2) > 200, "readings must clear the hook's length floor"
        assert gate.dated_series_pair(r1, r2) and not gate.dated_series_pair(r1, r1)
        assert hd("OPEN_QUESTIONS.md", {}, body + r1 + r2, body + r1,
                             lambda: docs3) is None, "a later reading in a dated series must not fire"
        undated = r2.replace("2026-08-16", "").replace("341539", "300232")
        assert hd("OPEN_QUESTIONS.md", {}, body + r1 + undated, body + r1,
                             lambda: docs3), "an undated restatement is still a duplicate entry"

    def test_archived_text_is_a_move(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # ★ PROVENANCE: text already filed under archive/ is a MOVE, not a fork, and
        # must not be scored against the source it is moving away from. `moved` lives
        # in doc `t` and is being written into a new file while the source is still
        # live, which is exactly the ordering 4 prescribes and the shape that
        # blocked four legitimate operations before this subtraction existed.
        moved = ("The conscious cycle runs at 09:00 Pacific on the Opus model under a "
                 "three dollar ceiling, and the four subconscious cycles follow it at "
                 "three-hourly intervals on Sonnet. " * 3)
        docs_mv = dict(docs, t=moved)
        assert hd("new.md", {}, moved, "", lambda: docs_mv) is not None, \
            "control: without provenance the relocation fires against its own source"
        arch = [ts for _, ts in claims.claims(claims.strip(moved))]
        assert hd("new.md", {}, moved, "", lambda: docs_mv, lambda: arch) is None, \
            "a relocation of ARCHIVED text must not fire against its still-live source"
        # ⚠ the archive is read STRIPPED: a filed copy carrying markdown furniture
        # must still match, or the patch no-ops silently while looking like it works.
        arch_md = [ts for _, ts in claims.claims(claims.strip(  # noqa: B005 (Locket's claims.strip, not str.strip)
            "The **conscious cycle** runs at `09:00` Pacific on the [[opus]] model under a "
            "three dollar ceiling, and the four subconscious cycles follow it at "
            "three-hourly intervals on Sonnet.\n"))]
        assert hd("new.md", {}, moved, "", lambda: docs_mv, lambda: arch_md) is None, \
            "archived text carrying markdown must still subtract"
        # ★ and the guard must not over-subtract: a move carrying one NEW claim that
        # restates another file still fires on that claim alone.
        assert hd("new.md", {}, moved + restated * 2, "", lambda: docs3, lambda: arch), \
            "a mixed write must still fire on the material that is not archived"
        # an unarchived duplicate is untouched by provenance
        assert hd("t", {}, prior + restated, prior, lambda: docs3, lambda: arch), \
            "provenance must not excuse a duplicate that was never archived"

    def test_dates_on_a_durable_surface(self):
        # ★ a dated history clause on a durable surface fires on the shape alone, warns
        # supervised, blocks a cycle, and never fires on a holding space or a ledger.
        stack = ("Some durable entry about hangar rates and the quote-gated structure of them.\n"
                 "⚠ UPDATE (2026-08-08): the endpoint moved to the API repo and the rates changed.\n") * 2
        _m, _b = gate.hook_decision("entry.md", {}, stack, "", lambda: {})
        assert _m and "dated history clause" in _m and _b is False, _m
        _m, _b = gate.hook_decision("entry.md", {}, stack, "", lambda: {}, autonomous=True)
        assert _m and _b is True, "a cycle stacking a dated clause is blocked"
        scoped = ("Rebrand SHIPPED (v1.1.3), superseding the prior contractor iteration entirely.\n"
                  "It moved into the API repo on 2026-08-02 and is no longer at the workspace root.\n") * 2
        _m, _b = gate.hook_decision("entry.md", {}, scoped, "", lambda: {})
        assert _m and "dated history clause" not in _m and "writes a date" in _m and _b is False, \
            f"a scoped date is not a history clause, and is still asked about: {_m}"
        _m, _b = gate.hook_decision("PROMOTIONS.md", {}, stack, "", lambda: {})
        assert not (_m and "dated history clause" in _m), "a holding space takes its dated transition"
        _m, _b = gate.hook_decision("HARNESS.md", {}, stack, "", lambda: {})
        assert _m is None, "a ledger is never checked"
        # ★ any other date on a durable surface is asked about: warns supervised, never blocks a
        # cycle, skips a dated heading, and is silent on a holding space or a ledger.
        attributed = ("The trim keeps only rules that generalize to any store (Peer ruling 2026-09-20).\n"
                      "Its apparatus clauses move to a Prime-only rule and the file ships to the Partial.\n") * 2
        _m, _b = gate.hook_decision("entry.md", {}, attributed, "", lambda: {})
        assert _m and "writes a date" in _m and _b is False, _m
        _m, _b = gate.hook_decision("entry.md", {}, attributed, "", lambda: {}, autonomous=True)
        assert _m and "writes a date" in _m and _b is False, "a bare date never blocks a cycle"
        headed = ("## Session 33, 2026-09-20\n"
                  "The build passes and the widget target is unchanged since the convention audit.\n") * 2
        _m, _b = gate.hook_decision("entry.md", {}, headed, "", lambda: {})
        assert _m is None, f"a dated heading is convention: {_m}"
        _m, _b = gate.hook_decision("PROMOTIONS.md", {}, attributed, "", lambda: {})
        assert not (_m and "writes a date" in _m), "a holding space dates its transitions"
        _m, _b = gate.hook_decision("HARNESS.md", {}, attributed, "", lambda: {})
        assert _m is None, "a ledger is never checked for dates"

    def test_supervised_warns_and_a_cycle_blocks(self):
        docs, prior, novel, restated, docs3, held, stem, body = self.ctx
        # ★ the supervised/autonomous branch: same finding, different force. A cycle
        # cannot read a warning, so its guard stays hard; a session can, so it warns.
        _m, blocking = gate.hook_decision("t", {}, prior + restated, prior, lambda: docs3)
        assert _m and blocking is False, "a supervised nudge must warn, not block"
        _m, blocking = gate.hook_decision("t", {}, prior + restated, prior, lambda: docs3,
                                     autonomous=True)
        assert _m and blocking is True, "an autonomous nudge must still block"
        assert "about to be written" in _m and "landed" not in _m, _m
        _m, _b = gate.hook_decision("t", {}, prior + restated, prior, lambda: docs3)
        assert _m.startswith(ledger.LEAD_WARNING), "the warn channel must not claim the write was stopped"
        # ⚠ `main` re-leads a warning into the blocking form when the 2e gate refuses
        # the same write. That swap is a literal replace, so it silently no-ops if the
        # two leads ever drift; this is the assertion that keeps them in step.
        assert _m.replace(ledger.LEAD_WARNING, ledger.LEAD_BLOCKING, 1).startswith(ledger.LEAD_BLOCKING), \
            "the blocking re-lead must actually match what the warn channel emits"


class QuestionGate(StoreCase):
    def test_the_question_gate(self):
        novel, COUNCIL = NOVEL_RESERVE, self.council
        # --- the §2e question gate -------------------------------------------------
        # Driveable without ollama: an unreachable embedder degrades the message and
        # never changes the decision, which is the property that lets it block at all.
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        (d / "asked.jsonl").write_bytes(
            b'{"message":{"content":[{"type":"tool_use","name":"Bash",'
            b'"input":{"command":"python3 ~/.claude/scripts/memfind.py \\"x\\" council"}}]}}\n')
        (d / "discussed.jsonl").write_bytes(
            b'{"message":{"content":[{"type":"text","text":"memfind.py ranks candidate owners"}]}}\n')
        assert gate.memfind_asked(str(d / "asked.jsonl")), "a Bash invocation must count as asked"
        assert not gate.memfind_asked(str(d / "discussed.jsonl")), \
            "prose naming the script must NOT count; a session doing memory work names it constantly"
        assert gate.memfind_asked(str(d / "absent.jsonl")), "an unreadable transcript must not block"
        assert gate.memfind_asked(None)

        # ★ POSITION, not presence. Every string below contains the script name; only
        # the first group runs it. The `printf` case is the one that was live: it wrote
        # a test fixture containing the name and discharged a whole session's gate.
        for cmd in ('python3 ~/.claude/scripts/memfind.py "q" council',
                    '~/.claude/scripts/memfind.py "q"',
                    'locket find "q" council',
                    'python3 ~/.claude/scripts/locket.py find "q"',
                    'cd /tmp && locket find "q" | head',
                    'cd /tmp && python3 scripts/memfind.py "q" memory',
                    'python3 -X faulthandler memfind.py "q"',
                    'PYTHONPATH=. python3 memfind.py "q"',
                    'memfind.py "q" | head -20'):
            assert gate.runs_memfind(cmd), cmd
        for cmd in ('grep -n memfind.py scripts/*.py',
                    'locket index council',
                    'locket audit',
                    'echo "locket find q"',
                    'python3 ~/.claude/scripts/locket.py --index notes',
                    'cat ~/.claude/scripts/memfind.py',
                    'ls -l memfind.py',
                    'sed -n "1,40p" memfind.py',
                    'wc -l memfind.py memscan.py',
                    'printf \'{"command":"python3 memfind.py x"}\' > fixture.jsonl',
                    'echo "run memfind.py next"',
                    '\'~/.claude/scripts/memfind.py "q"\',',
                    'python3 - <<\'PY\'\npython3 scripts/memfind.py "q" x\nPY',
                    'python3 -c "import re; print(\'memfind.py\')"'):
            assert not gate.runs_memfind(cmd), cmd

        (d / "mentioned.jsonl").write_bytes(
            b'{"message":{"content":[{"type":"tool_use","name":"Bash","input":'
            b'{"command":"grep -n memfind.py ~/.claude/scripts/memscan.py"}}]}}\n')
        assert not gate.memfind_asked(str(d / "mentioned.jsonl")), \
            "a Bash command that only NAMES the script must not discharge the gate"

        # ⚠ fail-open on an unrecognised schema. A false negative here cannot be
        # cleared by asking, because Write and Edit carry no MEMWRITE-OK equivalent,
        # so a transcript shape this function cannot read must never block.
        (d / "future-schema.jsonl").write_bytes(
            b'{"envelope":{"parts":[{"tool":"Bash","args":'
            b'{"cmd":"python3 memfind.py q"}}]}}\n')
        assert gate.memfind_asked(str(d / "future-schema.jsonl")), \
            "a marker this parser cannot structure must fail open, not block"

        unasked = {"transcript_path": str(d / "discussed.jsonl")}
        root = COUNCIL
        assert gate.memfind_gate(unasked, "t.md", {}, novel * 3, "", root), \
            "net-new material with the question unasked must fire"
        assert gate.memfind_gate({"transcript_path": str(d / "asked.jsonl")}, "t.md", {}, novel * 3, "",
                            root) is None, "asking the question once must silence the gate"
        for exempt in ("CHECKPOINTS.md", "SHORT_TERM.md"):
            assert gate.memfind_gate(unasked, exempt, {}, novel * 3, "", root) is None, exempt
        assert gate.memfind_gate(unasked, "MEMORY.md", {}, novel * 3, "", root), \
            "an index file is exempt from the lexical nudge, never from the question"
        assert gate.memfind_gate(unasked, "t.md", {}, novel, novel, root) is None, \
            "a reconsolidation adds nothing and must not fire"
        with mock.patch.dict(os.environ, CLAUDE_AUTONOMOUS="1"):
            assert gate.memfind_gate(unasked, "t.md", {}, novel * 3, "", root) is None, \
                "a cycle cannot act on a nudge and must never be blocked by one"
        shutil.rmtree(d, ignore_errors=True)


class SubagentSearch(unittest.TestCase):
    """A subagent's hook carries the parent's `transcript_path`, so the gate reads the
    subagent's own transcript too. That second read may only add a search it can see."""
    RUN = ('{"message":{"content":[{"type":"tool_use","name":"Bash",'
           '"input":{"command":"locket find \\"x\\" council"}}]}}\n')
    TALK = '{"message":{"content":[{"type":"text","text":"locket find ranks owners"}]}}\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name) / "sess.jsonl"
        self.parent.write_text(self.TALK)
        self.agents = self.parent.with_suffix("") / "subagents"
        self.agents.mkdir(parents=True)

    def asked(self, agent_id, own=None):
        if own is not None:
            (self.agents / f"agent-{agent_id}.jsonl").write_text(own)
        return gate.session_asked({"transcript_path": str(self.parent), "agent_id": agent_id})

    def test_its_own_search_counts(self):
        self.assertTrue(self.asked("a1", self.RUN))

    def test_a_workflow_agents_own_search_counts(self):
        nested = self.agents / "workflows" / "wf_1"
        nested.mkdir(parents=True)
        (nested / "agent-w1.jsonl").write_text(self.RUN)
        self.assertTrue(self.asked("w1"))

    def test_the_parents_search_still_counts(self):
        self.parent.write_text(self.RUN)
        self.assertTrue(self.asked("a1", self.TALK))
        self.assertTrue(self.asked("nofile"))

    def test_naming_the_search_does_not_count(self):
        self.assertFalse(self.asked("a1", self.TALK))

    def test_another_agents_search_does_not_count(self):
        self.asked("a1", self.RUN)
        self.assertFalse(self.asked("b2", self.TALK))

    def test_an_absent_file_is_no_evidence(self):
        self.assertFalse(self.asked("nofile"))

    def test_an_unreadable_file_is_no_evidence(self):
        (self.agents / "agent-d1.jsonl").mkdir()        # opens as OSError, whoever runs the tests
        self.assertFalse(self.asked("d1"))

    def test_a_fifo_is_never_opened(self):
        os.mkfifo(self.agents / "agent-f1.jsonl")
        with mock.patch.object(gate, "_runs_in", return_value=False) as read:   # a real read would hang the suite
            self.assertFalse(self.asked("f1"))
        read.assert_called_once_with(str(self.parent))

    def test_a_linked_transcript_counts(self):
        real = self.parent.parent / "elsewhere.jsonl"
        real.write_text(self.RUN)
        (self.agents / "agent-l1.jsonl").symlink_to(real)
        self.assertTrue(self.asked("l1"))

    def test_nothing_raised_here_passes_the_write(self):
        self.assertFalse(self.asked("deep", '{"locket":' + "[" * 200_000 + "\n"))
        for bad in ("a\0b", "a\ud800"):
            self.assertFalse(self.asked(bad), repr(bad))

    def test_an_unknown_shape_is_no_evidence(self):
        for own in ('{"envelope":{"args":{"cmd":"locket find q"}}}\n', '["locket find q"]\n',
                    '{"message":"locket find q"}\n', "locket find q\n",
                    '{"message":{"content":[{"name":"Bash","input":"locket find q"}]}}\n'):
            self.assertFalse(self.asked("a1", own), own)

    def test_an_odd_line_in_the_parent_never_refuses(self):
        # Write and Edit cannot clear a wrong refusal, and the hook passes a check that raises
        for odd in ('["locket"]', '{"message":"locket"}', '{"message":{"content":[{"name":"Bash","input":"locket"}]}}'):
            self.parent.write_text(odd + "\n" + self.TALK)
            try:
                asked = self.asked("a1", self.TALK)
            except AttributeError:
                asked = True
            self.assertTrue(asked, odd)

    def test_the_main_sessions_transcript_is_read_once(self):
        with mock.patch.object(gate, "_runs_in", wraps=gate._runs_in) as read:
            self.assertFalse(gate.session_asked({"transcript_path": str(self.parent)}))
        read.assert_called_once_with(str(self.parent))


class ProjectNames(unittest.TestCase):
    """A new .md or .csv file in a project root takes a prefix from manifest.PROJECT_FILES
    or an exemption; anything else in a project root is refused, and nothing outside one."""

    def setUp(self):
        env = fixture_env()
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "PROMPT-Demo-Session-Summary.md").write_text("Where the demo stands.\n")
        (self.root / "notes-old.md").write_text("An existing file.\n")

    def write(self, name, root=None, **ti):
        return gate.evaluate_write(str((root or self.root) / name), ti or {"content": "x\n"},
                                   payload=ASKED)

    def test_refuses_an_invented_prefix(self):
        for name in ("FOO-x.md", "PREREG-plan.md", "B2-notes.md", "READMEFOO.md",
                     "INVENTORY-nodes.md", "LICENSEE.md", "data.csv", "MEMORY.md.csv",
                     "CLAUDE.md.md"):
            d = self.write(name)
            self.assertTrue(d.blocking, name)
            self.assertEqual(d.checked, "refused", name)
            self.assertIn("SPEC-", d.message)

    def test_refuses_every_creating_write(self):
        for ti, append in (({"content": "x\n"}, True), ({"old_string": "", "new_string": "x"}, False)):
            d = gate.evaluate_write(str(self.root / "FOO-x.md"), ti, append=append, payload=ASKED)
            self.assertTrue(d.blocking, ti)

    def test_reads_a_relative_path_against_the_session_cwd(self):
        d = gate.evaluate_write("FOO-x.md", {"content": "x\n"}, payload=dict(ASKED, cwd=str(self.root)))
        self.assertTrue(d.blocking)

    def test_judges_a_link_by_where_it_lands(self):
        plain = Path(tempfile.mkdtemp())                    # a link outside any project root
        self.addCleanup(shutil.rmtree, plain, True)
        (plain / "notes.md").symlink_to(self.root / "FOO-x.md")   # creating it lands in the root
        d = self.write("notes.md", plain)
        self.assertTrue(d.blocking)
        self.assertEqual(d.checked, "refused")

    def test_passes_a_table_prefix_or_an_exemption(self):
        for name in ("SPEC-x.md", "AUDIT-y.md", "RULINGS-Demo.csv", "README.md", "readme.md",
                     "README-dev.md", "LICENSE.md", "INSTALL-x.md", "MEMORY.md", "CLAUDE.md",
                     "SECURITY.md", "CODE_OF_CONDUCT.md"):
            self.assertNotIn(self.write(name).checked, ("refused", "error"), name)

    def test_passes_what_is_not_a_new_root_file(self):
        sub = self.root / "docs"
        sub.mkdir()
        plain = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, plain, True)
        cases = [("notes-old.md", None, {"content": "x\n"}),             # exists already
                 ("notes.txt", None, {"content": "x\n"}),                # neither .md nor .csv
                 ("notes.md", sub, {"content": "x\n"}),                  # a subfolder
                 ("notes.md", plain, {"content": "x\n"}),                # no summary: no project root
                 ("notes-old.md", None, {"old_string": "A", "new_string": "B"})]  # an Edit
        for name, root, ti in cases:
            self.assertNotIn(self.write(name, root, **ti).checked, ("refused", "error"), (name, root, ti))


class InstallFiles(unittest.TestCase):
    """A packaged install refuses writes into its own files, through a link too; a source
    checkout does not."""

    def test_refuses_only_when_packaged(self):
        import install
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, True)
        pkg = tmp / "libexec"                              # an install: no pyproject.toml above
        (pkg / "skills" / "project-dev").mkdir(parents=True)
        (tmp / "skill").symlink_to(pkg / "skills" / "project-dev")
        target = str(tmp / "skill" / "SKILL.md")
        with mock.patch.object(install, "HERE", pkg), mock.patch.object(install, "PACKAGED", True):
            d = gate.evaluate_write(target, {"old_string": "a", "new_string": "b"}, payload=ASKED)
            self.assertTrue(d.blocking)
            self.assertIn("src/locket/skills/", d.message)
            (tmp / "pyproject.toml").touch()                    # a source checkout: editable
            (pkg / "src").mkdir()
            with mock.patch.object(install, "HERE", pkg / "src"):
                self.assertFalse(install.in_install(str(pkg / "src" / "gate.py")))
        with mock.patch.object(install, "HERE", pkg), mock.patch.object(install, "PACKAGED", False):
            self.assertFalse(install.in_install(str(pkg / "skills" / "project-dev" / "SKILL.md")))


if __name__ == "__main__":
    unittest.main()
