"""Tests for scripts/render.py. Standard library only: python -I -m unittest discover -s tests"""
import contextlib
import copy
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1]
FIXTURE = TEMPLATE / "tests" / "fixtures" / "feed.json"
_spec = importlib.util.spec_from_file_location("render", TEMPLATE / "scripts" / "render.py")
render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render)

NOW = datetime(2026, 11, 27, 8, 37, tzinfo=timezone.utc)  # 14:07 IST


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        shutil.copy(TEMPLATE / "README.md", self.root / "README.md")
        self.feed = json.loads(FIXTURE.read_text(encoding="utf-8"))

    # helpers
    def write_feed(self, feed=None):
        path = self.root / "feed.json"
        path.write_text(json.dumps(self.feed if feed is None else feed), encoding="utf-8")
        return path

    def run_render(self, feed=None, now=NOW):
        return render.render(self.root, self.write_feed(feed), now)

    def readme(self):
        return (self.root / "README.md").read_text(encoding="utf-8")

    def block(self):
        text = self.readme()
        return text.split(render.START, 1)[1].split(render.END, 1)[0]

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in self.root.rglob("*") if p.is_file() and p.name != "feed.json"}

    # tests
    def test_only_the_marked_block_changes(self):
        before = self.readme()
        self.run_render()
        after = self.readme()
        self.assertEqual(before.split(render.START)[0], after.split(render.START)[0])
        self.assertEqual(before.split(render.END)[1], after.split(render.END)[1])
        self.assertIn("Last updated: 27 Nov 2026, 14:07 IST", self.block())

    def test_table_columns_rows_and_order(self):
        self.run_render()
        lines = [l for l in self.block().splitlines() if l.startswith("|")]
        self.assertEqual(lines[0], "| Company | Role | Location | Found | Apply |")
        rows = lines[2:]
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0].startswith("| [Nimbus](https://instantjobsalert.com/companies/nimbus) |"))
        self.assertIn("| Site Reliability Engineer | India (remote) | just now | [Apply](https://instantjobsalert.com/go/102?", rows[0])
        self.assertIn("Backend Engineer \\| Payments", rows[1])
        self.assertIn("| 2h ago |", rows[1])
        self.assertIn("| 3d ago | 🔒 Closed |", rows[2])

    def test_found_labels(self):
        seen = datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(render.found_label(seen, datetime(2026, 11, 27, 8, 59, tzinfo=timezone.utc)), "just now")
        self.assertEqual(render.found_label(seen, datetime(2026, 11, 27, 10, 30, tzinfo=timezone.utc)), "2h ago")
        self.assertEqual(render.found_label(seen, datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)), "3d ago")

    def test_never_claims_a_posting_time(self):
        self.run_render()
        text = self.readme().lower()
        for phrase in ("after posting", "minutes after", "posted"):
            self.assertNotIn(phrase, self.block().lower())
        self.assertNotIn("minutes after posting", text)

    def test_row_that_leaves_the_feed_is_archived_once(self):
        self.run_render()
        later = copy.deepcopy(self.feed)
        later["jobs"] = [j for j in later["jobs"] if j["company"] != "Orbit"]
        self.run_render(later)
        archive = (self.root / "archive" / "2026-11.md").read_text(encoding="utf-8")
        self.assertEqual(archive.count("/go/103?"), 1)
        self.assertIn("| 24 Nov 2026 | 🔒 Closed |", archive)
        self.assertNotIn("/go/103?", self.block())
        # It comes back and leaves again: still one archive row.
        self.run_render()
        self.run_render(later)
        archive = (self.root / "archive" / "2026-11.md").read_text(encoding="utf-8")
        self.assertEqual(archive.count("/go/103?"), 1)

    def test_archive_month_follows_first_found_in_india_time(self):
        feed = copy.deepcopy(self.feed)
        feed["jobs"][2]["first_seen_at"] = "2026-10-31T20:00:00Z"  # 1 Nov, 01:30 IST
        self.run_render(feed)
        self.run_render({**feed, "jobs": feed["jobs"][:2]})
        self.assertTrue((self.root / "archive" / "2026-11.md").exists())
        self.assertFalse((self.root / "archive" / "2026-10.md").exists())

    def test_same_feed_twice_changes_nothing(self):
        self.run_render()
        first = self.snapshot()
        self.run_render(now=datetime(2026, 11, 27, 8, 50, tzinfo=timezone.utc))
        self.assertEqual(self.snapshot(), first)

    def test_new_hour_updates_labels_and_time(self):
        self.run_render()
        self.run_render(now=datetime(2026, 11, 27, 9, 37, tzinfo=timezone.utc))
        self.assertIn("Last updated: 27 Nov 2026, 15:07 IST", self.block())
        self.assertIn("| 3h ago |", self.block())

    def test_bad_feed_leaves_everything_untouched(self):
        self.run_render()
        before = self.snapshot()
        bad_feeds = ["not json", json.dumps({"jobs": "nope"}),
                     json.dumps({**self.feed, "jobs": [{"company": "X"}]}),
                     json.dumps({**self.feed, "jobs": [{**self.feed["jobs"][0], "apply_url": "javascript:alert(1)"}]})]
        for text in bad_feeds:
            path = self.root / "feed.json"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(render.RenderError):
                render.render(self.root, path, NOW)
            self.assertEqual(self.snapshot(), before)

    def test_missing_marker_leaves_everything_untouched(self):
        (self.root / "README.md").write_text("# List\n\nNo markers here.\n", encoding="utf-8")
        before = self.snapshot()
        with self.assertRaises(render.RenderError):
            self.run_render()
        self.assertEqual(self.snapshot(), before)

    def test_empty_feed_after_a_full_list_is_ignored(self):
        many = copy.deepcopy(self.feed)
        many["jobs"] = [{**self.feed["jobs"][0], "apply_url": f"https://instantjobsalert.com/go/{i}?c=github"}
                        for i in range(render.EMPTY_FEED_GUARD)]
        self.run_render(many)
        before = self.snapshot()
        self.run_render({**self.feed, "jobs": []})
        self.assertEqual(self.snapshot(), before)

    def test_empty_feed_on_a_small_list_shows_a_note(self):
        self.run_render({**self.feed, "jobs": []})
        self.assertIn("No open roles right now", self.block())

    def test_cells_are_escaped(self):
        feed = copy.deepcopy(self.feed)
        feed["jobs"][0]["title"] = "Engineer <script>|\nPlatform [core]"
        self.run_render(feed)
        self.assertIn("Engineer &lt;script&gt;\\| Platform \\[core\\]", self.block())

    def test_command_line_exit_codes(self):
        self.write_feed()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(render.main(["--feed", str(self.root / "feed.json"), "--root", str(self.root),
                                          "--now", "2026-11-27T08:37:00Z"]), 0)
        (self.root / "feed.json").write_text("{}", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(render.main(["--feed", str(self.root / "feed.json"), "--root", str(self.root)]), 2)

    def test_template_copy_has_no_internal_terms(self):
        for path in (TEMPLATE / "README.md", TEMPLATE / "archive" / "README.md"):
            text = path.read_text(encoding="utf-8").lower()
            for word in (" ats", "scrap", "crawl", "ingest", "minutes after"):
                self.assertNotIn(word, text, f"{path.name}: {word}")


if __name__ == "__main__":
    unittest.main()
