"""overlap: one claim across stores, and a holding-space claim a durable file now holds."""
import contextlib
import io
import json
import os
import unittest

from tests.harness import DOCS, StoreCase, shown as _shown

import corpora
import corpus
import manifest
from commands import overlap


class Across(StoreCase):
    def test_across(self):
        fixture, docs = self.tmp, DOCS
        # across: one claim held by two stores pairs exactly once, and a pair inside
        # one store is audit's, not this mode's.
        two = fixture / "two"
        for store, files in (("alpha", {"m.md": docs["a.md"], "n.md": docs["b.md"]}),
                             ("beta", {"o.md": docs["a.md"] + "\nA sentence only beta holds here today."})):
            (two / store).mkdir(parents=True)
            (two / store / manifest.MANIFEST).write_text("{}\n")
            for f, body in files.items():
                (two / store / f).write_text(body)
        _, _, _, cross = overlap.across_pairs({"alpha": two / "alpha", "beta": two / "beta"})
        assert {(a.split("::")[0], b.split("::")[0]) for _, a, b, _, _ in cross} == {("alpha", "beta")}, cross
        # alpha/m holds both of beta/o's shared sentences, alpha/n holds one: three pairs
        assert len(cross) == 3, [(a, b) for _, a, b, _, _ in cross]
        # a sentence propagated to three stores, one file each, is the finding; the
        # same sentence in three files of ONE store is furniture and drops the pair.
        spread = "Carry cost structure in curated prose and never the cost level itself."
        (two / "gamma").mkdir(); (two / "gamma" / manifest.MANIFEST).write_text("{}\n")
        (two / "gamma" / "g.md").write_text(spread)
        (two / "alpha" / "m.md").write_text(docs["a.md"] + "\n" + spread)
        (two / "beta" / "o.md").write_text(docs["a.md"] + "\n" + spread)
        stores3 = {"alpha": two / "alpha", "beta": two / "beta", "gamma": two / "gamma"}
        _, _, _, cross3 = overlap.across_pairs(stores3)
        assert any("gamma::g.md" in (a, b) for _, a, b, _, _ in cross3), "propagated sentence must survive"
        for f in ("q.md", "r.md"):
            (two / "alpha" / f).write_text(spread)
        _, _, _, cross4 = overlap.across_pairs(stores3)
        assert not any("gamma::g.md" in (a, b) for _, a, b, _, _ in cross4), "furniture in one store is filtered"
        # a CSV registered by two manifests is ONE file: it never pairs against
        # itself, and a store's own restatement of a row is that store's audit, not
        # this mode's. A holding-space entry whose claim a second store's durable
        # file now holds is tagged, because `graduated` scores one store only.
        row = "A reference ledger registered by two manifests is scored as one file and never as two."
        shared = two / "shared.csv"
        shared.write_text(f"Ruling,Area\n\"{row}\",locket\n")
        reg = json.dumps({"sources": [{"path": str(shared), "text": "Ruling", "label": "Area"}]})
        (two / "alpha" / manifest.MANIFEST).write_text(reg)
        (two / "beta" / manifest.MANIFEST).write_text(reg)
        (two / "beta" / "o.md").write_text(docs["a.md"] + "\n" + row)
        (two / "alpha" / "SHORT_TERM.md").write_text(docs["a.md"].split("\n")[0])
        corpora.clear_settings()
        union5, _, _, cross5 = overlap.across_pairs(stores3)
        assert "alpha+beta::shared.csv#locket" in union5, sorted(union5)
        assert not any("shared.csv" in a or "shared.csv" in b for _, a, b, _, _ in cross5), \
            "a shared CSV pairs against neither itself nor a holder's own restatement"
        assert any({a, b} == {"alpha::m.md", "beta::o.md"} for _, a, b, _, _ in cross5), "md pairs still fire"
        grad = overlap.graduated_across(cross5, stores3)
        assert [(a, b) for _, a, b, _, _ in grad] == [("alpha::SHORT_TERM.md", "beta::o.md")], grad
        (two / "alpha" / "SHORT_TERM.md").unlink()
        # a manifest directory inside a store is a store of its own: the outer walker
        # leaves its files to it, and a write there resolves to it.
        inner = two / "alpha" / "inner"
        inner.mkdir()
        (inner / manifest.MANIFEST).write_text("{}\n")
        (inner / "p.md").write_text(docs["a.md"])
        assert not [f for f in corpus.md_files(two / "alpha") if "inner" in str(f)], "nested store must not be walked"
        assert corpora._root_of(inner / "p.md") == inner, "a write inside the nested store belongs to it"


