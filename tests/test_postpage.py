"""postpage.py: gallery tiles in both forms, images in a text post, and how
ingest, backfill and calibrate each use them. No network, no files.

    python -m unittest tests.test_postpage
"""
import ast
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
import postpage
import redditclient
from listing_fixture import LOGOUT, FakeResponse
from post_page_fixture import (
    POST, collapsed_expando, collapsed_gallery, gallery_markup, image_link,
    inline_expando, post_page, preview_url, text_post, tile,
)

PERMALINK = f"https://www.reddit.com/r/SomeSub/comments/{POST}/a_title/"
TWO = [("img1", ".jpg"), ("img2", ".png")]
TWO_URLS = ["https://i.redd.it/img1.jpg", "https://i.redd.it/img2.png"]


def two_tiles(second_owner=POST, listed=("img1", "img2")):
    return gallery_markup([tile("img1"), tile("img2", ".png", second_owner)], listed)


def fetch(html):
    with mock.patch.object(redditclient, "get",
                           return_value=FakeResponse(html + LOGOUT, url=PERMALINK)), \
            mock.patch.object(redditclient, "raise_for_status"):
        return ingest.fetch_gallery_images(PERMALINK)


class GalleryTest(unittest.TestCase):
    def assert_refused(self, html):
        with self.assertRaises(postpage.GalleryParseError):
            postpage.gallery_images(html, POST)
        with self.assertRaises(ingest.GalleryParseError):
            fetch(html)
        self.assertEqual(backfill.extract_images(html, POST, PERMALINK),
                         ("dead", [], "gallery_parse_error"))
        self.assertEqual(calibrate.extract_image_url(html, POST, PERMALINK), (None, True))

    def test_both_forms_in_all_three_callers(self):
        for form in (inline_expando, collapsed_expando):
            with self.subTest(form=form.__name__):
                html = post_page(form(two_tiles()))
                self.assertEqual(postpage.gallery_images(html, POST), TWO)
                self.assertEqual(fetch(html), TWO)
                self.assertEqual(backfill.extract_images(html, POST, PERMALINK),
                                 ("gallery", TWO_URLS, None))
                self.assertEqual(calibrate.extract_image_url(html, POST, PERMALINK),
                                 (TWO_URLS[0], True))

    def test_the_collapsed_form_has_no_tile_in_the_raw_page(self):
        self.assertIsNone(postpage.GALLERY_TILE_RE.search(collapsed_gallery()))

    def test_the_raw_match_wins_and_the_parser_is_not_used(self):
        html = post_page(inline_expando(two_tiles()) + collapsed_expando(
            gallery_markup([tile("other")], ["other"])))
        with mock.patch.object(postpage, "_parse_post", side_effect=AssertionError):
            self.assertEqual(postpage.gallery_images(html, POST), TWO)

    def test_a_tile_from_another_post(self):
        self.assert_refused(post_page(collapsed_expando(two_tiles(second_owner="zzz999"))))

    def test_a_tile_that_names_no_post(self):
        self.assert_refused(post_page(collapsed_expando(
            two_tiles().replace(f'data-id36="{POST}"', ""))))

    def test_a_mismatched_media_list(self):
        for listed in (("img1", "img2", "img3"), ("img1",), ("img2", "img1"), ()):
            with self.subTest(listed=listed):
                self.assert_refused(post_page(collapsed_expando(two_tiles(listed=listed))))

    def test_a_tile_the_regex_cannot_read_refuses_the_whole_gallery(self):
        broken = two_tiles().replace("https://preview.redd.it/img2", "https://elsewhere/img2")
        self.assert_refused(post_page(collapsed_expando(broken)))

    def test_collapsed_tiles_only_in_the_comments(self):
        # Even with this post's own id on them.
        for unclosed in (False, True):
            with self.subTest(unclosed_div=unclosed):
                self.assert_refused(post_page(comments=collapsed_expando(two_tiles()),
                                              unclosed_div=unclosed))

    def test_a_page_without_gallery_markup_is_empty_not_an_error(self):
        self.assertEqual(postpage.gallery_images(post_page(), POST), [])
        self.assertEqual(fetch(post_page()), [])
        self.assertEqual(backfill.extract_images(post_page(), POST, PERMALINK),
                         ("dead", [], "gallery_no_images"))

    def test_ingest_finds_the_post_id_in_its_permalinks(self):
        for link in (PERMALINK, f"https://old.reddit.com/comments/{POST}/",
                     f"https://www.reddit.com/gallery/{POST}"):
            self.assertEqual(ingest._bare_id(link), POST)
        self.assertEqual(ingest._bare_id("https://www.reddit.com/"), "")


