"""is_login_wall: which pages count as Reddit's login page, and its four callers.

redditclient.get is mocked everywhere; nothing here makes a request.

    python -m unittest tests.test_login_wall
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backfill
import calibrate
import ingest
import redditclient
import savedlisting
import useragent
from listing_fixture import LOGOUT, FakeResponse, page, thing

SLUG_URL = "https://old.reddit.com/r/S/comments/abc/login_screen_art/"
WALL_URL = "https://old.reddit.com/login?dest=https%3A%2F%2Fold.reddit.com%2Fx&reason=lor2"
MARKERS = ("Log in to use old Reddit", "<a href='/x?reason=lor2'>")


class UrlTest(unittest.TestCase):
    def test_the_login_page(self):
        for url in (WALL_URL, "https://old.reddit.com/login", "https://old.reddit.com/login/",
                    "https://www.reddit.com/login/?dest=x", "https://old.reddit.com/?a=1&reason=lor2"):
            with self.subTest(url=url):
                self.assertTrue(useragent.is_login_wall(url, ""))
                self.assertTrue(useragent.is_login_wall(url, LOGOUT))

    def test_urls_that_only_mention_login(self):
        for url in (SLUG_URL, "https://old.reddit.com/r/S/comments/abc/login/",
                    "https://old.reddit.com/r/login/", "https://old.reddit.com/loginart",
                    "https://old.reddit.com/r/S/comments/abc/reason=lor2/",
                    "https://old.reddit.com/x?reason=lor22", "https://[bad", "", None):
            with self.subTest(url=url):
                self.assertFalse(useragent.is_login_wall(url, "<p>a post</p>"))


class BodyTest(unittest.TestCase):
    def test_markers_count_only_without_the_logout_marker(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                self.assertTrue(useragent.is_login_wall("", marker))
                self.assertFalse(useragent.is_login_wall("", marker + LOGOUT))

    def test_there_is_one_logout_marker_definition(self):
        self.assertIs(savedlisting.has_logout_marker, useragent.has_logout_marker)


class CallersTest(unittest.TestCase):
    """Each caller accepts a logged-in page at a login-ish slug whose text quotes
    the wall, and still refuses the real wall."""

    def setUp(self):
        self.good = page([thing("t3_abc", "https://i.redd.it/a.jpg", "i.redd.it",
                                title=MARKERS[0])])

    def call(self, fn, text, url):
        with mock.patch.object(redditclient, "get", return_value=FakeResponse(text, url=url)), \
                mock.patch.object(redditclient, "raise_for_status"):
            return fn()

    def test_all_four(self):
        listing = savedlisting.listing_url("TestUser")
        for name, fn, wall in (
            ("ingest", lambda: ingest.fetch_gallery_images(SLUG_URL), useragent.RedditAuthWall),
            ("backfill", lambda: backfill.fetch_post_html("abc"), useragent.RedditAuthWall),
            ("calibrate", lambda: calibrate.fetch_post_html("abc"), useragent.RedditAuthWall),
            ("savedlisting", lambda: savedlisting.fetch_page(listing), savedlisting.SavedAuthError),
        ):
            with self.subTest(caller=name):
                self.call(fn, self.good, SLUG_URL)
                with self.assertRaises(wall):
                    self.call(fn, "<form></form>", WALL_URL)


if __name__ == "__main__":
    unittest.main()