class Graduated(StoreCase):
    def test_graduated(self):
        store = self.tmp / "brain"
        store.mkdir()
        (store / "RULES.csv").write_text(
            "Ruling,Area,Date\n"
            '"Serve the estimate bottom-up from priced components and never from an aggregate.",cost,2026-01-01\n'
            '"A rebase fights the watcher, so build the sheet and commit it before rebasing.",dev-loop,2026-01-02\n')
        # --- graduated: a holding-space claim that a durable source now holds -------
        (store / manifest.MANIFEST).write_text(json.dumps({
            "excluded_dirs": ["old"], "index_files": [], "ledger_surfaces": ["LOG.md"],
            "holding_spaces": ["INBOX.md", "QUEUE.md"],
            "sources": [{"path": str(store / "RULES.csv"), "text": "Ruling", "label": "Area"}]}))
        corpora.clear_settings()
        (store / "INBOX.md").write_text(
            "A rebase fights the watcher, so build the sheet and commit it before rebasing.\n"
            "Gate: a third instance where the watcher ordering bites on a freshly built sheet.\n")
        (store / "QUEUE.md").write_text(
            "Gate: a third instance where the watcher ordering bites on a freshly built sheet.\n")
        (store / "LOG.md").write_text(
            "entry one\nGate: a third instance where the watcher ordering bites on a freshly built sheet.\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            n = _shown(overlap.cmd_graduated(store))
        txt = buf.getvalue()
        assert n == 1 and "INBOX.md" in txt and "RULES.csv#dev-loop" in txt, txt
        body = txt.split("\n\n", 1)[1]
        assert "QUEUE.md" not in body, "a holding-to-holding pair is a ledger restating a gate, not a graduation"
        assert "LOG.md" not in body, "a ledger entry quoting a gate is chronology, not a graduation"
        assert "2 holding files (INBOX.md, QUEUE.md) against" in txt, txt
        (store / "INBOX.md").unlink(); (store / "QUEUE.md").unlink()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert _shown(overlap.cmd_graduated(store)) == 0
        assert "none of the configured holding spaces" in buf.getvalue(), \
            "a clean run still says what it was scored against"


class Dupes(StoreCase):
    def test_a_holding_space_below_the_store_root_is_found_by_name(self):
        store = self.tmp / "brain"
        (store / "notes").mkdir(parents=True)
        (store / manifest.MANIFEST).write_text(json.dumps({"holding_spaces": ["INBOX.md"]}))
        corpora.clear_settings()
        entry = "Gate: a third instance where the watcher ordering bites on a freshly built sheet."
        (store / "notes" / "INBOX.md").write_text(f"{entry}\n\n{entry}\n")
        for files in (None, ["INBOX.md"], ["notes/INBOX.md"], [str(store / "notes" / "INBOX.md")]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                n = _shown(overlap.cmd_dupes(store, files=files))
            assert n == 1 and "notes/INBOX.md (1)" in buf.getvalue(), (files, buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert _shown(overlap.cmd_dupes(store, files=["NOPE.md"])) == 0
        assert "no file named NOPE.md" in buf.getvalue(), buf.getvalue()

    def _table_store(self):
        store = self.tmp / "tables"
        store.mkdir()
        (store / manifest.MANIFEST).write_text(json.dumps(
            {"sources": [{"path": "RULINGS.csv", "text": "Ruling", "label": "Area"}]}))
        corpora.clear_settings()
        row = "Grep every consumer of an overlapping field before calling the field dead."
        (store / "RULINGS.csv").write_text(
            f'Ruling,Area\n"{row}",schema\n"{row} Always.",schema\n"Paint the hangar doors on alternate days.",x\n')
        (store / "note.md").write_text("A markdown file so the store has content.\n")
        return store

    def test_a_registered_csv_is_ranked_by_meaning_under_any_spelling_of_its_name(self):
        from unittest import mock
        import rows
        store = self._table_store()
        canned = ([(0.9, "RULINGS.csv#schema", "a", "RULINGS.csv#schema", "b")], None)
        for name in ("RULINGS.csv", "./RULINGS.csv", str(store / "RULINGS.csv")):
            with mock.patch.object(rows, "row_pairs", return_value=canned) as rp:
                rep = overlap.cmd_dupes(store, files=[name], top=7)
            rp.assert_called_once()
            assert rp.call_args.args[1] == "RULINGS.csv" and rp.call_args.kwargs["top"] == 7, name
            assert rep.count == 1 and "by meaning" in rep.lines[0], (name, rep.lines)

    def test_a_csv_and_a_markdown_file_in_one_call_each_take_their_own_path(self):
        from unittest import mock
        import rows
        store = self._table_store()
        entry = "Gate: a third instance where the watcher ordering bites on a freshly built sheet."
        (store / "INBOX.md").write_text(f"{entry}\n\n{entry}\n")
        canned = ([(0.9, "RULINGS.csv#schema", "a", "RULINGS.csv#schema", "b")], None)
        with mock.patch.object(rows, "row_pairs", return_value=canned):
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv", "INBOX.md"])
        assert rep.count == 2, rep.lines
        assert any("by meaning" in l for l in rep.lines) and any("INBOX.md (1)" in l for l in rep.lines)

    def test_with_no_embedder_a_csv_falls_back_to_word_overlap_and_says_so(self):
        from unittest import mock
        import rows
        store = self._table_store()
        down = rows.NoEmbedder("no embedder")
        with mock.patch.object(rows, "row_pairs", side_effect=down):
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"])
        assert "WORD OVERLAP ONLY" in rep.lines[0] and rep.count == 1, rep.lines
        assert "Grep every consumer" in rep.lines[1] and "Always." in rep.lines[1], rep.lines
        with mock.patch.object(rows, "row_pairs", side_effect=down):
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], as_json=True)
        assert json.loads(rep.lines[0])[0]["verdict"] is None, "the fallback worklist still parses"
        with mock.patch.object(rows, "incoming_rows", side_effect=down):
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], incoming=str(store / "RULINGS.csv"))
        assert "needs an embedder" in rep.lines[0], "incoming rows are never scored by word overlap"
        # any other RuntimeError is a fault, never "no embedder"
        with mock.patch.object(rows, "row_pairs", side_effect=RuntimeError("a real fault")):
            with self.assertRaises(RuntimeError):
                overlap.cmd_dupes(store, files=["RULINGS.csv"])

    def test_json_from_the_command_line_parses(self):
        from unittest import mock
        import rows
        from commands import overlap as ov
        store = self._table_store()
        canned = ([(0.9, "RULINGS.csv#schema", "a", "RULINGS.csv#schema", "b")], None)
        verb = next(v for v in ov.VERBS if v.name == "dupes")
        buf = io.StringIO()
        with mock.patch.object(rows, "row_pairs", return_value=canned), contextlib.redirect_stdout(buf):
            verb.run([str(store), "RULINGS.csv", "--json"])
        assert json.loads(buf.getvalue())[0]["a"] == "a", buf.getvalue()

    def test_an_unreadable_incoming_file_names_its_real_fault(self):
        store = self._table_store()
        rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], incoming=str(store / "absent.csv"))
        assert "holds no" not in rep.lines[0] and "absent.csv" in rep.lines[0], rep.lines
        (store / "wrong.csv").write_text("Claim\n\"A row under some other header entirely.\"\n")
        rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], incoming=str(store / "wrong.csv"))
        assert "holds no `Ruling` rows" in rep.lines[0], rep.lines

    def test_against_reads_a_file_outside_the_store(self):
        from unittest import mock
        import rows
        store = self._table_store()
        rule = self.tmp / "rule.md"
        rule.write_text("Grep every consumer of a field before you call it dead, always.\n")
        with mock.patch.object(rows, "covered_rows", return_value=[(0.8, "RULINGS.csv#schema", "r", "s")]) as cr:
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], against=str(rule))
        assert cr.call_args.args[2] == rule.read_text() and rep.count == 1, rep.lines

    def test_the_command_line_refuses_what_it_cannot_apply(self):
        from unittest import mock
        store = self._table_store()
        with mock.patch.object(overlap, "cmd_dupes") as cd:
            overlap._dupes(store, ["RULINGS.csv", "-n", "5", "--json"])
        cd.assert_called_once_with(store, files=["RULINGS.csv"], top=5, incoming=None,
                                   against=None, as_json=True)
        for argv, says in ((["RULINGS.csv", "-n", "five"], "whole number"),
                           (["RULINGS.csv", "-n", "0"], "1 or more"),
                           (["RULINGS.csv", "--against"], "needs a value"),
                           (["RULINGS.csv", "--incomming", "x.csv"], "does not take"),
                           (["RULINGS.csv", "--incoming", "a.csv", "--against", "b.md"], "one at a time"),
                           (["RULINGS.csv", "--json", "--against", "b.md"], "worklist only"),
                           (["note.md", "--json"], "registered under")):
            with mock.patch.object(overlap, "cmd_dupes") as cd:
                rep = overlap._dupes(store, argv)
            cd.assert_not_called()
            assert says in rep.lines[0], (argv, rep.lines)


