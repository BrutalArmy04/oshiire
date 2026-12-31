"""Text from Reddit shown in gr.Markdown: always literal, never rendered.

The helpers on their own, then the real Review, Manage and Resolve builders with
a hostile post, in a sandbox.

    python -m unittest tests.test_mdsafe
"""
import html
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from manifest import display_permalink  # noqa: E402
from mdsafe import md_code, md_text, permalink_md  # noqa: E402
from safety_case import SafetyCase, make_entry  # noqa: E402

EVIL = ('![x](https://evil.example/a.png) <img src="https://evil.example/b.png"> '
        '[click](https://evil.example) <div style="position:fixed">x</div> '
        '$$x^2$$ **b** `c` <Sensei> <3')


class TextTest(unittest.TestCase):
    def test_nothing_is_left_that_could_be_syntax(self):
        for text in (EVIL, "<b>x</b>", "![x](https://e.example/a.png)", "[x](y)", "$$x$$ $y$ \\(z\\)",
                     "`code` ``more``", "# head", "- item", "1. item", "a | b", "~~x~~", "https://e.example",
                     "<Sensei> <3", "&lt;b&gt; &amp;", "a_b_c *d*"):
            with self.subTest(text=text):
                out = md_text(text)
                self.assertNotRegex(re.sub(r"&#\d+;", "", out), r"[^\w\s]")
                self.assertEqual(html.unescape(out), text)  # and it reads the same

    def test_line_breaks_cannot_start_a_block(self):
        self.assertEqual(md_text("a\n\n# b\r\n- c\u2028d"), "a &#35; b &#45; c d")

    def test_none_empty_numbers_and_japanese(self):
        self.assertEqual((md_text(None), md_text(""), md_text(3)), ("", "", "3"))
        self.assertEqual(md_text("初音ミク é"), "初音ミク é")

    def test_never_escaped_twice(self):
        once = md_text(EVIL)
        self.assertEqual(md_text(once), once)
        self.assertEqual(md_code(once), f"<code>{once}</code>")
        self.assertEqual(md_code(md_code("a_b")), md_code("a_b"))

    def test_code_with_backticks(self):
        out = md_code("a`b``c</code><img>")
        self.assertNotIn("`", out)
        self.assertEqual(out.count("<"), 2)  # only our own <code> and </code>
        self.assertEqual(html.unescape(out), "<code>a`b``c</code><img></code>")


class PermalinkTest(unittest.TestCase):
    def test_reddit_links_become_links(self):
        for url in ("https://www.reddit.com/r/S/comments/a/t/", "http://old.reddit.com/r/S/",
                    "https://reddit.com/r/S/"):
            with self.subTest(url=url):
                self.assertRegex(permalink_md(url),
                                 r"^\[[^\]]+\]\(https?://www\.reddit\.com/r/S/[^()]*\)$")

    def test_parentheses_are_encoded(self):
        out = permalink_md("https://www.reddit.com/r/S/a_(b)/")
        self.assertTrue(out.endswith("(https://www.reddit.com/r/S/a_%28b%29/)"), out)

    def test_nothing_in_a_link_can_end_it(self):
        for tail in ("a) ![x](https://evil.example/a.png", "a b", 'a "t"', "a<img>", "a\\", "a$$b$$", "a`b`"):
            with self.subTest(tail=tail):
                target = permalink_md("https://www.reddit.com/r/S/" + tail).split("](", 1)[1]
                self.assertRegex(target, r'^[^\s()<>"`\\$]*\)$')

    def test_everything_else_is_plain_text(self):
        for url in ("javascript:alert(1)", "https://evil.example/r/S/", "ftp://www.reddit.com/x",
                    "https://www.reddit.com.evil.example/", "https://notreddit.com/",
                    "https://www.reddit.com@evil.example/", "https://www.reddit.com:bad/x",
                    "https://[oops", "//www.reddit.com/x", "/r/S/", "data:text/html,x"):
            with self.subTest(url=url):
                self.assertNotIn("](", permalink_md(url))
                self.assertEqual(html.unescape(permalink_md(url)), url)

    def test_none_and_empty(self):
        self.assertEqual([permalink_md(None), permalink_md("")], ["(no link)"] * 2)

    def test_a_bad_port_does_not_crash_the_display_helper(self):
        url = "https://old.reddit.com:bad/x"
        self.assertEqual(display_permalink(url), url)


class HostileCase(SafetyCase):
    FIELDS = {"title": EVIL, "subreddit": "<img src=x>", "permalink": "javascript:alert(1)"}

    def entries(self):
        return {"t3_p1": make_entry(1, **self.FIELDS)}

    def assert_literal(self, text):
        self.assertTrue(text)
        for bad in ("<img", "<div", "<Sensei", "![", "$$", "](https://evil", "](javascript", "**b**", "`c`"):
            self.assertNotIn(bad, text)


