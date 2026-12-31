"""Resolve: the same page checks, folders that get made, and flags that really clear."""
import html
import unittest
from pathlib import Path
from unittest import mock

from safety_case import SafetyCase, make_entry

STATUS, UNDO = 0, None


class ResolveCase(SafetyCase):
    FLAGS = {}

    def entries(self):
        return {f"t3_p{n}": make_entry(n, status="approved", **f) for n, f in enumerate(self.FLAGS, 1)}

    def shown(self):
        row = self.resolve._current_row()
        return row and (row["post_id"], row["flag_reason"])


class FoldersTest(ResolveCase):
    FLAGS = [{"franchise": ["Gone Folder"]}, {"franchise": ["Brand New"]},
             {"franchise": ["Moon Saga"], "character_guess": ["Selene"]}]

    def setUp(self):
        super().setUp()
        self.review.layout["franchises"]["Gone Folder"] = {"style": "flat"}
        self.review.resolve.save_layout(self.review.layout)
        self.restart()

    def go_to(self, key):
        self.resolve.current_index = [r["post_id"] for r in self.resolve.rows].index(key)

    def test_a_missing_folder_is_shown_made_and_undone(self):
        self.go_to("t3_p1")
        self.assertEqual(self.shown(), ("t3_p1", "missing_directory"))
        out = self.quiet(self.resolve._render_current)
        self.assertTrue(any(isinstance(v, str) and str(self.tmp / "archive" / "Gone Folder") in html.unescape(v) for v in out))
        self.solve("create_missing_folder")
        self.assertTrue(Path("archive/Gone Folder").is_dir())
        self.assertNotIn("t3_p1", [r["post_id"] for r in self.resolve.rows])
        self.solve("undo")
        self.assertFalse(Path("archive/Gone Folder").exists())
        self.assertIn("t3_p1", [r["post_id"] for r in self.resolve.rows])
        self.go_to("t3_p1")
        self.solve("create_missing_folder")
        Path("archive/Gone Folder/x.png").write_bytes(b"x")
        self.solve("undo")
        self.assertTrue(Path("archive/Gone Folder/x.png").exists())

    def test_creating_a_series_or_character_makes_its_folder(self):
        self.go_to("t3_p2")
        self.solve("create_new_folder", "Brand New", "flat")
        self.assertTrue(Path("archive/Brand New").is_dir())
        self.go_to("t3_p3")
        self.solve("create_character_folder", "Selene")
        self.assertTrue(Path("archive/Moon Saga/Selene").is_dir())

    def test_an_unreachable_archive_refuses_and_is_never_created(self):
        self.go_to("t3_p2")
        gone = self.tmp / "not-mounted"
        self.resolve.archive_dir = gone
        self.quiet(self.resolve._recompute)
        self.assertNotIn("missing_directory", [r["flag_reason"] for r in self.resolve.rows])
        before = self.config_bytes()
        self.go_to("t3_p2")
        self.assertIn("isn't reachable",
                      html.unescape(self.solve("create_new_folder", "Brand New", "flat")[STATUS]))
        self.assertEqual(self.config_bytes(), before)
        self.assertFalse(gone.exists())

    def test_the_character_folders_tab_makes_folders_too(self):
        r = self.review
        self.quiet(r.on_series_create, "Tab Series", "flat")
        self.assertTrue(Path("archive/Tab Series").is_dir())
        r.archive_dir = self.tmp / "not-mounted"
        render = self.quiet(r.on_series_create, "Tab Series Two", "flat")
        self.assertIn("Tab Series Two", self.on_disk("layout.json")["franchises"])
        self.assertIn("wasn't created", str(render))
        self.assertFalse((self.tmp / "not-mounted").exists())

    def test_a_failed_save_leaves_no_folder_behind(self):
        self.go_to("t3_p2")
        before = self.config_bytes()
        with self.failing(self.resolve, "save_layout"):
            self.assertIn("Nothing was changed", self.solve("create_new_folder", "Brand New", "flat")[STATUS])
        self.assertFalse(Path("archive/Brand New").exists())
        self.assertEqual(self.config_bytes(), before)
        self.assertNotIn("Brand New", self.resolve.layout["franchises"])


