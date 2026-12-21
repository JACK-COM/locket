"""uninstall's confirmation: with no terminal and no --yes it removes nothing, and at a
terminal only a yes removes the link."""
import os
import pty
import select
import unittest
from pathlib import Path

from tests.harness import CMD
from tests.test_trust import Scratch


class Uninstall(Scratch):
    def setUp(self):
        super().setUp()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env["LOCKET_BIN"] = str(self.bin)
        self.link = self.bin / "locket"
        self.link.symlink_to(Path(CMD[-1]).resolve())

    def at_terminal(self, answer):
        """(exit status, output) of `locket uninstall` run at a terminal, typing `answer` at its prompt."""
        pid, fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(self.clone)
                os.execvpe(CMD[0], [*CMD, "uninstall"], self.env)
            finally:
                os._exit(127)
        out, sent = b"", False
        while select.select([fd], [], [], 30)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:              # the child closed the terminal
                break
            if not chunk:
                break
            out += chunk
            if not sent and b"proceed?" in out:
                os.write(fd, answer)
                sent = True
        _, status = os.waitpid(pid, 0)
        return os.waitstatus_to_exitcode(status), out.decode(errors="replace")

    def test_without_a_terminal_or_yes_nothing_is_removed(self):
        r = self.run_locket("uninstall")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("rerun with --yes", r.stdout)
        self.assertTrue(self.link.is_symlink(), "a refused uninstall removed the link")

    def test_at_a_terminal_a_no_keeps_the_link(self):
        rc, out = self.at_terminal(b"n\n")
        self.assertEqual(rc, 1, out)
        self.assertTrue(self.link.is_symlink(), out)

    def test_at_a_terminal_a_yes_removes_the_link(self):
        rc, out = self.at_terminal(b"y\n")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.link.is_symlink(), out)

    def test_a_yes_removes_a_cache_left_inside_a_store(self):
        self.trust(self.clone)
        cache = self.clone / ".memfind"
        cache.mkdir()
        (cache / "index.json").write_text("{}")
        r = self.run_locket("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(cache.exists(), r.stdout)


if __name__ == "__main__":
    unittest.main()