class ReviewPageTest(HostileCase):
    def entries(self):
        first = make_entry(1, **self.FIELDS, backfill_uncertain=True, backfill_match_distance=9,
                           backfill_match_path="a`b/" + EVIL)
        twin = make_entry(2, **self.FIELDS, status="approved")
        twin["phash"] = first["phash"]  # the same artwork, so the banner names it
        return {"t3_p1": first, "t3_p2": twin}

    def test_the_page(self):
        r = self.review
        render = self.quiet(r._render_current)
        for box in (r.title_md, r.meta_md, r.dup_md):
            self.assert_literal(render[box])
        self.assertIn(EVIL, html.unescape(render[r.title_md]))
        self.assertIn("**Subreddit:** r/", render[r.meta_md])  # our own formatting stays
        banner = html.unescape(render[r.dup_md])
        self.assertIn("**Duplicate**", banner)
        self.assertEqual(banner.count(EVIL), 2)
        self.assertEqual(self.on_disk()["t3_p1"]["title"], EVIL)  # stored as it was

    def test_missing_fields(self):
        r = self.review
        r.manifest["t3_p1"].update(title=None, permalink=None, subreddit=None, franchise=[])
        self.assertIn("(no link)", self.quiet(r._render_current)[r.meta_md])

    def test_hints_and_the_character_question(self):
        r = self.review
        hint = r._franchise_validation_md([EVIL])
        self.assert_literal(hint)
        self.assertIn("**Doesn't match a known franchise:**", hint)
        self.assert_literal(r._character_validation_md([EVIL], ["Moon Saga"]))
        render = self.accept(characters=EVIL, franchise="Moon Saga")
        self.assertEqual(r.pending_accept["stage"], "subreddit")
        self.assert_literal(render[r.map_prompt_md])
        render = self.do("map_prompt_confirm", "once")
        self.assert_literal(render[r.char_alias_md])
        self.assertEqual(render[r.char_alias_new_folder_box], EVIL)  # a textbox is not escaped

    def test_the_code_question(self):
        # A name no code can be made from, so it asks.
        question = self.review._known_series_code("![初音]($$)")[1]
        self.assert_literal(question)
        self.assertIn("![初音]($$)", html.unescape(question))

    def test_the_undo_message(self):
        self.accept()
        if self.review.pending_accept is not None:
            self.do("map_prompt_confirm", "once")
        self.review.manifest["t3_p1"]["status"] = "archived"
        text = self.header(self.do("undo"))
        self.assert_literal(text)
        self.assertIn(EVIL, html.unescape(text))


class ManageMessagesTest(HostileCase):
    def test_names_are_literal_and_our_bold_stays(self):
        r = self.review
        status = r.on_fa_save(EVIL, "Sun Port", False, None)[r.fa_status_md]
        self.assert_literal(status)
        self.assertRegex(status, r"Saved \*\*.+\*\* → \*\*Sun Port\*\*")
        for text in (r._settings_extras_md({"a`b": EVIL}), r._new_entry_status(EVIL, "x"),
                     r._still_to_move_md(EVIL, "a`b", "c"), r._ca_render(status="", key_text=EVIL)
                     [r.ca_count_md], r._fa_caution(EVIL, False)):
            self.assert_literal(text)


class ResolvePageTest(HostileCase):
    FIELDS = {**HostileCase.FIELDS, "status": "approved", "franchise": [EVIL], "character_guess": [EVIL]}

    def test_the_page(self):
        out = self.quiet(self.resolve._render_current)
        title, meta = out[4], out[5]
        self.assert_literal(title)
        self.assert_literal(meta)
        self.assertIn(EVIL, html.unescape(title))
        for label in ("**Franchise:** ", "**Flag:** "):
            self.assertIn(label, meta)

    def test_the_alternate_name_question(self):
        self.resolve.pending_alias = {"id": 1, "variant": EVIL, "canonical": EVIL, "code": "X",
                                      "post_id": "t3_p1"}
        self.addCleanup(setattr, self.resolve, "pending_alias", None)
        self.assert_literal(self.resolve._learn_prompt_md())

    def test_the_character_line(self):
        self.resolve.manifest["t3_p1"]["franchise"] = ["Moon Saga"]
        self.quiet(self.resolve._recompute)
        self.assert_literal(self.quiet(self.resolve._render_current)[14])


if __name__ == "__main__":
    unittest.main()
