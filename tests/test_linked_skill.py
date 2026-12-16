"""A skill Locket ships is read in a store that links to it, as a copy of it would be, and a
duplicate of it names a remedy the writer can carry out."""
import json
import os
import shutil
import unittest
from unittest import mock

from tests.harness import StoreCase

import corpora
import corpus
import gate
import install
import manifest
import owners
import trust

RULE = ("A session summary records the current status of every open workstream, names the next "
        "concrete action for each one, and never carries the narrative of how the work arrived there.")
WRITE = "# Sessions\n\n" + RULE + "\n\nThe gardening calendar lists seventeen perennials by the month they flower.\n"


class LinkedSkill(StoreCase):
    def setUp(self):
        super().setUp()
        base = self.tmp.resolve()
        self.home, self.pkg = base / "home", base / "libexec"
        for d in (self.home / "memory", self.home / "skills" / "own", self.pkg / "skills" / "shipped"):
            d.mkdir(parents=True)
        (self.home / "memory" / "a.md").write_text("The bakery opens at seven on weekdays and closes early on Sunday.\n")
        (self.home / "skills" / "own" / "SKILL.md").write_text("Choose pictures with one subject and plain light.\n")
        (self.pkg / "skills" / "shipped" / "SKILL.md").write_text(RULE + "\n")
        (self.pkg / "secret.md").write_text("A file of the install that is no skill at all.\n")
        self.hosts(stores={"home": self.home}, members={"home": {"memory", "skills"}})
        for patch in (mock.patch.object(corpus, "SKILLS", self.pkg / "skills"),
                      mock.patch.object(install, "HERE", self.pkg), mock.patch.object(install, "PACKAGED", True)):
            patch.start()
            self.addCleanup(patch.stop)
        corpora.clear_settings()

    def link(self, name="shipped", target=None):
        (self.home / "skills" / name).symlink_to(target or self.pkg / "skills" / "shipped")

    def files(self):
        return {str(p.relative_to(self.home)) for p in corpus.md_files(self.home)} - {
            "memory/a.md", "skills/own/SKILL.md"}

    def write(self, text=WRITE, name="memory/new.md", autonomous=False):
        return gate.evaluate_write(str(self.home / name), {"content": text}, autonomous=autonomous,
                                   payload={"_host": "mcp", "_asked": True})

    def test_a_store_without_the_skill_never_hears_of_it(self):
        self.assertEqual(self.files(), set())
        self.assertIsNone(self.write().message)

    def test_a_link_is_read_under_its_place_in_the_store(self):
        self.link()
        self.assertEqual(self.files(), {"skills/shipped/SKILL.md"})
        self.assertIn("skills/shipped/SKILL.md", corpus.claim_index(self.home))

    def test_a_link_through_another_link_is_read(self):
        self.link(target=self._alias())
        self.assertEqual(self.files(), {"skills/shipped/SKILL.md"})

    def _alias(self):
        alias = self.pkg.parent / "opt"                      # Homebrew's opt/locket is a link too
        alias.symlink_to(self.pkg)
        return alias / "skills" / "shipped"

    def test_a_link_to_anywhere_else_is_not_followed(self):
        outside = self.pkg.parent / "elsewhere"
        outside.mkdir()
        (outside / "SKILL.md").write_text(RULE + "\n")
        (self.pkg / "skills" / "leads-out").symlink_to(outside)
        (self.pkg / "skills" / "shipped" / "deeper").symlink_to(outside)
        (self.pkg / "skills-more").mkdir()
        (self.pkg / "skills-more" / "SKILL.md").write_text(RULE + "\n")
        for name, target in {"outside": outside, "install": self.pkg, "all-skills": self.pkg / "skills",
                             "leads-out": self.pkg / "skills" / "leads-out",
                             "sibling": self.pkg / "skills-more", "dangling": self.pkg / "skills" / "gone"}.items():
            self.link(name, target)
        self.assertEqual(self.files(), set())
        self.link()
        self.assertEqual(self.files(), {"skills/shipped/SKILL.md"}, "a link inside the skill is not followed either")

    def test_the_manifest_can_leave_the_skill_out(self):
        self.link()
        self.assertEqual(self.files(), {"skills/shipped/SKILL.md"})
        (self.home / manifest.MANIFEST).write_text(json.dumps({"excluded_dirs": ["shipped"]}))
        corpora.clear_settings()
        self.assertEqual(self.files(), set())

    def test_a_link_and_a_copy_are_detected_alike(self):
        self.link()
        linked = self.write()
        (self.home / "skills" / "shipped").unlink()
        shutil.copytree(self.pkg / "skills" / "shipped", self.home / "skills" / "shipped")
        copied = self.write()
        found = [[ln for ln in d.message.splitlines() if "closest claim" in ln or "existing:" in ln]
                 for d in (linked, copied)]
        self.assertEqual(*found)
        self.assertIn("skills/shipped/SKILL.md", found[0][0])
        self.assertEqual(linked.blocking, copied.blocking)

    def test_a_copy_is_an_ordinary_owner(self):
        shutil.copytree(self.pkg / "skills" / "shipped", self.home / "skills" / "shipped")
        d = self.write()
        self.assertIn("Rewrite the passage that already owns it", d.message)
        self.assertNotIn("Change this write", d.message)

    def test_an_owner_that_cannot_be_edited_leaves_the_write_to_change(self):
        self.link()
        for autonomous in (False, True):
            d = self.write(autonomous=autonomous)
            self.assertEqual(d.blocking, autonomous)
            self.assertIn("Change this write", d.message)
            self.assertIn("src/locket/skills/", d.message)
            self.assertNotIn("Rewrite the passage that already owns it", d.message)
        self.assertIn("Shipped with Locket, and not editable here: skills/shipped/SKILL.md.", d.message)
        edit = gate.evaluate_write(str(self.home / "skills/shipped/SKILL.md"), {"content": "x"},
                                   payload={"_host": "mcp", "_asked": True})
        self.assertTrue(edit.blocking, "the edit the message steers away from is refused")

    def test_an_owner_that_can_be_edited_is_changed_second_and_with_approval(self):
        self.link()
        with mock.patch.object(install, "PACKAGED", False):
            d = self.write()
            edit = gate.evaluate_write(str(self.home / "skills/shipped/SKILL.md"),
                                       {"old_string": "never carries", "new_string": "leaves out"},
                                       payload={"_host": "mcp", "_asked": True})
        self.assertIn("Change this write", d.message)
        self.assertIn("after the user agrees", d.message)
        self.assertNotIn("src/locket/skills/", d.message)
        self.assertEqual((edit.message, edit.blocking), (None, False), "and that edit lands")

    @unittest.skipIf(os.geteuid() == 0, "root may write any file")
    def test_a_read_only_owner_outside_an_install_is_left_alone(self):
        self.link()
        (self.pkg / "skills" / "shipped" / "SKILL.md").chmod(0o444)
        with mock.patch.object(install, "PACKAGED", False):
            self.assertIn("not editable here", self.write().message)

    def test_a_joined_store_holding_the_link_gets_the_same_remedy(self):
        child = self.pkg.parent / "joined"
        child.mkdir()
        (child / manifest.MANIFEST).write_text(json.dumps({"name": "joined", "belongs_to": "home"}))
        trust.register(child)
        corpora.clear_settings()
        (child / "shipped").symlink_to(self.pkg / "skills" / "shipped")
        d = self.write()
        self.assertIn("not editable here: joined/shipped/SKILL.md.", d.message)

    def test_a_failure_to_place_the_owner_still_reports_the_duplicate(self):
        self.link()
        with mock.patch.object(owners, "_linked", side_effect=OSError("gone")):
            d = self.write(autonomous=True)
        self.assertTrue(d.blocking)
        self.assertIn("skills/shipped/SKILL.md", d.message)

    def test_an_excluded_folder_inside_the_skill_is_not_read(self):
        for name in ("drafts", ".cache"):
            (self.pkg / "skills" / "shipped" / name).mkdir()
            (self.pkg / "skills" / "shipped" / name / "x.md").write_text(RULE + "\n")
        (self.home / manifest.MANIFEST).write_text(json.dumps({"excluded_dirs": ["drafts"]}))
        corpora.clear_settings()
        self.link()
        self.assertEqual(self.files(), {"skills/shipped/SKILL.md"})

    def test_both_kinds_of_owner_each_get_their_remedy(self):
        self.link()
        (self.home / "memory" / "b.md").write_text(RULE + "\n")
        d = self.write()
        self.assertIn("Rewrite the passage that already owns it", d.message)
        self.assertIn("Change this write", d.message)

    def test_a_csv_row_gets_the_same_remedy(self):
        self.link()
        (self.home / manifest.MANIFEST).write_text(json.dumps(
            {"sources": [{"path": "memory/R.csv", "text": "Ruling", "label": "Area"}]}))
        (self.home / "memory" / "R.csv").write_text("Ruling,Area\n")
        corpora.clear_settings()
        d = self.write(f'Ruling,Area\n"{RULE}",sessions\n', "memory/R.csv")
        self.assertIn("skills/shipped/SKILL.md", d.message)
        self.assertIn("Change this write", d.message)
        self.assertNotIn("cut the prose copy", d.message)

    def test_an_upgrade_is_read_without_a_new_key(self):
        self.link()
        skill = self.pkg / "skills" / "shipped" / "SKILL.md"
        os.utime(skill, (1, 1))                                # old enough for the claim cache to keep
        corpus.claim_index(self.home)
        skill.write_text("The harbour master logs each arriving vessel with its draught and berth.\n")
        os.utime(skill, (2, 2))
        index = corpus.claim_index(self.home)
        self.assertIn("skills/shipped/SKILL.md", index)
        self.assertIsNone(self.write().message, "the old text is gone from the index")


if __name__ == "__main__":
    unittest.main()
