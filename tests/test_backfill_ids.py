"""backfill.py --ids: fetch named posts again without moving the sweep's cursor.

Runs in a temp dir as the cwd. Reddit, the image download, the hash lookup and
time.sleep are mocked; no request is made and no real file is read.

    python -m unittest tests.test_backfill_ids
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backfill
import export_unsave_list as export
import redditclient
from listing_fixture import LOGOUT, FakeResponse
from post_page_fixture import (
    POST, collapsed_expando, collapsed_gallery, gallery_markup, image_link, post_page,
    preview_url, text_post, tile,
)

WALL = "https://old.reddit.com/login?reason=lor2"
NEXT_ROW = 7


class IdsTestCase(unittest.TestCase):
    def setUp(self):
        cwd = os.getcwd()
        self.tmp = Path(tempfile.mkdtemp(prefix="oshiire-ids-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        backfill.BACKFILL_DIR.mkdir(parents=True)
        self.set_csv(POST, "have1", "other1")
        self.write("manifest.json", {"t3_have1_1": {"post_id": "t3_have1", "status": "archived"}})
        self.write(backfill.STATE_PATH, {"next_row": NEXT_ROW, "totals": {"processed": 7}})
        Path("index.db").touch()

        self.responses = []
        patches = [
            mock.patch.object(redditclient, "get", side_effect=self._get),
            mock.patch.object(backfill, "download_image",
                              side_effect=lambda url, dest: dest.write_bytes(b"x")),
            mock.patch.object(backfill, "check_image", return_value=None),
            mock.patch.object(backfill, "route_image", return_value=("new", 20, None)),
            mock.patch.object(backfill, "tag_entry"),
            mock.patch.object(backfill, "load_signatures", return_value=(64, [])),
            mock.patch.object(backfill, "read_hash_bits", return_value=64),
            mock.patch.object(backfill.sqlite3, "connect", return_value=mock.MagicMock()),
            mock.patch.object(backfill.runlock, "guard"),
            mock.patch.object(backfill, "load_dotenv"),
            mock.patch.dict(os.environ, {"REDDIT_SESSION_COOKIE": "", "REDDIT_USERNAME": ""}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        sleep = mock.patch.object(backfill.time, "sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        self.requested = []

    def write(self, path, data):
        Path(path).write_text(json.dumps(data), encoding="utf-8")

    def set_csv(self, *ids):
        backfill.CSV_PATH.write_text("id,permalink\n" + "".join(
            f"{i},https://www.reddit.com/r/SomeSub/comments/{i}/a_title/\n" for i in ids),
            encoding="utf-8")

    def _get(self, url, **kw):
        self.requested.append(url)
        reply = self.responses.pop(0)
        if isinstance(reply, str):
            reply = FakeResponse(reply + LOGOUT, url=url)
        return reply

    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["backfill.py", "--db", "index.db", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            backfill.main()
        return out.getvalue()

    def manifest(self):
        return json.loads(Path("manifest.json").read_text(encoding="utf-8"))

    def state(self):
        return json.loads(backfill.STATE_PATH.read_text(encoding="utf-8"))

    def log(self):
        if not backfill.LOG_PATH.exists():
            return []
        return [json.loads(x) for x in backfill.LOG_PATH.read_text(encoding="utf-8").splitlines()]


class SelectionTest(IdsTestCase):
    def test_fetches_with_or_without_the_prefix_once_each(self):
        for given in (POST, f"t3_{POST}"):
            with self.subTest(given=given):
                self.write("manifest.json", {})
                self.requested.clear()
                self.responses = [collapsed_gallery()]
                self.run_cli("--ids", given, POST)
                self.assertEqual(self.requested, [backfill.permalink_for(POST)])
                self.assertEqual(sorted(self.manifest()), [f"t3_{POST}_1", f"t3_{POST}_2"])

    def test_names_known_and_unknown_ids_and_fetches_neither(self):
        out = self.run_cli("--ids", "t3_have1", "nosuch")
        self.assertRegex(out, r"Already in the manifest, skipped: have1\n")
        self.assertRegex(out, r"Not in .*saved_posts\.csv, skipped: nosuch\n")
        self.assertEqual(self.requested, [])
        self.assertEqual(self.log(), [])

    def test_an_invalid_id_is_reported_and_never_used(self):
        out = self.run_cli("--ids", "../x", "a/b", "t3_have1")
        self.assertIn("Not a post id, skipped: '../x' 'a/b'", out)
        self.assertIn("Already in the manifest, skipped: have1", out)
        self.assertEqual((self.requested, self.log()), ([], []))

    def test_an_invalid_id_in_the_csv_is_counted_and_the_sweep_goes_on(self):
        self.set_csv("../x", POST)
        self.write(backfill.STATE_PATH, {"next_row": 0, "totals": {}})
        self.responses = [collapsed_gallery()]
        out = self.run_cli("--limit", "2")
        self.assertIn("invalid post id '../x'", out)
        self.assertEqual(self.requested, [backfill.permalink_for(POST)])
        self.assertEqual(self.state()["next_row"], 2)

    def test_the_rest_still_run(self):
        self.responses = [text_post(image_link(preview_url("aaa")))]
        self.run_cli("--ids", "have1", "nosuch", POST)
        entry = self.manifest()[f"t3_{POST}"]
        self.assertEqual(entry["image_url"], "https://i.redd.it/aaa.jpg")
        self.assertNotIn("image_index", entry)

    def test_limit_does_not_cut_the_list_short(self):
        self.responses = [post_page(), post_page()]
        self.run_cli("--limit", "1", "--ids", POST, "other1")
        self.assertEqual(len(self.requested), 2)

    def test_not_with_retry_failed_or_offset(self):
        for extra in (["--retry-failed"], ["--offset", "0"]):
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.run_cli("--ids", POST, *extra)
        self.assertEqual(self.requested, [])


class RunTest(IdsTestCase):
    def test_next_row_never_moves(self):
        rate_limited = [FakeResponse("", 429, "u")] * 5
        for name, replies in (("done", [collapsed_gallery()]), ("dead", ["<p></p>"]),
                              ("429", rate_limited), ("wall", [FakeResponse("", url=WALL)])):
            with self.subTest(name), mock.patch.object(backfill, "CHECKPOINT_EVERY", 1):
                self.write("manifest.json", {})
                self.responses = list(replies)
                self.run_cli("--ids", POST)
                self.assertEqual(self.state()["next_row"], NEXT_ROW)

    def test_uses_the_normal_delay(self):
        self.responses = [post_page()]
        self.run_cli("--ids", POST)
        self.assertEqual(self.sleep.call_args_list, [mock.call(backfill.DEFAULT_SLEEP)])

    def test_a_lasting_429_backs_off_then_stops_with_the_rest_named(self):
        self.responses = [post_page()] + [FakeResponse("", 429, "u")] * 5
        self.set_csv("one", "two", "three")
        out = self.run_cli("--ids", "one", "two", "three")
        waits = [c.args[0] for c in self.sleep.call_args_list]
        self.assertEqual(waits, [backfill.DEFAULT_SLEEP, *backfill.RATE_LIMIT_BACKOFF])
        self.assertIn("re-run `python src/backfill.py --ids two three`", out)
        self.assertEqual([r["post_id"] for r in self.log()], ["t3_one"])

    def test_the_login_wall_stops_at_once(self):
        self.responses = [FakeResponse("", url=WALL)]
        out = self.run_cli("--ids", POST, "other1")
        self.assertEqual(len(self.requested), 1)
        self.assertIn(f"re-run `python src/backfill.py --ids {POST} other1`", out)
        self.assertEqual(self.log(), [])

    def test_saves_at_each_checkpoint(self):
        self.responses = [collapsed_gallery(), post_page()]
        with mock.patch.object(backfill, "CHECKPOINT_EVERY", 1), \
                mock.patch.object(backfill, "save_manifest") as save:
            self.run_cli("--ids", POST, "other1")
        self.assertEqual(save.call_count, 3)  # after each post, and at the end


class UnreadableGalleryTest(IdsTestCase):
    def test_logged_as_its_own_reason_and_never_safe_to_unsave(self):
        # An earlier `removed` would be safe on its own; this must cancel it.
        backfill.log_outcome({"post_id": f"t3_{POST}", "outcome": "dead", "reason": "removed"})
        self.assertIn(POST, export.build_whitelist()["whitelist"])

        self.responses = [post_page(collapsed_expando(
            gallery_markup([tile("img1")], ["img1", "img2"])))]
        with contextlib.redirect_stdout(io.StringIO()):
            self.run_cli("--ids", POST)
        last = self.log()[-1]
        self.assertEqual((last["outcome"], last["reason"]), ("dead", "gallery_parse_error"))
        self.assertNotIn(f"t3_{POST}", self.manifest())
        self.assertNotIn(POST, export.build_whitelist()["whitelist"])


if __name__ == "__main__":
    unittest.main()
