"""Record schemas: the manifest key and its validation, `conformance` by rule class, the
write gate's record branch (Edit, Write, Codex patch, posture, the phase-tick nudge),
the nest rules, and `locket conform`. Every case runs on a fixture store and schema,
never the live manifest."""
import contextlib
import io
import json
import os

from tests.harness import StoreCase

import adapters
import gate
import manifest
import records
from commands import hygiene

PHASE_LINE = r"- \[[ x]\] \d+\. .+ \| done when: .+"
OPS = {"pattern": "ops/*.md", "schema": {
    "frontmatter": {"keys": {"title": "string", "status": "enum:[active, paused: *]", "opened": "date",
                             "orchestrator": "string", "home": "string", "next": "string", "parent": "op-ref"},
                    "required": ["title", "status", "opened", "orchestrator", "home", "next"]},
    "headings": ["^## Phases$", "^## Blocking$"],
    "sections": [
        {"at": "^## Phases$", "line": [PHASE_LINE], "entries": "bottom", "removal": "in-place"},
        {"at": "^## Blocking$", "line": [r"- \[[ x]\] B\d+\. .+ \| blocks: .+"], "entries": "bottom"}],
    "legacy": ["ops/old.md"],
    "nest": {"key": "parent"}}}
LOG = {"pattern": "LOG.md", "schema": {
    "headings": ["^## Graduations log"],
    "sections": [
        {"at": "^## Graduations log", "line": [r"- \*\*.+", r"\*.+\*", "---"], "entries": "bottom",
         "removal": "forbidden"},
        {"heading": r"## (Cycle \d+ .+|20\d\d-W\d\d .+)", "entry-unit": "heading",
         "entries": "after ^## Graduations log", "removal": "forbidden",
         "fold": {"tier": "ledger-fold", "below": "^## Graduations log"}}]}}


def op(phases, parent=None, blocking=""):
    fm = ("---\ntitle: Example\nstatus: active\nopened: 2026-12-14\norchestrator: council\n"
          "home: /tmp/x\nnext: phase 2\n" + (f"parent: {parent}\n" if parent else "") + "---\n")
    return fm + "\n## Phases\n\n" + "".join(p + "\n" for p in phases) + "\n## Blocking\n\n" + blocking


PHASES = ["- [x] 1. Draft | done when: the draft exists",
          "- [ ] 2. Build it | done when: tests pass",
          "- [ ] 3. Ship it, Load [[software-dev]] first | done when: tagged"]

LOG_TEXT = ("# Log\n\n*Header.*\n\n## Graduations log\n\n*Audit trail.*\n\n- **One** graduated.\n\n---\n\n"
            "## Cycle 12 (2026-12-14)\n\nBody twelve.\n\n## Cycle 11 (2026-12-13)\n\nBody eleven.\n\n"
            "## 2026-W49 (2026-11-30 to 2026-12-06) summary\n\nFolded.\n")