class ShortnameLoopTest(ResolveCase):
    FLAGS = [{"franchise": ["Homeless Series"]}, {"franchise": ["Homeless Series"]}]

    def test_saving_a_code_clears_the_flag_and_undo_brings_it_back(self):
        layout = self.on_disk("layout.json")
        self.assertEqual(self.shown(), ("t3_p1", "no_folder_alias"))
        self.solve("save_shortname", "HS")
        self.assertIsNone(self.shown())
        self.solve("undo")
        self.assertEqual(self.on_disk("layout.json"), layout)
        self.assertEqual(self.shown(), ("t3_p1", "no_folder_alias"))
        self.assertEqual(Path("known_series_names.txt").read_text(encoding="utf-8"), "TK = Taken Kingdom\n")

    def test_picking_a_series_clears_the_flag(self):
        self.solve("use_existing_shortname", "TK")
        self.assertIsNotNone(self.resolve.pending_alias)
        self.solve("learn_save")
        self.assertIsNone(self.shown())
        self.solve("undo")
        self.assertEqual(self.shown(), ("t3_p1", "no_folder_alias"))

    def test_just_this_image_changes_only_this_image(self):
        config = self.config_bytes()
        self.solve("use_existing_shortname", "TK")
        self.solve("learn_skip")
        self.assertEqual(self.shown(), ("t3_p2", "no_folder_alias"))
        self.assertEqual(self.config_bytes(), config)


class QuestionAndPageTest(ResolveCase):
    FLAGS = [{"franchise": ["Homeless Series"]}, {"franchise": ["Moon Saga"], "character_guess": ["Selene"]}]
    ACTIONS = (("use_existing_shortname", "TK"), ("map_existing_folder", "Sun Port"),
               ("create_new_folder", "N", "flat"), ("route_unknown_sauce",), ("route_artist_original",),
               ("create_character_folder", "N"), ("map_character_alias", "Luna"), ("route_group",),
               ("send_back_to_review",), ("save_shortname", "N"), ("create_missing_folder",))

    def test_an_open_question_blocks_everything_else_and_undo_cancels_it(self):
        self.solve("use_existing_shortname", "TK")
        before, question = self.everything(), self.resolve.pending_alias
        for name, *args in self.ACTIONS:
            with self.subTest(action=name):
                self.assertIn("alternate-name question", self.solve(name, *args)[STATUS])
                self.assertEqual(self.resolve.pending_alias, question)
        self.assertIn("Cancelled", self.solve("undo")[STATUS])
        self.assertIsNone(self.resolve.pending_alias)
        self.assertEqual(self.everything(), before)

    def test_the_answer_never_reaches_another_image(self):
        self.solve("use_existing_shortname", "TK")
        page, before = self.resolve.page_token(), self.config_bytes()
        self.resolve.manifest["t3_p1"]["status"] = "pending_review"  # Review took it back
        self.resolve.save_manifest(self.resolve.manifest)
        self.assertIn("out of date", self.solve("learn_save", page=page)[STATUS])
        self.assertEqual(self.config_bytes(), before)

    def test_out_of_date_pages_and_running_jobs(self):
        old = self.resolve.page_token()
        self.solve("route_unknown_sauce")
        before = self.everything()
        for name, *args in self.ACTIONS + (("learn_save",), ("learn_skip",), ("undo",)):
            with self.subTest(action=name):
                self.assertIn("out of date", self.solve(name, *args, page=old)[STATUS])
                with mock.patch.object(self.resolve.jobs, "running", return_value="Ingest"):
                    self.assertIn("A job is running", self.solve(name, *args)[STATUS])
                self.assertEqual(self.everything(), before)

    def test_undo_refuses_an_image_changed_since(self):
        self.solve("route_unknown_sauce")
        self.resolve.manifest["t3_p1"]["status"] = "archived"
        self.assertIn("left it alone", self.solve("undo")[STATUS])
        self.assertEqual(self.resolve.manifest["t3_p1"]["archive_override"], "unknown_source")
        self.assertIsNone(self.resolve.last_action)

    def test_review_and_resolve_open_together_see_each_others_saves(self):
        self.solve("send_back_to_review")
        self.quiet(self.review._reload_from_disk)
        self.assertEqual(self.current(), "t3_p1")
        page = self.resolve.page_token()
        self.accept("Luna", "Moon Saga")
        self.solve("route_group", page=page)
        disk = self.on_disk()
        self.assertEqual(disk["t3_p1"]["status"], "approved")
        self.assertEqual(disk["t3_p1"]["franchise"], ["Moon Saga"])


if __name__ == "__main__":
    unittest.main()