class SameNamedCsvs(StoreCase):
    """Two registered CSVs sharing a file name stay two tables everywhere a row is
    keyed: the row labels, `corpus`, and `dupes`. Keyed on the bare name they merged."""

    def _store(self):
        store = self.tmp / "twin"
        outside = self.tmp / "elsewhere"
        for d in (store / "a", store / "b", outside / "x", outside / "y"):
            d.mkdir(parents=True)
        rows = {store / "a": "Alpha rows hold the first table's only ruling here.",
                store / "b": "Beta rows hold the second table's only ruling here.",
                outside / "x": "Xray rows hold the third table's only ruling here.",
                outside / "y": "Yankee rows hold the fourth table's only ruling here."}
        for d, row in rows.items():
            (d / "RULINGS.csv").write_text(f'Ruling,Area\n"{row}",t\n')
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(d / "RULINGS.csv"), "text": "Ruling", "label": "Area"} for d in rows]}))
        (store / "note.md").write_text("A markdown file so the store has content.\n")
        corpora.clear_settings()
        return store, outside

    def test_each_table_keeps_its_own_label(self):
        store, outside = self._store()
        keys = corpus.csv_keys(store)
        assert sorted(keys.values()) == sorted(["a/RULINGS.csv", "b/RULINGS.csv",
                                                str(outside / "x" / "RULINGS.csv"),
                                                str(outside / "y" / "RULINGS.csv")]), keys
        labels = {label for label, _ in corpus.csv_rows(store)}
        assert len(labels) == 4, labels
        docs = corpus.corpus(store)
        assert sum(1 for k in docs if k.endswith("RULINGS.csv#t")) == 4, sorted(docs)

    def test_a_bare_name_that_means_two_tables_is_refused_and_a_key_is_not(self):
        from unittest import mock
        import rows
        store, _ = self._store()
        rep = overlap.cmd_dupes(store, files=["RULINGS.csv"])
        assert "names 4 registered CSVs" in rep.lines[0] and "a/RULINGS.csv" in rep.lines[0], rep.lines
        with mock.patch.object(rows, "row_pairs", return_value=([], None)) as rp:
            overlap.cmd_dupes(store, files=["a/RULINGS.csv"])
        assert rp.call_args.args[1] == "a/RULINGS.csv", rp.call_args

    def test_an_exact_key_wins_over_a_shared_name(self):
        store = self.tmp / "rootandsub"
        (store / "memory").mkdir(parents=True)
        for f in (store / "RULINGS.csv", store / "memory" / "RULINGS.csv"):
            f.write_text(f'Ruling,Area\n"A row that lives in {f.parent.name} and nowhere else at all.",t\n')
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(f), "text": "Ruling", "label": "Area"}
            for f in (store / "RULINGS.csv", store / "memory" / "RULINGS.csv")]}))
        (store / "note.md").write_text("A markdown file so the store has content.\n")
        corpora.clear_settings()
        assert [k for _p, _t, k in overlap._tables_named(store, "RULINGS.csv")] == ["RULINGS.csv"]
        assert [k for _p, _t, k in overlap._tables_named(store, "memory/RULINGS.csv")] == ["memory/RULINGS.csv"]

    def test_the_word_overlap_fallback_labels_rows_with_the_key(self):
        from unittest import mock
        import rows
        store, _ = self._store()
        row = "Alpha rows hold the first table's only ruling here."
        (store / "a" / "RULINGS.csv").write_text(f'Ruling,Area\n"{row}",t\n"{row} Again.",t\n')
        with mock.patch.object(rows, "row_pairs", side_effect=rows.NoEmbedder("down")):
            rep = overlap.cmd_dupes(store, files=["a/RULINGS.csv"], as_json=True)
        pairs = json.loads(rep.lines[0])
        assert pairs and pairs[0]["a_label"] == "a/RULINGS.csv", pairs
        with mock.patch.object(rows, "row_pairs", side_effect=rows.NoEmbedder("down")):
            rep = overlap.cmd_dupes(store, files=["a/RULINGS.csv"])
        assert rep.lines[0].startswith("a/RULINGS.csv: WORD OVERLAP ONLY"), rep.lines

    def test_a_pointer_by_a_shared_bare_name_is_ambiguous(self):
        from commands import hygiene
        store, _ = self._store()
        (store / "note.md").write_text("See `RULINGS.csv`, query `Area=t` for the rest.\n"
                                       "And `a/RULINGS.csv`, query `Area=t` for one table.\n")
        status = {name: s for _f, name, _c, _v, s in hygiene.csv_pointers(store)}
        assert status["RULINGS.csv"].split()[0] == "AMBIGUOUS" \
            and {"a/RULINGS.csv", "b/RULINGS.csv"} <= set(status["RULINGS.csv"].split()), status
        assert status["a/RULINGS.csv"] == "ok", status

    def test_across_keeps_same_named_csvs_as_two_files(self):
        store, _ = self._store()
        union, _, _, _ = overlap.across_pairs({"twin": store})
        held = [u for u in union if "RULINGS.csv#t" in u]
        assert len(held) == 4, sorted(union)

    def test_across_knows_one_csv_by_its_path_from_both_stores(self):
        """File identity: a CSV below one store's root, registered by that store and by
        another, is one file with two holders. Looked up by bare name, the inside
        store's key missed and the one file read as two."""
        two = self.tmp / "pair"
        (two / "alpha" / "sub").mkdir(parents=True); (two / "beta").mkdir()
        shared = two / "alpha" / "sub" / "shared.csv"
        shared.write_text('Ruling,Area\n"A reference ledger registered by two manifests is one file, never two.",locket\n')
        reg = json.dumps({"sources": [{"path": str(shared), "text": "Ruling", "label": "Area"}]})
        for s in ("alpha", "beta"):
            (two / s / manifest.MANIFEST).write_text(reg)
            (two / s / "note.md").write_text(f"A markdown file so store {s} has content of its own.\n")
        corpora.clear_settings()
        union, _, _, _ = overlap.across_pairs({"alpha": two / "alpha", "beta": two / "beta"})
        rows = [u for u in union if "shared.csv#locket" in u]
        assert len(rows) == 1 and rows[0].startswith("alpha+beta::"), sorted(union)

    def test_a_cache_built_under_the_old_labels_is_rebuilt(self):
        import memfind
        store, _ = self._store()
        fp = memfind.corpus_fingerprint(store)
        assert fp["__row_labels__"] == corpus.ROW_LABELS
        old = {k: v for k, v in fp.items() if k != "__row_labels__"}
        assert old != fp, "an index fingerprinted before the relabel must read as stale"

    def _root_and(self, other, areas=("t", "z")):
        """A store with a root RULINGS.csv and a second RULINGS.csv at `other`."""
        store = self.tmp / "rooted"
        store.mkdir()
        files = [store / "RULINGS.csv", other / "RULINGS.csv"]
        other.mkdir(parents=True, exist_ok=True)
        for f, area in zip(files, areas, strict=True):
            f.write_text(f'Ruling,Area\n"A ruling of area {area} living in {f.parent.name} alone.",{area}\n')
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(f), "text": "Ruling", "label": "Area"} for f in files]}))
        (store / "note.md").write_text("See `RULINGS.csv`, query `Area=t` for the root ruling.\n")
        corpora.clear_settings()
        return store, files

    def test_a_root_csv_keeps_its_label_beside_an_outside_one_of_the_same_name(self):
        from commands import hygiene
        outside = self.tmp / "far"
        store, (root_csv, far_csv) = self._root_and(outside)
        keys = corpus.csv_keys(store)
        assert keys == {root_csv: "RULINGS.csv", far_csv: str(far_csv)}, keys
        labels = sorted(label for label, _ in corpus.csv_rows(store))
        assert labels == sorted(["RULINGS.csv#t", f"{far_csv}#z"]), labels
        status = {name: s for _f, name, _c, _v, s in hygiene.csv_pointers(store)}
        assert status["RULINGS.csv"] == "ok", "the exact key is the root file, whose Area holds t"

    def test_an_exact_key_pointer_reads_its_own_file_not_a_sibling(self):
        from commands import hygiene
        store, _ = self._root_and(self.tmp / "rooted" / "memory")
        status = {name: s for _f, name, _c, _v, s in hygiene.csv_pointers(store)}
        assert status["RULINGS.csv"] == "ok", status    # memory/RULINGS.csv holds z, never t

    def test_a_path_names_a_table_by_where_it_is(self):
        store, _ = self._store()
        for spelling in (str(store / "a" / "RULINGS.csv"), str(store / "b" / ".." / "a" / "RULINGS.csv")):
            assert [k for _p, _t, k in overlap._tables_named(store, spelling)] == ["a/RULINGS.csv"], spelling

    def test_json_keeps_a_refusal_off_stdout(self):
        store, _ = self._store()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"], as_json=True)
        assert rep.lines == [] and rep.count == 0, rep.lines
        assert "names 4 registered CSVs" in err.getvalue(), err.getvalue()

    def test_one_file_registered_twice_is_one_table(self):
        store = self.tmp / "twice"
        store.mkdir()
        far = self.tmp / "far2"
        far.mkdir()
        (far / "R.csv").write_text('Ruling,Area\n"One ruling, in one file, registered two ways.",t\n')
        (far / "link.csv").symlink_to(far / "R.csv")
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(far / "R.csv"), "text": "Ruling", "label": "Area"},
            {"path": str(far / "link.csv"), "text": "Ruling", "label": "Area"}]}))
        (store / "note.md").write_text("A markdown file so the store has content.\n")
        corpora.clear_settings()
        assert len(corpus.csv_rows(store)) == 1, corpus.csv_rows(store)

    def test_across_resolves_a_csv_whose_name_holds_a_hash(self):
        two = self.tmp / "hashed"
        (two / "alpha").mkdir(parents=True); (two / "beta").mkdir()
        odd = self.tmp / "hashed-src" / "a#b.csv"
        odd.parent.mkdir()
        odd.write_text('Ruling,Area\n"A ruling filed in a CSV whose own name holds a hash mark.",t\n')
        reg = json.dumps({"sources": [{"path": str(odd), "text": "Ruling", "label": "Area"}]})
        for s in ("alpha", "beta"):
            (two / s / manifest.MANIFEST).write_text(reg)
            (two / s / "note.md").write_text(f"A markdown file so store {s} has content of its own.\n")
        corpora.clear_settings()
        union, _, _, _ = overlap.across_pairs({"alpha": two / "alpha", "beta": two / "beta"})
        held = [u for u in union if "a#b.csv#t" in u]
        assert len(held) == 1 and held[0].startswith("alpha+beta::"), sorted(union)

    def _pair_store(self, areas=("a1", "b1")):
        """Exactly two registered CSVs sharing a name, the reported case, with distinct Areas."""
        store = self.tmp / "pairstore"
        for d, area in zip(("a", "b"), areas, strict=True):
            (store / d).mkdir(parents=True)
            (store / d / "RULINGS.csv").write_text(
                f'Ruling,Area\n"The only ruling the {d} table holds, area {area}.",{area}\n')
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(store / d / "RULINGS.csv"), "text": "Ruling", "label": "Area"} for d in ("a", "b")]}))
        corpora.clear_settings()
        return store

    def test_two_tables_of_one_name_are_refused_and_neither_is_ranked(self):
        from unittest import mock
        import rows
        store = self._pair_store()
        (store / "note.md").write_text("A markdown file so the store has content.\n")
        with mock.patch.object(rows, "row_pairs", return_value=([], None)) as rp:
            rep = overlap.cmd_dupes(store, files=["RULINGS.csv"])
        rp.assert_not_called()
        assert rep.count == 0 and len(rep.lines) == 1 and "names 2 registered CSVs" in rep.lines[0], rep.lines

    def test_pointers_resolve_against_the_file_they_name(self):
        from commands import hygiene
        store = self._pair_store()
        (store / "note.md").write_text(
            "One: `a/RULINGS.csv`, query `Area=a1` for a.\n"
            "Two: `b/RULINGS.csv`, query `Area=a1` for the wrong table.\n"
            "Three: `RULINGS.csv`, query `Area=a1` for either.\n"
            "Four: `gone/RULINGS.csv`, query `Area=a1` for nothing.\n")
        status = {name: s for _f, name, _c, _v, s in hygiene.csv_pointers(store)}
        assert status["a/RULINGS.csv"] == "ok", status
        assert status["b/RULINGS.csv"] == "DANGLING a1", status
        assert status["RULINGS.csv"] == "AMBIGUOUS a/RULINGS.csv b/RULINGS.csv", status
        assert status["gone/RULINGS.csv"] == "UNREGISTERED", status

    def test_the_index_carries_the_path_labels(self):
        """End to end through memfind: an index built here labels each row by its key."""
        from unittest import mock
        import memfind
        store = self._pair_store()
        (store / "note.md").write_text("A markdown file so the store has content to index.\n")
        fake = lambda texts, quiet=False, backend=None, cache=None: [[1.0, float(i), 0.5] for i, _ in enumerate(texts)]
        with mock.patch.object(memfind, "embed", side_effect=fake), \
                mock.patch.object(memfind, "resolve_backend", return_value=("ollama", "fake")):
            items, _vecs, _dim = memfind.build_index(store, quiet=True)
        labels = sorted(label for label, _ in items if memfind._is_row(label))
        assert labels == ["a/RULINGS.csv#a1", "b/RULINGS.csv#b1"], labels

    def test_every_spelling_of_a_registered_csv_resolves_alike(self):
        """One resolver behind `dupes` and the pointer check: a key, any path that
        resolves to the file, or a bare name. Path-shaped and unregistered matches nothing."""
        from commands import hygiene
        store = self.tmp / "spelled"
        (store / "sub").mkdir(parents=True)
        far = self.tmp / "far3"
        far.mkdir()
        files = {"root": store / "RULINGS.csv", "sub": store / "sub" / "X.csv", "far": far / "CLAIMS.csv"}
        for f in files.values():
            f.write_text('Ruling,Area\n"A ruling filed here and in no other table at all.",t\n')
        (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
            {"path": str(f), "text": "Ruling", "label": "Area"} for f in files.values()]}))
        corpora.clear_settings()
        cases = {"RULINGS.csv": "RULINGS.csv", "./RULINGS.csv": "RULINGS.csv",
                 str(files["root"]): "RULINGS.csv", "sub/X.csv": "sub/X.csv", "./sub/X.csv": "sub/X.csv",
                 "sub/../RULINGS.csv": "RULINGS.csv", "CLAIMS.csv": "CLAIMS.csv",
                 str(files["far"]): "CLAIMS.csv", "X.csv": "sub/X.csv"}
        for spelling, key in cases.items():
            got = [k for _p, _t, k in corpus.csv_named(store, spelling)]
            assert got == [key], (spelling, got)
        for nothing in ("gone/RULINGS.csv", "./gone.csv", str(far / "nope.csv"), "./X.csv"):
            assert corpus.csv_named(store, nothing) == [], nothing
        (store / "note.md").write_text("".join(f"Pointer `{s}`, query `Area=t` here.\n" for s in cases)
                                       + "Pointer `gone/RULINGS.csv`, query `Area=t` here.\n")
        status = {name: s for _f, name, _c, _v, s in hygiene.csv_pointers(store)}
        assert all(status[s] == "ok" for s in cases), status
        assert status["gone/RULINGS.csv"] == "UNREGISTERED", status
        cwd = os.getcwd()
        try:                                  # dupes also resolves from the working directory
            os.chdir(store / "sub")
            assert [k for _p, _t, k in overlap._tables_named(store, "X.csv")] == ["sub/X.csv"]
            assert [k for _p, _t, k in overlap._tables_named(store, "../RULINGS.csv")] == ["RULINGS.csv"]
        finally:
            os.chdir(cwd)

    def test_a_csv_has_one_key_however_its_path_is_spelled(self):
        """A `..`, or a linked folder on the store's side or the CSV's, names the same file,
        so it takes the same key; a file outside the store keeps its bare name."""
        store = self.tmp / "spellings"
        (store / "sub").mkdir(parents=True)
        (store / "archive").mkdir()
        for f in (store / "RULINGS.csv", store / "sub" / "RULINGS.csv", store / "archive" / "OLD.csv", self.tmp / "outer.csv"):
            f.write_text(f'Ruling,Area\n"A ruling filed in {f.parent.name} and in no other table at all.",t\n')
        link = self.tmp / "spellings-link"
        link.symlink_to(store)

        def keys(root, *paths):
            (store / manifest.MANIFEST).write_text(json.dumps({"sources": [
                {"path": str(p), "text": "Ruling", "label": "Area"} for p in paths]}))
            corpora.clear_settings()
            return sorted(corpus.csv_keys(root).values())
        for root in (store, link):
            for spelt in ("sub/RULINGS.csv", "sub/../sub/RULINGS.csv", store / "sub" / "RULINGS.csv",
                          store / "sub" / ".." / "sub" / "RULINGS.csv", link / "sub" / "RULINGS.csv"):
                assert keys(root, spelt) == ["sub/RULINGS.csv"], (root, spelt, corpus.csv_keys(root))
        assert keys(store, "sub/../RULINGS.csv", "sub/RULINGS.csv") == ["RULINGS.csv", "sub/RULINGS.csv"]
        assert [k for _p, _t, k in corpus.csv_named(store, "RULINGS.csv")] == ["RULINGS.csv"]
        assert keys(store, "../outer.csv") == ["outer.csv"]
        assert [k for _p, _t, k in corpus.csv_named(store, "outer.csv")] == ["outer.csv"]
        # a file that is itself a link is still refused by every read, never followed to its target
        (store / "linked.csv").symlink_to(store / "RULINGS.csv")
        assert keys(store, "sub/../linked.csv") == ["linked.csv"] and corpus.csv_rows(store) == []

    def test_an_outside_csv_with_a_unique_name_keeps_its_bare_name(self):
        store = self.tmp / "solo"
        store.mkdir()
        lone = self.tmp / "far" / "CLAIMS.csv"
        lone.parent.mkdir()
        lone.write_text('Claim,Area\n"A lone claim registered from outside the store.",t\n')
        (store / manifest.MANIFEST).write_text(json.dumps(
            {"sources": [{"path": str(lone), "text": "Claim", "label": "Area"}]}))
        corpora.clear_settings()
        assert corpus.csv_keys(store) == {lone: "CLAIMS.csv"}
        assert [label for label, _ in corpus.csv_rows(store)] == ["CLAIMS.csv#t"]


class IndexPairs(StoreCase):
    def test_an_index_restating_its_own_target_is_not_listed(self):
        """An index line restating the file it links to is the index doing its job; one
        restating a file it does not link to is a finding."""
        store = self.tmp / "s"
        (store / "results").mkdir(parents=True)
        (store / manifest.MANIFEST).write_text(json.dumps({"index_files": ["INDEX.md"]}))
        linked = "Edge reveal measured three hundred maps per row from the centre chunk"
        other = "Every study keeps its tables and limits in its own results file here"
        (store / "INDEX.md").write_text(f"- [{linked}](results/edge.md)\n\n{other}.\n")
        (store / "results" / "edge.md").write_text(f"{linked}.\n")
        (store / "README.md").write_text(f"{other}.\n")
        corpora.clear_settings()
        r = overlap.cmd_audit(store)
        self.assertEqual(r.count, 1, r.text)
        self.assertIn("README.md", r.text)
        self.assertNotIn("results/edge.md", r.text.split("\n", 1)[1])
        self.assertIn("1 as an index line restating the file it links to", r.text)


if __name__ == "__main__":
    unittest.main()
