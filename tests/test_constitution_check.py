from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts import constitution_check as check
from scripts import graph_checks

ROOT = Path(__file__).resolve().parents[1]
FILES = (check.CONSTITUTION, check.ENTRY, check.OPERATING_MODEL, check.ROUTES)


class ConstitutionCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        text = (ROOT / check.CONSTITUTION).read_text(encoding="utf-8")
        for name in FILES:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        for target in check.links(text):
            path = (self.root / "docs" / target.partition("#")[0]).resolve()
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy((ROOT / "docs" / target.partition("#")[0]).resolve(), path)

    def edit(self, name, old, new):
        path = self.root / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def errors(self):
        return check.check_constitution(self.root)["errors"]

    def test_current_repository_and_copy_pass(self):
        current = check.check_constitution(ROOT)
        self.assertEqual(current["errors"], [])
        self.assertEqual(current["articles"], 8)
        self.assertEqual(self.errors(), [])

    def test_article_added_after_version_date_is_reported(self):
        self.edit(check.CONSTITUTION, "v1.2 · 2026-11-22 · ", "v1.1 · 2026-11-10 · ")
        self.assertTrue(any("precedes cited source 2026-11-22" in e for e in self.errors()))

    def test_entry_file_must_link_the_constitution(self):
        self.edit(check.ENTRY, "(docs/OMC_CONSTITUTION.md)", "(docs/OMC_OPERATING_MODEL.md)")
        self.assertIn("AGENTS.md does not link docs/OMC_CONSTITUTION.md", self.errors())

    def test_missing_source_and_anchor_are_reported(self):
        (self.root / "records/2026-10-22/flow-to-earths-end/user-verbatim.txt").unlink()
        self.edit(check.OPERATING_MODEL, '<a id="physical-resource-mhc"></a>', "")
        errors = self.errors()
        self.assertTrue(any("link target missing" in e and "flow-to-earths-end" in e for e in errors))
        self.assertTrue(any("link anchor missing" in e and "physical-resource-mhc" in e for e in errors))

    def test_article_without_map_row_or_anchor_is_reported(self):
        self.edit(check.OPERATING_MODEL, "| 8 발전 |", "| 발전 |")
        self.assertTrue(any("article map rows [1, 2, 3, 4, 5, 6, 7]" in e for e in self.errors()))
        self.edit(check.CONSTITUTION, '<a id="revision"></a>\n', "")
        self.assertIn("Constitution article without an anchor", self.errors())

    def test_route_graph_must_select_the_whole_constitution_for_every_task(self):
        expected = "docs/agent-rules/routes.json does not require docs/OMC_CONSTITUTION.md for task:base"
        self.edit(check.ROUTES, '"from": "task:base"', '"from": "task:docs"')
        self.assertIn(expected, self.errors())
        self.edit(check.ROUTES, '"from": "task:docs"', '"from": "task:base"')
        self.assertEqual(self.errors(), [])
        self.edit(check.ROUTES, '"section": "@body"', '"section": "전문/@intro"')
        self.assertIn(expected, self.errors())
        (self.root / check.ROUTES).unlink()
        self.assertIn(expected, self.errors())

    def test_unreadable_constitution_fails_the_aggregate_check(self):
        (self.root / check.CONSTITUTION).unlink()
        self.assertFalse(check.check_constitution(self.root)["ok"])
        with patch.object(graph_checks, "CHECKS", {}), \
             patch.object(graph_checks, "check_inventory", return_value={"ok": True}), \
             patch.object(graph_checks, "check_content", return_value={"ok": True}):
            self.assertEqual(graph_checks.check_all(self.root)["errors"], ["constitution"])


if __name__ == "__main__":
    unittest.main()
