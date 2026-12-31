"""Tests for ingest.py's saved-listing walk: the stop rule, per-page checkpoints,
how each kind of post is filed, and what happens on an expired cookie, a wrong
account or a rate limit.

redditclient / savedlisting.fetch_page, the image download and the gallery fetch
are all mocked; time.sleep is mocked so backoff costs nothing. Each test runs in
a throwaway cwd (the manifest and staging/ are cwd-relative) and never reads
the real .env: main() is entered with load_dotenv patched out and the two
credentials set in a patched os.environ.

    python -m unittest tests.test_ingest_walk
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ingest
import manifest as manifest_mod
import redditclient
import savedlisting as sl
from listing_fixture import thing

USER = "TestUser"


def row(post_id, url="https://i.redd.it/a.jpg", domain="i.redd.it", **kw):
    from listing_fixture import page
    html = page([thing(post_id, url, domain, **kw)])
    return sl.parse_listing(html)[0][0]


def rows(*post_ids):
    return [row(pid) for pid in post_ids]


class WalkBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, prev)
        self.sleeps = []
        for patcher in (
            mock.patch.object(ingest.time, "sleep", side_effect=self.sleeps.append),
            mock.patch.object(ingest, "download_image", side_effect=self._download),
            mock.patch.dict(os.environ, {"REDDIT_USERNAME": USER,
                                         "REDDIT_SESSION_COOKIE": "reddit_session=fake"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        ingest.STAGING_DIR.mkdir(parents=True, exist_ok=True)
        self.downloaded = []

    def _download(self, url, dest):
        self.downloaded.append(url)
        Path(dest).write_bytes(b"img")

    def pages(self, *pages):
        """Serve `pages` (each a list of rows) in order, chained by next URLs."""
        queue = []
        for i, page_rows in enumerate(pages):
            nxt = f"https://old.reddit.com/user/{USER}/saved/?count={25 * (i + 1)}&after=x" \
                if i < len(pages) - 1 else None
            queue.append((page_rows, nxt, len(page_rows)))
        return mock.patch.object(sl, "fetch_page", side_effect=queue)

    def walk(self, manifest, full=False, **counts):
        base = {"downloaded": 0, "skipped": 0, "failed": 0, "pages": 0}
        base.update(counts)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ingest.walk_saved(manifest, USER, base, full=full)
        self.printed = out.getvalue()
        return base


class StopRuleTest(WalkBase):
    def test_walks_until_a_page_with_no_unknown_post(self):
        known = {"t3_old1": {"post_id": "t3_old1", "status": "pending_review"},
                 "t3_old2": {"post_id": "t3_old2", "status": "rejected"}}
        with self.pages(rows("t3_new1", "t3_new2"), rows("t3_new3", "t3_old1"),
                        rows("t3_old1", "t3_old2"), rows("t3_never")) as fetch:
            counts = self.walk(known)
        self.assertEqual(fetch.call_count, 3)          # stopped on the all-known page
        self.assertEqual(counts["pages"], 3)
        self.assertEqual(counts["downloaded"], 3)
        self.assertNotIn("t3_never", known)

    def test_stops_when_there_is_no_next_page(self):
        with self.pages(rows("t3_a"), rows("t3_b")) as fetch:
            counts = self.walk({})
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(counts["downloaded"], 2)

    def test_first_page_all_known_is_one_request(self):
        known = {"t3_a": {"post_id": "t3_a", "status": "approved"}}
        with self.pages(rows("t3_a"), rows("t3_b")) as fetch:
            counts = self.walk(known)
        self.assertEqual((fetch.call_count, counts["pages"], counts["downloaded"]), (1, 1, 0))

    def test_a_gallery_posts_children_count_as_known_by_post_id(self):
        known = {"t3_g_1": {"post_id": "t3_g", "image_index": 1, "status": "pending_review"},
                 "t3_g_2": {"post_id": "t3_g", "image_index": 2, "status": "pending_review"}}
        with self.pages(rows("t3_g")) as fetch:
            self.walk(known)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.downloaded, [])

    def test_page_cap(self):
        with mock.patch.object(ingest, "MAX_PAGES", 2), \
                mock.patch.object(sl, "fetch_page", side_effect=[
                    (rows("t3_a"), "https://old.reddit.com/n1", 1),
                    (rows("t3_b"), "https://old.reddit.com/n2", 1),
                    (rows("t3_c"), None, 1)]) as fetch, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            counts = self.walk({})
        self.assertEqual((fetch.call_count, counts["pages"]), (2, 2))
        self.assertIn("2-page limit", err.getvalue())

    def test_sleeps_between_pages_not_before_the_first(self):
        with self.pages(rows("t3_a"), rows("t3_b"), rows("t3_c")):
            self.walk({})
        self.assertEqual(self.sleeps, [ingest.PAGE_DELAY_S] * 2)

    def test_a_repeated_post_within_a_walk_is_filed_once(self):
        with self.pages(rows("t3_a", "t3_a")):
            counts = self.walk({})
        self.assertEqual(counts["downloaded"], 1)
        self.assertEqual(len(self.downloaded), 1)


class CheckpointTest(WalkBase):
    def test_manifest_is_saved_after_every_page(self):
        saved = []
        real = manifest_mod.save_manifest

        def spy(data, *a, **k):
            saved.append(sorted(data))
            real(data, *a, **k)

        with mock.patch.object(ingest, "save_manifest", side_effect=spy), \
                self.pages(rows("t3_a"), rows("t3_b")):
            self.walk({})
        self.assertEqual(saved, [["t3_a"], ["t3_a", "t3_b"]])

    def test_a_failure_on_page_two_keeps_page_one_on_disk(self):
        manifest = {}
        queue = [(rows("t3_a"), "https://old.reddit.com/n1", 1),
                 sl.SavedAuthError("403")]
        with mock.patch.object(sl, "fetch_page", side_effect=queue):
            with self.assertRaises(sl.SavedAuthError):
                self.walk(manifest)
        on_disk = manifest_mod.load_manifest()
        self.assertEqual(list(on_disk), ["t3_a"])
        self.assertEqual(on_disk["t3_a"]["status"], "pending_review")


class FilingTest(WalkBase):
    def file_one(self, listing_row, **patches):
        manifest = {}
        with mock.patch.object(sl, "fetch_page", return_value=([listing_row], None, 1)):
            self.walk(manifest)
        return manifest

    def test_image_is_downloaded_and_pending(self):
        m = self.file_one(row("t3_a", permalink="/r/S/comments/a/t/", subreddit="S"))
        entry = m["t3_a"]
        self.assertEqual(entry["status"], "pending_review")
        self.assertEqual(entry["permalink"], "https://www.reddit.com/r/S/comments/a/t/")
        self.assertEqual(entry["image_url"], "https://i.redd.it/a.jpg")
        self.assertEqual(Path(entry["local_path"]).name, "t3_a.jpg")
        self.assertNotIn("crosspost_root_subreddit", entry)

    def test_external_image_is_downloaded(self):
        m = self.file_one(row("t3_a", "https://i.imgur.com/b.png", "i.imgur.com"))
        self.assertEqual(m["t3_a"]["status"], "pending_review")
        self.assertEqual(self.downloaded, ["https://i.imgur.com/b.png"])

    def test_video_self_and_other_use_the_existing_skip_reasons(self):
        for pid, url, domain, reason in (
            ("t3_v", "https://v.redd.it/x", "v.redd.it", "video_post"),
            ("t3_s", "/r/S/comments/s/t/", "self.S", "text_or_link_post"),
            ("t3_o", "https://example.com/x", "example.com", "unsupported_link_type"),
        ):
            with self.subTest(reason=reason):
                m = self.file_one(row(pid, url, domain))
                self.assertEqual((m[pid]["status"], m[pid]["skip_reason"]), ("skipped", reason))
        self.assertEqual(self.downloaded, [])

    def test_crosspost_root_subreddit_is_stored_when_present(self):
        m = self.file_one(row("t3_xp", subreddit="Crossposter", crosspost_root="Original"))
        self.assertEqual(m["t3_xp"]["crosspost_root_subreddit"], "Original")
        self.assertEqual(m["t3_xp"]["subreddit"], "Crossposter")

    def test_gallery_goes_through_the_existing_gallery_flow(self):
        gallery = row("t3_g", "https://www.reddit.com/gallery/g", "old.reddit.com",
                      is_gallery=True, crosspost_root="Original")
        with mock.patch.object(ingest, "fetch_gallery_images",
                               return_value=[("m1", ".jpg"), ("m2", ".png")]) as fetch:
            m = self.file_one(gallery)
        fetch.assert_called_once_with("https://www.reddit.com/r/SomeSub/comments/g/a_title/")
        self.assertEqual(sorted(m), ["t3_g_1", "t3_g_2"])
        self.assertEqual({e["post_id"] for e in m.values()}, {"t3_g"})
        self.assertEqual({e["crosspost_root_subreddit"] for e in m.values()}, {"Original"})

    def test_gallery_failures_stay_retryable_skips(self):
        gallery = row("t3_g", "https://www.reddit.com/gallery/g", "old.reddit.com", is_gallery=True)
        for exc, reason in (
            (redditclient.RedditFetchError("boom"), "gallery_fetch_failed"),
            (ingest.RedditAuthWall("wall"), "auth_walled"),
            (ingest.GalleryParseError("drift"), "gallery_parse_error"),
        ):
            with self.subTest(reason=reason), \
                    mock.patch.object(ingest, "fetch_gallery_images", side_effect=exc), \
                    contextlib.redirect_stderr(io.StringIO()):
                m = self.file_one(gallery)
                self.assertEqual(m["t3_g"]["skip_reason"], reason)
                self.assertIn(reason, ingest.RETRYABLE_SKIP_REASONS)

    def test_gallery_with_no_images_settles(self):
        gallery = row("t3_g", "https://www.reddit.com/gallery/g", "old.reddit.com", is_gallery=True)
        with mock.patch.object(ingest, "fetch_gallery_images", return_value=[]):
            m = self.file_one(gallery)
        self.assertEqual(m["t3_g"]["skip_reason"], "gallery_no_images")

    def test_a_failed_download_is_recorded_not_fatal(self):
        import requests
        with mock.patch.object(ingest, "download_image",
                               side_effect=requests.RequestException("nope")):
            m = self.file_one(row("t3_a"))
        self.assertEqual(m["t3_a"]["status"], "download_failed")

    def test_an_unexpected_error_becomes_an_error_entry(self):
        with mock.patch.object(sl, "classify_row", side_effect=ValueError("odd")):
            m = self.file_one(row("t3_a"))
        self.assertEqual((m["t3_a"]["status"], m["t3_a"]["reason"]), ("error", "odd"))

    def test_dedup_is_by_post_id_not_permalink(self):
        known = {"t3_a": {"post_id": "t3_a", "permalink": "https://old.reddit.com/other/",
                          "status": "approved"}}
        with self.pages(rows("t3_a")):
            counts = self.walk(known)
        self.assertEqual(counts["downloaded"], 0)
        self.assertEqual(known["t3_a"]["permalink"], "https://old.reddit.com/other/")


class BackoffTest(WalkBase):
    def test_a_429_is_retried_on_backfills_schedule_then_succeeds(self):
        queue = [sl.SavedRateLimited("429"), redditclient.RedditFetchError("timeout"),
                 (rows("t3_a"), None, 1)]
        with mock.patch.object(sl, "fetch_page", side_effect=queue), \
                contextlib.redirect_stderr(io.StringIO()):
            counts = self.walk({})
        self.assertEqual(self.sleeps, [30, 60])
        self.assertEqual(counts["downloaded"], 1)

    def test_giving_up_after_the_whole_schedule(self):
        with mock.patch.object(sl, "fetch_page", side_effect=sl.SavedRateLimited("429")), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sl.SavedRateLimited):
                self.walk({})
        self.assertEqual(self.sleeps, [30, 60, 120, 240])

    def test_an_auth_failure_is_not_retried(self):
        with mock.patch.object(sl, "fetch_page", side_effect=sl.SavedAuthError("403")) as fetch:
            with self.assertRaises(sl.SavedAuthError):
                self.walk({})
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(self.sleeps, [])


class MainTest(WalkBase):
    def run_main(self, fetch_side_effect=None, env=None, args=()):
        err, out = io.StringIO(), io.StringIO()
        env_patch = mock.patch.dict(os.environ, env or {})
        with env_patch, mock.patch.object(ingest, "load_dotenv"), \
                mock.patch.object(ingest.runlock, "guard"), \
                mock.patch.object(ingest, "run_tagging", return_value=[]), \
                mock.patch.object(ingest, "retry_skipped_galleries",
                                  return_value={"retried": 0, "expanded": 0}), \
                mock.patch.object(sys, "argv", ["ingest.py", *args]), \
                mock.patch.object(sl, "fetch_page", side_effect=fetch_side_effect) as self.fetch, \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            try:
                ingest.main()
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_missing_credentials_exit_1_without_a_request(self):
        for env in ({"REDDIT_USERNAME": ""}, {"REDDIT_SESSION_COOKIE": ""}):
            with self.subTest(env=env):
                with mock.patch.object(sl, "fetch_page") as fetch:
                    code, _, err = self.run_main(env=env)
                self.assertEqual(code, 1)
                self.assertIn("not set", err)
                fetch.assert_not_called()

    def test_expired_cookie_says_so_saves_progress_and_exits_1(self):
        code, out, err = self.run_main([(rows("t3_a"), "https://old.reddit.com/n", 1),
                                        sl.SavedAuthError("403", logged_in=False)])
        self.assertEqual(code, 1)
        self.assertIn("cookie has expired", err)
        self.assertIn("Settings -> App", err)
        self.assertNotIn("fake", err + out)             # the cookie is never printed
        self.assertIn("pages=1", out)                   # only pages actually fetched
        self.assertNotIn("OSHIIRE_LISTING", out)
        self.assertIn("t3_a", manifest_mod.load_manifest())

    def test_wrong_account_names_the_username(self):
        code, _, err = self.run_main([sl.SavedAuthError("403", logged_in=True, account="Other")])
        self.assertEqual(code, 1)
        self.assertIn(f"different account than {USER}", err)

    def test_rate_limit_stops_cleanly_with_what_was_saved(self):
        with mock.patch.object(sl, "fetch_page", side_effect=[
                (rows("t3_a"), "https://old.reddit.com/n", 1)] + [sl.SavedRateLimited("429")] * 5):
            err, out = io.StringIO(), io.StringIO()
            with mock.patch.object(ingest, "load_dotenv"), \
                    mock.patch.object(ingest.runlock, "guard"), \
                    mock.patch.object(sys, "argv", ["ingest.py"]), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                with self.assertRaises(SystemExit) as ctx:
                    ingest.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("Rate limited, try later", err.getvalue())
        self.assertNotIn("OSHIIRE_LISTING", out.getvalue())
        self.assertIn("t3_a", manifest_mod.load_manifest())

    def test_success_prints_pages_in_the_summary(self):
        code, out, _ = self.run_main([(rows("t3_a"), None, 1)])
        self.assertEqual(code, 0)
        self.assertIn("downloaded=1", out)
        self.assertIn("pages=1", out)
        self.assertIn("OSHIIRE_LISTING items=1 whole=1", out)

    def test_the_old_feed_url_is_not_needed_or_read(self):
        code, _, _ = self.run_main([(rows("t3_a"), None, 1)],
                                   env={"REDDIT_SAVED_FEED_URL": ""})
        self.assertEqual(code, 0)

    def test_full_that_fails_with_nothing_new_makes_the_next_run_full(self):
        known = {p: {"post_id": p, "status": "approved"} for p in ("t3_a", "t3_b", "t3_c", "t3_d")}
        manifest_mod.save_manifest(known)
        nxt = "https://old.reddit.com/n"
        code, _, _ = self.run_main([(rows("t3_a"), nxt, 1), (rows("t3_b"), nxt, 1),
                                    sl.SavedAuthError("403")], args=["--full"])
        self.assertEqual((code, self.fetch.call_count), (1, 3))
        self.assertTrue(ingest.WALK_MARKER.exists())

        code, out, _ = self.run_main([(rows("t3_a"), nxt, 1), (rows("t3_b"), nxt, 1),
                                      (rows("t3_c"), nxt, 1), (rows("t3_d"), None, 1)])
        self.assertEqual((code, self.fetch.call_count), (0, 4))
        self.assertIn("didn't finish", out)
        self.assertIn("OSHIIRE_LISTING items=4 whole=1", out)
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_full_cannot_be_combined_with_a_triage_mode(self):
        for extra in (["--list-skipped"], ["--retry-skipped"], ["--reject-skipped", "t3_a"]):
            with self.subTest(extra=extra):
                code, _, err = self.run_main(args=["--full", *extra])
                self.assertEqual(code, 2)
                self.assertIn("--full", err)
                self.fetch.assert_not_called()

    def test_the_summary_counts_retried_failures(self):
        manifest_mod.save_manifest({"t3_a": {"post_id": "t3_a", "status": "download_failed",
                                             "reason": "404"}})
        _, out, _ = self.run_main([(rows("t3_a"), None, 1)], args=["--full"])
        self.assertIn("failed_retried=1 failed_cleared=1", out)

    def test_listing_line_counts_comments_and_distinguishes_whole_vs_partial(self):
        known = {"t3_a": {"post_id": "t3_a", "status": "approved"}}
        manifest_mod.save_manifest(known)
        nxt = "https://old.reddit.com/n"
        # Normal walk stopping early on page 1 when more pages exist -> whole=0.
        code, out, _ = self.run_main([(rows("t3_a"), nxt, 25), (rows("t3_b"), None, 25)])
        self.assertEqual(code, 0)
        self.assertIn("OSHIIRE_LISTING items=25 whole=0", out)

        # Single page (also last page) with all known posts -> whole=1, counting comments.
        code, out, _ = self.run_main([(rows("t3_a"), None, 17)])
        self.assertEqual(code, 0)
        self.assertIn("OSHIIRE_LISTING items=17 whole=1", out)

        # Page limit reached -> whole=1.
        with mock.patch.object(ingest, "MAX_PAGES", 2), \
                contextlib.redirect_stderr(io.StringIO()):
            code, out, _ = self.run_main([(rows("t3_a"), nxt, 25), (rows("t3_b"), nxt, 25)],
                                         args=["--full"])
        self.assertEqual(code, 0)
        self.assertIn("OSHIIRE_LISTING items=50 whole=1", out)


KILLED_WALK = '''
import os, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
import ingest
import savedlisting as sl
from listing_fixture import page, thing
rows = sl.parse_listing(page([thing("t3_a", "https://i.redd.it/a.jpg", "i.redd.it")]))[0]
calls = []
def fetch(url):
    calls.append(url)
    if len(calls) == 2:
        os._exit(9)
    return rows, "https://old.reddit.com/n", len(rows)
sl.fetch_page = fetch
ingest.time.sleep = lambda s: None
ingest.download_image = lambda url, dest: Path(dest).write_bytes(b"img")
ingest.STAGING_DIR.mkdir()
ingest.walk_saved({}, "TestUser", {"downloaded": 0, "skipped": 0, "failed": 0, "pages": 0})
'''


class InterruptedWalkTest(WalkBase):
    NEXT = "https://old.reddit.com/n"

    def assert_next_run_reaches_the_last_page(self):
        manifest = manifest_mod.load_manifest()
        self.assertEqual(list(manifest), ["t3_a"])
        with self.pages(rows("t3_a"), rows("t3_b"), rows("t3_c")) as fetch:
            self.walk(manifest)
        self.assertEqual(fetch.call_count, 3)
        self.assertIn("didn't finish", self.printed)
        self.assertEqual(sorted(manifest), ["t3_a", "t3_b", "t3_c"])
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_an_error_or_ctrl_c_on_page_two_makes_the_next_run_full(self):
        for exc in (sl.SavedAuthError("403"), KeyboardInterrupt()):
            with self.subTest(exc=type(exc).__name__):
                Path("manifest.json").unlink(missing_ok=True)
                with mock.patch.object(sl, "fetch_page",
                                       side_effect=[(rows("t3_a"), self.NEXT, 1), exc]):
                    with self.assertRaises(type(exc)):
                        self.walk({})
                self.assertTrue(ingest.WALK_MARKER.exists())
                self.assert_next_run_reaches_the_last_page()

    def test_a_killed_process_leaves_the_marker(self):
        ingest.STAGING_DIR.rmdir()
        proc = subprocess.run(
            [sys.executable, "-c", KILLED_WALK, str(REPO / "src"), str(REPO / "tests")],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 9, proc.stderr)
        self.assertTrue(ingest.WALK_MARKER.exists())
        self.assert_next_run_reaches_the_last_page()

    def test_the_marker_is_on_disk_before_the_first_save_of_a_normal_walk(self):
        seen = []
        real = manifest_mod.save_manifest
        with mock.patch.object(ingest, "save_manifest", side_effect=lambda m: (
                seen.append(ingest.WALK_MARKER.exists()), real(m))), \
                self.pages(rows("t3_a"), rows("t3_b")):
            self.walk({})
        self.assertEqual(seen, [True, True])
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_a_normal_walk_with_nothing_new_never_writes_the_marker(self):
        known = {"t3_a": {"post_id": "t3_a", "status": "approved"}}
        with mock.patch.object(ingest, "_mark_walk_unfinished") as mark, \
                self.pages(rows("t3_a"), rows("t3_b")) as fetch:
            self.walk(known)
        mark.assert_not_called()
        self.assertEqual(fetch.call_count, 1)

    def test_a_normal_walk_that_reaches_known_posts_clears_its_marker(self):
        known = {"t3_old": {"post_id": "t3_old", "status": "approved"}}
        with self.pages(rows("t3_new"), rows("t3_old"), rows("t3_never")) as fetch:
            self.walk(known)
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_a_full_walk_has_the_marker_before_its_first_request(self):
        seen = []

        def fetch(url):
            seen.append(ingest.WALK_MARKER.exists())
            return rows("t3_a"), None, 1

        with mock.patch.object(sl, "fetch_page", side_effect=fetch):
            self.walk({"t3_a": {"post_id": "t3_a", "status": "approved"}}, full=True)
        self.assertEqual(seen, [True])
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_a_damaged_marker_still_counts(self):
        ingest.WALK_MARKER.parent.mkdir()
        ingest.WALK_MARKER.write_bytes(b"")
        known = {p: {"post_id": p, "status": "approved"} for p in ("t3_a", "t3_b")}
        with self.pages(rows("t3_a"), rows("t3_b")) as fetch:
            self.walk(known)
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(ingest.WALK_MARKER.exists())

    def test_a_page_with_only_comments_does_not_end_the_walk(self):
        with self.pages([], rows("t3_a")) as fetch:
            counts = self.walk({})
        self.assertEqual((fetch.call_count, counts["downloaded"]), (2, 1))

    def test_the_page_cap_clears_the_marker_and_does_not_say_run_again(self):
        for full in (False, True):
            with self.subTest(full=full), mock.patch.object(ingest, "MAX_PAGES", 2), \
                    mock.patch.object(sl, "fetch_page", side_effect=[
                        (rows("t3_a"), self.NEXT, 1), (rows("t3_b"), self.NEXT, 1)]), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.walk({}, full=full)
            self.assertNotIn("run ingest again", err.getvalue())
            self.assertIn("Backfill", err.getvalue())
            self.assertFalse(ingest.WALK_MARKER.exists())

    def test_the_marker_is_gitignored(self):
        ignored = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("data/walk_unfinished.json*", ignored)


class RetryFailedTest(WalkBase):
    GALLERY = ("https://www.reddit.com/gallery/g", "old.reddit.com")

    def failed(self, key="t3_a", post_id=None, status="download_failed", **kw):
        return {key: {"post_id": post_id or key, "title": "Old title", "subreddit": "S",
                      "permalink": "p", "status": status, "reason": "old reason",
                      "fetched_at": "then", **kw}}

    def full(self, manifest, *listing_rows):
        with self.pages(list(listing_rows)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            counts = self.walk(manifest, full=True)
        self.err = err.getvalue()
        return counts

    def test_a_single_post_is_filed_again(self):
        for status in ("download_failed", "error"):
            with self.subTest(status=status):
                m = self.failed(status=status)
                counts = self.full(m, row("t3_a"))
                self.assertEqual(m["t3_a"]["status"], "pending_review")
                self.assertNotIn("reason", m["t3_a"])
                self.assertEqual(counts["downloaded"], 1)
                self.assertEqual(manifest_mod.load_manifest(), m)

    def test_a_single_post_that_fails_again_only_changes_its_reason(self):
        import requests
        for status in ("download_failed", "error"):
            with self.subTest(status=status), mock.patch.object(
                    ingest, "download_image", side_effect=requests.RequestException("new reason")):
                m = self.failed(status=status)
                want = {**m["t3_a"], "reason": "new reason"}
                self.full(m, row("t3_a"))
                self.assertEqual(m, {"t3_a": want})
                self.assertEqual(manifest_mod.load_manifest(), m)

    def test_an_error_entry_that_is_a_gallery_becomes_its_images(self):
        m = self.failed("t3_g", status="error")
        with mock.patch.object(ingest, "fetch_gallery_images",
                               return_value=[("m1", ".jpg"), ("m2", ".png")]):
            self.full(m, row("t3_g", *self.GALLERY, is_gallery=True))
        self.assertEqual(sorted(m), ["t3_g_1", "t3_g_2"])

    def test_an_error_entry_whose_gallery_cannot_be_read_is_kept(self):
        m = self.failed("t3_g", status="error")
        with mock.patch.object(ingest, "fetch_gallery_images",
                               side_effect=redditclient.RedditFetchError("boom")):
            self.full(m, row("t3_g", *self.GALLERY, is_gallery=True))
        self.assertEqual((m["t3_g"]["status"], m["t3_g"]["reason"], m["t3_g"]["title"]),
                         ("error", "gallery_fetch_failed", "Old title"))

    def test_a_post_that_is_now_a_video_becomes_skipped(self):
        m = self.failed()
        self.full(m, row("t3_a", "https://v.redd.it/x", "v.redd.it"))
        self.assertEqual((m["t3_a"]["status"], m["t3_a"]["skip_reason"]), ("skipped", "video_post"))

    def test_a_failed_gallery_image_stores_its_url(self):
        import requests

        def download(url, dest):
            if "m2" in url:
                raise requests.RequestException("nope")
            self._download(url, dest)

        m = {}
        with mock.patch.object(ingest, "fetch_gallery_images",
                               return_value=[("m1", ".jpg"), ("m2", ".png")]), \
                mock.patch.object(ingest, "download_image", side_effect=download), \
                self.pages([row("t3_g", *self.GALLERY, is_gallery=True)]):
            self.walk(m)
        self.assertEqual((m["t3_g_2"]["status"], m["t3_g_2"]["image_url"]),
                         ("download_failed", "https://i.redd.it/m2.png"))

    def test_only_the_failed_gallery_images_are_downloaded_from_the_stored_url(self):
        siblings = {f"t3_g_{i}": {"post_id": "t3_g", "image_index": i, "status": s}
                    for i, s in ((1, "archived"), (3, "rejected"))}
        m = {**{k: dict(v) for k, v in siblings.items()},
             **self.failed("t3_g_2", "t3_g", image_index=2, crosspost_root_subreddit="Root",
                           image_url="https://i.redd.it/m2.png")}
        with mock.patch.object(ingest, "fetch_gallery_images") as gallery_page:
            counts = self.full(m, row("t3_g", *self.GALLERY, is_gallery=True))
        gallery_page.assert_not_called()
        self.assertEqual(self.downloaded, ["https://i.redd.it/m2.png"])
        entry = m["t3_g_2"]
        self.assertEqual((entry["status"], Path(entry["local_path"]).name, entry["image_index"],
                          entry["title"], entry["crosspost_root_subreddit"]),
                         ("pending_review", "t3_g_2.png", 2, "Old title", "Root"))
        self.assertNotIn("reason", entry)
        self.assertEqual({k: m[k] for k in siblings}, siblings)
        self.assertEqual(counts["downloaded"], 1)

    def test_a_gallery_image_that_fails_again_only_changes_its_reason(self):
        m = self.failed("t3_g_2", "t3_g", image_index=2, image_url="https://i.redd.it/m2.png")
        want = {**m["t3_g_2"], "reason": "gone"}
        with mock.patch.object(ingest, "download_image", side_effect=OSError("gone")):
            self.full(m, row("t3_g", *self.GALLERY, is_gallery=True))
        self.assertEqual(m, {"t3_g_2": want})

    def test_a_gallery_image_without_a_stored_url_is_left_alone_and_logged(self):
        m = self.failed("t3_g_2", "t3_g", image_index=2)
        want = {"t3_g_2": dict(m["t3_g_2"])}
        with mock.patch.object(ingest, "fetch_gallery_images") as gallery_page:
            self.full(m, row("t3_g", *self.GALLERY, is_gallery=True))
        gallery_page.assert_not_called()
        self.assertEqual((m, self.downloaded), (want, []))
        self.assertIn("t3_g_2", self.err)
        self.assertIn("no stored image address", self.err)

    def test_a_link_that_is_never_an_image_settles(self):
        page = self.not_an_image()
        m = {}
        with mock.patch.object(ingest, "download_image", side_effect=page) as download:
            with self.pages(rows("t3_a")), contextlib.redirect_stderr(io.StringIO()):
                self.walk(m)
            self.assertEqual((m["t3_a"]["status"], m["t3_a"]["not_image_tries"]), ("download_failed", 1))
            self.assertIn("web page", m["t3_a"]["reason"])
            for _ in range(10):
                self.full(m, row("t3_a"))
        self.assertEqual(download.call_count, ingest.MAX_NOT_IMAGE_TRIES)
        self.assertEqual(ingest.MAX_NOT_IMAGE_TRIES, 5)
        self.assertEqual(m["t3_a"]["status"], "download_failed")

    @staticmethod
    def not_an_image():
        from imagefetch import DownloadRefused
        return DownloadRefused("the link returned a web page, not an image", permanent=True)

    def test_network_errors_never_count_and_success_clears_the_count(self):
        m = self.failed(not_image_tries=3)
        with mock.patch.object(ingest, "download_image", side_effect=OSError("offline")):
            for _ in range(8):
                self.full(m, row("t3_a"))
        self.assertEqual(m["t3_a"]["not_image_tries"], 3)
        self.full(m, row("t3_a"))
        self.assertEqual(m["t3_a"]["status"], "pending_review")
        self.assertNotIn("not_image_tries", m["t3_a"])

    def test_a_settled_gallery_image_is_not_tried_again(self):
        m = self.failed("t3_g_2", "t3_g", image_index=2, image_url="https://i.redd.it/2.jpg", not_image_tries=5)
        self.full(m, row("t3_g", *self.GALLERY))
        self.assertEqual(self.downloaded, [])

    def test_an_invalid_post_id_is_reported_and_the_rest_are_filed(self):
        bad = {**row("t3_a"), "post_id": "t3_../../x"}
        m = {}
        with self.pages([bad, row("t3_b")]), contextlib.redirect_stderr(io.StringIO()) as err:
            self.walk(m)
        self.assertEqual(list(m), ["t3_b"])
        self.assertIn("invalid id", err.getvalue())

    def test_the_extension_comes_from_the_path(self):
        m = {}
        with self.pages([row("t3_a", "https://i.redd.it/a.png?x=1#b.exe"),
                         row("t3_b", "https://i.redd.it/b.php")]):
            self.walk(m)
        self.assertEqual([Path(e["local_path"]).name for e in m.values()], ["t3_a.png", "t3_b.jpg"])

    def test_every_other_status_is_left_alone(self):
        m = {f"t3_{s}": {"post_id": f"t3_{s}", "status": s}
             for s in ("pending_review", "approved", "archived", "rejected", "skipped")}
        before = {k: dict(v) for k, v in m.items()}
        self.full(m, *rows(*m))
        self.assertEqual((m, self.downloaded), (before, []))

    def test_a_normal_walk_does_not_retry(self):
        m = self.failed()
        before = {k: dict(v) for k, v in m.items()}
        with self.pages(rows("t3_new", "t3_a")):
            self.walk(m)
        self.assertEqual(m["t3_a"], before["t3_a"])

    def test_a_post_listed_twice_is_retried_once(self):
        with mock.patch.object(ingest, "download_image", side_effect=OSError("x")) as download:
            self.full(self.failed(), row("t3_a"), row("t3_a"))
        self.assertEqual(download.call_count, 1)

    def test_an_interrupted_walk_also_retries(self):
        ingest._mark_walk_unfinished()
        m = self.failed()
        with self.pages(rows("t3_a")):
            self.walk(m)
        self.assertEqual(m["t3_a"]["status"], "pending_review")


class AuthMessageTest(unittest.TestCase):
    def test_the_three_messages(self):
        expired = sl.auth_message(sl.SavedAuthError("x"), USER)
        self.assertIn("expired", expired)
        other = sl.auth_message(sl.SavedAuthError("x", True, "Someone"), USER)
        self.assertIn(f"different account than {USER}", other)
        self.assertIn("Someone", other)
        same = sl.auth_message(sl.SavedAuthError("x", True, USER.lower()), USER)
        self.assertNotIn("different account", same)


if __name__ == "__main__":
    unittest.main()