class TextPostTest(unittest.TestCase):
    A, B = preview_url("aaa"), preview_url("bbb", ".png")

    def extract(self, html):
        return backfill.extract_images(html, POST, PERMALINK)

    def test_one_image_is_a_single_post(self):
        self.assertEqual(self.extract(text_post("<p>hi</p>" + image_link(self.A))),
                         ("single", ["https://i.redd.it/aaa.jpg"], None))

    def test_several_are_a_gallery_in_body_order_without_repeats(self):
        body = image_link(self.B) + image_link(self.A) + image_link(self.B)
        self.assertEqual(self.extract(text_post(body)),
                         ("gallery", ["https://i.redd.it/bbb.png", "https://i.redd.it/aaa.jpg"], None))

    def test_no_images(self):
        others = (image_link("https://example.com/x.jpg")
                  + image_link("https://preview.redd.it.example.com/x.jpg")
                  + image_link("https://example.com/?u=https://i.redd.it/x.jpg")
                  + image_link("https://i.redd.it/x.mp4")
                  + image_link("https://i.redd.it/")
                  + f"<p>{self.A}</p>")
        for body in ("", "<p>[removed]</p>", others):
            with self.subTest(body=body[:20]):
                self.assertEqual(self.extract(text_post(body)), ("dead", [], "no_image"))

    def test_a_captioned_link_only(self):
        self.assertEqual(self.extract(text_post(image_link(self.A, "my drawing"))),
                         ("single", ["https://i.redd.it/aaa.jpg"], None))

    def test_one_plain_and_one_captioned(self):
        for body in (image_link(self.B) + image_link(self.A, "my drawing"),
                     image_link(self.B, "my drawing") + image_link(self.A)):
            with self.subTest(body=body[-30:]):
                self.assertEqual(self.extract(text_post(body)), (
                    "gallery", ["https://i.redd.it/bbb.png", "https://i.redd.it/aaa.jpg"], None))

    def test_the_same_image_linked_twice(self):
        full = "https://i.redd.it/aaa.jpg"
        for again in (image_link(self.A), image_link(self.A, "my drawing"),
                      image_link(preview_url("aaa", width=1080)), image_link(full, "full size"),
                      image_link(preview_url("a-title-v0-aaa"))):
            with self.subTest(again=again):
                self.assertEqual(self.extract(text_post(image_link(self.A) + again)),
                                 ("single", [full], None))

    def test_every_form_of_image_link(self):
        for url, want in (("https://i.redd.it/aaa.jpg", "aaa.jpg"),
                          ("https://i.redd.it/aaa.PNG?x=1", "aaa.png"),
                          ("http://i.redd.it/aaa.webp", "aaa.webp"),
                          (preview_url("a-long-title-v0-aaa", ".jpeg"), "aaa.jpeg")):
            with self.subTest(url=url):
                self.assertEqual(self.extract(text_post(image_link(url, "here"))),
                                 ("single", [f"https://i.redd.it/{want}"], None))

    def test_an_image_link_only_in_the_comments(self):
        for text in (None, "my drawing"):
            for unclosed in (False, True):
                with self.subTest(text=text, unclosed_div=unclosed):
                    html = text_post("<p>hi</p>", comments=image_link(self.A, text),
                                     unclosed_div=unclosed)
                    self.assertEqual(self.extract(html), ("dead", [], "no_image"))

    def test_the_comments_add_nothing_to_the_post(self):
        html = text_post(image_link(self.A), comments=image_link(self.B))
        self.assertEqual(self.extract(html), ("single", ["https://i.redd.it/aaa.jpg"], None))

    def test_only_text_posts_are_read_this_way(self):
        html = post_page(url="https://v.redd.it/xyz", domain="v.redd.it",
                         expando=image_link(self.A))
        self.assertEqual(self.extract(html), ("dead", [], "no_image"))


class ModuleTest(unittest.TestCase):
    def test_stdlib_only(self):
        tree = ast.parse((REPO / "src" / "postpage.py").read_text(encoding="utf-8"))
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertLessEqual({n.split(".")[0] for n in names}, sys.stdlib_module_names)

    def test_the_tile_regex_is_defined_once(self):
        owners = [p.name for p in (REPO / "src").glob("*.py")
                  if "GALLERY_TILE_RE =" in p.read_text(encoding="utf-8")]
        self.assertEqual(owners, ["postpage.py"])


if __name__ == "__main__":
    unittest.main()