class Records(StoreCase):
    COUNCIL = False

    def setUp(self):
        super().setUp()
        self.store = (self.tmp / "store").resolve()
        (self.store / "ops").mkdir(parents=True)
        (self.store / "skills" / "software-dev").mkdir(parents=True)
        (self.store / "skills" / "software-dev" / "SKILL.md").write_text("# software-dev\n")
        self.write_manifest()
        self.op = self.store / "ops" / "work.md"
        self.op.write_text(op(PHASES))
        self.log = self.store / "LOG.md"
        self.log.write_text(LOG_TEXT)

    def write_manifest(self, schemas=(OPS, LOG), **extra):
        # ops/ sits outside the corpus and LOG.md is a ledger surface, as on the live store
        (self.store / manifest.MANIFEST).write_text(json.dumps({
            "excluded_dirs": ["ops", "skills"], "ledger_surfaces": ["LOG.md"],
            "record_schemas": list(schemas), **extra}))
        import corpora
        corpora.clear_settings()

    def gate(self, path, ti, autonomous=False):
        return gate.evaluate_write(str(path), ti, autonomous=autonomous, payload={"_host": "mcp", "_asked": True})

    def edit(self, old, new, path=None, **kw):
        return self.gate(path or self.op, {"old_string": old, "new_string": new}, **kw)

    # ------------------------------------------------------------ manifest key

    def test_the_manifest_key_validates(self):
        assert manifest.validate_manifest(self.store) == [], manifest.validate_manifest(self.store)
        assert "record_schemas" in manifest.MANIFEST_SCHEMA["properties"]
        bad = json.loads(json.dumps(OPS))
        bad["schema"]["sections"][0]["line"] = ["- [x"]
        bad["schema"]["sections"][0]["removal"] = "never"
        bad["schema"]["frontmatter"]["keys"]["opened"] = "datetime"
        bad["schema"]["sections"][1]["unit"] = "x"
        self.write_manifest(schemas=(bad, {"pattern": "ops/w*.md", "schema": {}}, {"pattern": "../x", "schema": {}}))
        f = manifest.validate_manifest(self.store)
        for want in ("sections[0].line[0]: regex '- [x' does not compile",
                     "sections[0].removal: 'never' is not one of",
                     "frontmatter.keys.opened: 'datetime' is not one of",
                     "sections[1]: unknown key 'unit'",
                     "record_schemas: ops/work.md matches patterns [0], [1]",
                     "record_schemas[2].pattern: '../x' leaves the store"):
            assert any(want in x for x in f), (want, f)
        (self.store / manifest.MANIFEST).write_text("{not json")
        assert "does not parse" in manifest.validate_manifest(self.store)[0]

    # ------------------------------------------------------------ the rule classes

    def test_row_local_rules_block_in_both_modes(self):
        for auto in (False, True):
            d = self.edit(PHASES[2], PHASES[2] + "\n- [ ] 4. no done-when here", autonomous=auto)
            assert d.blocking and d.checked == "record" and "[row]" in d.message, d
        d = self.edit("opened: 2026-12-14", "opened: 2026-13-40")
        assert d.blocking and "frontmatter opened" in d.message, d
        d = self.edit("status: active", "status: paused")
        assert d.blocking and "status" in d.message, "a bare `paused` lacks its reason"
        assert not self.edit("status: active", "status: paused: waiting on the Peer").blocking
        d = self.edit("next: phase 2", "next: phase 2\nowner: me")
        assert d.blocking and "'owner' is not in the schema" in d.message, d
        d = self.edit(PHASES[2], PHASES[2].replace("software-dev", "no-such-skill"))
        assert d.blocking and "[[no-such-skill]] names no skill" in d.message, d

    def test_position_and_removal_warn_supervised_and_block_autonomous(self):
        top = "- [ ] 4. Jumped the queue | done when: never"
        d = self.edit(PHASES[0], top + "\n" + PHASES[0])
        assert not d.blocking and "[position]" in d.message and "not at the bottom" in d.message, d
        assert self.edit(PHASES[0], top + "\n" + PHASES[0], autonomous=True).blocking
        d = self.edit(PHASES[1] + "\n", "")
        assert not d.blocking and "removes a line" in d.message, d
        assert self.edit(PHASES[1] + "\n", "", autonomous=True).blocking
        assert self.edit(PHASES[2], PHASES[2] + "\n- [ ] 4. Next | done when: x").message is None, \
            "a new phase at the bottom is where it belongs"

    def test_state_rules_judge_the_whole_file_and_only_what_the_change_breaks(self):
        d = self.gate(self.op, {"content": op(PHASES).replace("## Blocking\n", "")})
        assert d.blocking and "[state]" in d.message and "/^## Blocking$/" in d.message, d
        d = self.gate(self.store / "ops" / "new.md", {"content": "## Phases\n\n" + PHASES[0] + "\n"})
        assert d.blocking and "frontmatter key 'title' is required" in d.message, d
        broken = self.store / "ops" / "broken.md"
        broken.write_text(op(PHASES).replace("## Blocking\n", ""))
        d = self.edit(PHASES[1], PHASES[1].replace("[ ]", "[x]"), path=broken)
        assert not d.blocking, "a file already missing a heading still takes an unrelated edit"
        old = self.store / "ops" / "old.md"
        old.write_text("# Old op\n\n- **Status:** active\n\n## Phases\n\n" + PHASES[1] + "\n")
        assert self.gate(old, {"content": "# Old op\n\n- **Status:** paused\n\n## Phases\n\n" + PHASES[1] + "\n"}
                         ).message is None, "a legacy file is exempt from state rules"

    def test_a_mid_line_tick_names_the_next_phase_and_its_skills(self):
        d = self.edit("[ ] 2", "[x] 2")
        assert not d.blocking and d.checked == "record", d
        assert "Phase 2 of work.md is checked. The next phase is 3: Ship it" in d.message, d.message
        assert "[[software-dev]] (skills/software-dev/SKILL.md)" in d.message, d.message
        self.op.write_text(op(PHASES).replace("[ ] 2", "[x] 2"))
        assert "every phase is now checked" in self.edit("[ ] 3", "[x] 3").message

    def test_a_reformatting_write_judges_nothing(self):
        spaced = "\n".join(ln + "  " for ln in op(PHASES).split("\n"))
        d = self.gate(self.op, {"content": spaced})
        assert d.message is None and not d.blocking, d

    def test_an_edit_whose_anchor_is_not_unique_gets_no_verdict(self):
        bad = "| done when: tests pass"
        self.op.write_text(op(PHASES + ["- [ ] 4. Again | done when: tests pass"]))
        d = self.edit(bad, "| tests pass")
        assert d == gate.Decision(None, False, "outside"), "the Edit tool itself refuses a non-unique anchor"
        d = self.gate(self.op, {"old_string": bad, "new_string": "| tests pass", "replace_all": True})
        assert d.blocking and "[row]" in d.message, "replace_all replaces every occurrence, then judges"
        assert self.edit("no such text", "x") == gate.Decision(None, False, "outside")

    def test_a_codex_multi_file_patch_judges_the_record_by_shape(self):
        corpus_file = self.store / "notes.md"
        corpus_file.write_text("A note.\n")
        patch = (f"*** Begin Patch\n*** Update File: {corpus_file}\n@@\n-A note.\n+A changed note.\n"
                 f"*** Update File: {self.op}\n@@\n {PHASES[1]}\n+- [ ] 9 no shape\n*** End Patch")
        pay = adapters.normalise({"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "turn_id": "t",
                                  "cwd": str(self.store), "tool_input": {"command": patch}})
        assert pay["tool_input"]["file_path"] == str(self.op), "the record is picked before a corpus file"
        d = self.gate(self.op, pay["tool_input"])
        assert d.blocking and "fits no section's shape" in d.message, d
        good = patch.replace("+- [ ] 9 no shape", "+- [ ] 9. Fine | done when: x")
        ti = adapters.normalise({"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "turn_id": "t",
                                 "cwd": str(self.store), "tool_input": {"command": good}})["tool_input"]
        assert self.gate(self.op, ti).message is None, "positionless: a line fitting a shape passes, unplaced"

    def test_a_cycle_log_with_entries_after_an_anchor(self):
        entry = "## Cycle 13 (2026-12-15)\n\nBody.\n\n"
        assert self.edit("## Cycle 12", entry + "## Cycle 12", path=self.log).message is None
        d = self.edit("Folded.\n", "Folded.\n\n" + entry, path=self.log)
        assert not d.blocking and "not directly after" in d.message, d
        d = self.edit("## Graduations log", entry + "## Graduations log", path=self.log)
        assert "above its anchor" in d.message, d
        d = self.edit("## Cycle 13", "## Cycle 13", path=self.log)
        d = self.edit("## Cycle 12 (2026-12-14)", "## cycle twelve", path=self.log)
        assert d.blocking and "entry heading off its pattern" in d.message, d
        # removal, and the fold tier's exemption below the anchor and never above it
        folded = LOG_TEXT.replace("## Cycle 11 (2026-12-13)\n\nBody eleven.\n\n", "")
        f = records.conformance(LOG_TEXT, folded, LOG["schema"], self.log, self.store)
        assert f and all(x.cls == records.PLACE for x in f), f
        assert records.conformance(LOG_TEXT, folded, LOG["schema"], self.log, self.store, tier="ledger-fold") == []
        grads = LOG_TEXT.replace("- **One** graduated.\n", "")
        assert records.conformance(LOG_TEXT, grads, LOG["schema"], self.log, self.store, tier="ledger-fold"), \
            "the fold tier never removes from the Graduations log"

    # ------------------------------------------------------------ nest

    def test_nest_rules(self):
        ops = self.store / "ops"
        (ops / "parent.md").write_text(op(["- [ ] 1. Child op `ops/child.md` | done when: phases all checked"]))
        child = ops / "child.md"
        d = self.gate(child, {"content": op(PHASES, parent="parent.md#1")})
        assert not d.blocking and d.message is None, d
        child.write_text(op(PHASES, parent="parent.md#1"))
        d = self.gate(ops / "orphan.md", {"content": op(PHASES, parent="parent.md#1")})
        assert not d.blocking and "does not name orphan.md" in d.message, d
        assert self.gate(ops / "orphan.md", {"content": op(PHASES, parent="parent.md#1")}, autonomous=True).blocking
        d = self.gate(ops / "lost.md", {"content": op(PHASES, parent="nowhere.md#1")})
        assert "resolves to no file" in d.message, d
        # two claimants: the second op to name a child, and a child created under two
        d = self.gate(ops / "rival.md", {"content": op(["- [ ] 1. Also runs child.md | done when: x"])})
        assert "child.md is already claimed by parent.md" in d.message, d
        (ops / "rival.md").write_text(op(["- [ ] 1. Also runs child.md | done when: x"]))
        child.unlink()
        d = self.gate(child, {"content": op(PHASES, parent="parent.md#1")})
        assert "child.md is claimed by 2 ops (parent.md, rival.md)" in d.message, d
        child.write_text(op(PHASES, parent="parent.md#1"))
        (ops / "rival.md").unlink()
        # a loop: a names b, b names a
        (ops / "a.md").write_text(op(["- [ ] 1. Runs b.md | done when: x"], parent="b.md#1"))
        d = self.gate(ops / "b.md", {"content": op(["- [ ] 1. Runs a.md | done when: x"], parent="a.md#1")})
        assert "the nest loops: b.md -> a.md -> b.md" in d.message, d
        # a parent edit that stops naming its child
        d = self.edit("`ops/child.md`", "`ops/other.md`", path=ops / "parent.md")
        assert "child child.md points at phase 1, which no longer names it" in d.message, d

    def test_nest_depth(self):
        ops = self.store / "ops"
        for n in range(10):
            ph = [f"- [ ] 1. Runs n{n + 1}.md | done when: x"]
            (ops / f"n{n}.md").write_text(op(ph, parent=f"n{n - 1}.md#1" if n else None))
        f = records.nest_rules(records.Doc((ops / "n9.md").read_text()), OPS["schema"], ops / "n9.md", self.store)
        assert any("deeper than 8 levels" in x.text for x in f), f

    # ------------------------------------------------------------ the CLI

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = hygiene._conform(list(args))
        return rc, out.getvalue()

    def test_conform_cli(self):
        rc, out = self.run_cli("--show", str(self.op))
        assert rc == 0 and "governed by 'ops/*.md'" in out and "status         enum:[active, paused: *], required" in out, out
        snap = self.tmp / "snap"
        (snap / "ops").mkdir(parents=True)
        (snap / "ops" / "work.md").write_text(op(PHASES))
        (snap / "LOG.md").write_text(LOG_TEXT)
        self.op.write_text(op(PHASES + ["no shape at all"]))
        rc, out = self.run_cli("--before", str(snap), str(self.op), str(self.log))
        assert rc == 1 and "ops/work.md  schema 'ops/*.md'  1 finding(s)" in out and "[row] line" in out, out
        gone = self.store / "ops" / "gone.md"
        (snap / "ops" / "gone.md").write_text(op(PHASES))
        rc, out = self.run_cli("--before", str(snap), str(gone))
        assert rc == 1 and "removes a line" in out and "[state]" not in out, \
            "a deleted record is judged against empty text: its removals count, and it has no state to break"
        here = os.getcwd()
        os.chdir(self.store)
        self.addCleanup(os.chdir, here)
        rc, out = self.run_cli("--before", str(snap))
        assert rc == 1 and "ops/gone.md" in out and "ops/work.md" in out and "3 record(s) compared" in out, \
            "with no files named, every governed file and every copy is compared"
        rc, out = self.run_cli(str(self.op))
        assert rc == 0 and "history, 1 line(s) off shape" in out, out
        self.op.write_text(op(PHASES).replace("## Blocking\n", ""))
        rc, out = self.run_cli(str(self.op))
        assert rc == 1 and "[state]" in out, out


if __name__ == "__main__":
    import unittest
    unittest.main()
