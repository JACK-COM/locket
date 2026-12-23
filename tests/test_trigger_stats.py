"""`locket trigger stats`: the reader's guards, each held by a test that fails without it."""
import contextlib
import io
import json
import tempfile
import unittest
from unittest import mock

from tests import test_trigger as T
from tests.harness import fixture_env
import manifest
import trigger as tg
import health


class StatsGuards(unittest.TestCase):
    _store = T.Stats._store
    _stats = T.Stats._stats
    _row = T.Stats._row
    _log = T.Stats._log

    def test_main_dispatches_stats_with_its_args(self):
        with mock.patch.object(tg, "stats", return_value=7) as s:
            self.assertEqual(tg.main(["stats", "x", "--days", "3"]), 7)
        s.assert_called_once_with(["x", "--days", "3"])

    def test_days_moves_the_window_and_name_is_passed(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(__import__("time").time() - 45 * 86400), "row": "busy"}])
            self.assertEqual(self._row(self._stats(host)[1], "busy")[0], "0")
            self.assertEqual(self._row(self._stats(host, "--days", "60")[1], "busy")[0], "1")
            with mock.patch.object(tg, "_named_roots", return_value=[host]) as n, \
                    contextlib.redirect_stdout(io.StringIO()):
                tg.stats(["council", "--days", "3"])
            n.assert_called_once_with("council")

    def test_another_stores_fire_is_not_counted(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [json.dumps({"store": "/elsewhere", "t": health.utc(), "row": "busy"})])
            self.assertEqual(self._row(self._stats(host)[1], "busy")[0], "0")

    def test_damaged_log_lines_are_counted_not_raised(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, ['{"row": "busy"}', "[1]", '{"t": 5}', {"t": health.utc(), "row": "busy"}])
            with p.trigger_log.open("ab") as fh:
                fh.write(b"\xff\xfe\n")
            rc, out = self._stats(host)
            self.assertEqual(rc, 0)
            self.assertIn("4 malformed line(s)", out)
            self.assertEqual(self._row(out, "busy")[0], "1")

    def test_the_first_time_is_the_earliest_not_the_first_line(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(), "row": "busy"}, {"t": "2001-01-01T00:00:00Z", "row": "busy"}])
            self.assertNotIn("reaches back only to", self._stats(host)[1])

    def test_a_covering_log_prints_one_footer(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(), "row": "busy"}])
            self.assertNotIn("Over 30 days, from", self._stats(host)[1])

    def test_missing_unreadable_and_odd_rows_files(self):
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            f = host / manifest.TRIGGERS
            f.unlink()
            self.assertNotIn("unreadable", self._stats(host)[1])
            f.mkdir()
            self.assertNotIn("fires sessions", self._stats(host)[1])
            f.rmdir()
            f.write_text("{")
            self.assertIn("unreadable", self._stats(host)[1])
            f.write_text(json.dumps({"rows": ["stray", {"tools": "Bash"}]}))
            rc, out = self._stats(host)
            self.assertEqual(rc, 0)
            self.assertEqual(self._row(out, "trigger")[0], "0")

    def test_a_gone_row_is_listed_once_and_a_live_row_once(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(), "row": "busy"}])
            out = self._stats(host)[1]
            self.assertEqual(sum(l.endswith(" busy") for l in out.splitlines()), 1)

    def test_an_unreadable_rows_file_by_permission(self):
        with fixture_env(), tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            with mock.patch.object(tg, "load", side_effect=PermissionError):
                self.assertIn("unreadable", self._stats(host)[1])


class Roots(unittest.TestCase):
    def test_an_unknown_name_gives_none(self):
        import corpus
        with mock.patch.object(corpus, "resolve", return_value=None):
            self.assertIsNone(tg._named_roots("nope"))


if __name__ == "__main__":
    unittest.main()


class Gaps2(unittest.TestCase):
    _store = T.Stats._store
    _row = T.Stats._row
    _log = T.Stats._log

    def _run(self, host):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tg, "_named_roots", return_value=[host]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tg.stats([])
        return rc, out.getvalue(), err.getvalue()

    def test_a_missing_log_is_no_error_and_an_unreadable_one_is_named(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self.assertEqual(self._run(host)[2], "")
            p.trigger_log.mkdir(parents=True)
            rc, out, err = self._run(host)
            self.assertEqual(rc, 0)
            self.assertIn("is unreadable", err)
            self.assertIn("could not be read", out)
            self.assertNotIn("No fire logged yet", out)

    def test_a_line_with_no_store_is_nobodys(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [json.dumps({"t": health.utc(), "row": "busy"}),
                                json.dumps({"t": health.utc(), "row": "busy", "store": 5})])
            rc, out, _ = self._run(host)
            self.assertEqual((rc, self._row(out, "busy")[0]), (0, "0"))

    def test_a_logged_row_id_is_cleaned_before_printing(self):
        with fixture_env() as p, tempfile.TemporaryDirectory() as t:
            host = self._store(t)
            self._log(p, host, [{"t": health.utc(), "row": "a\x1b[31mb"}])
            self.assertNotIn("\x1b", self._run(host)[1])
