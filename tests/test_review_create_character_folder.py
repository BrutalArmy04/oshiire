"""Review's "Create a new folder" in the character-name panel, and shared folder-name validation."""
import html
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import archive  # noqa: E402
from review_sandbox import ReviewSandbox  # noqa: E402
from safety_case import LAYOUT, SafetyCase, make_entry  # noqa: E402


EXTRA_LAYOUT = {
    **LAYOUT,
    "franchises": {
        "Moon Saga": {"style": "nested", "characters": ["Luna", "Hu Tao", "Shinobu Kuki"]},
        "Sun Port": {"style": "flat"},
        "Empty Nest": {"style": "nested", "characters": []},
        "Empty Root": {"style": "nested", "characters": [], "fallback": "root"},
        "Root With Roster": {"style": "nested", "characters": ["Sera"], "fallback": "root"},
    },
}


class CreateFolderBase(SafetyCase):
    def setUp(self):
        super().setUp()
        for folder in (
            "Moon Saga/Hu Tao",
            "Moon Saga/Shinobu Kuki",
            "Empty Nest",
            "Empty Root",
            "Root With Roster/Sera",
        ):
            (Path("archive") / folder).mkdir(parents=True, exist_ok=True)
        self.write("layout.json", EXTRA_LAYOUT)
        self.restart()


class ReviewCreateCharacterFolderTest(CreateFolderBase):
    def entries(self):
        return {
            **super().entries(),
            "t3_p1": make_entry(1, subreddit="NewSub"),
            "t3_p2": make_entry(2, subreddit="MappedSub"),
        }

    def _open_character_panel(self, character="Selene", franchise="Moon Saga", map_choice="once"):
        render = self.accept(character, franchise)
        if (self.review.pending_accept or {}).get("stage") == "subreddit":
            render = self.do("map_prompt_confirm", map_choice)
        self.assertEqual((self.review.pending_accept or {}).get("stage"), "character")
        return render

    def test_panel_shows_prefilled_box_franchise_button_and_explanation(self):
        render = self._open_character_panel("Selene", "Moon Saga")
        r = self.review
        self.assertEqual(render[r.char_alias_new_folder_box], "Selene")
        self.assertEqual(render[r.char_alias_create_btn]["value"], "Create folder in Moon Saga")
        self.assertIn("Create folder in Moon Saga", render[r.char_alias_md])
        self.assertIn("Moon Saga/Selene/", render[r.char_alias_md])
        self.assertNotIn("<name>", render[r.char_alias_md])
        self.assertIn("Save alternate name", render[r.char_alias_md])
        self.assertEqual(render[r.char_alias_dropdown]["elem_classes"], [])
        self.assertEqual(render[r.char_alias_save_btn]["elem_classes"], [])

    def test_prompt_md_shows_real_path_with_tagged_name_and_no_html_placeholder(self):
        render = self._open_character_panel("Danica", "Moon Saga")
        md = render[self.review.char_alias_md]
        self.assertIn("Moon Saga/Danica/", md)
        self.assertNotIn("<name>", md)

        # Typing a different (refused) folder name keeps showing the tagged name's real path.
        render2 = self.do("character_alias_create", "CON")
        md2 = render2[self.review.char_alias_md]
        self.assertIn("Moon Saga/Danica/", md2)
        self.assertNotIn("<name>", md2)

    def test_create_with_tagged_name_creates_folder_updates_layout_and_routes(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene")
        self.assertTrue(Path("archive/Moon Saga/Selene").is_dir())
        disk_layout = self.on_disk("layout.json")
        self.assertIn("Selene", disk_layout["franchises"]["Moon Saga"]["characters"])
        self.assertEqual(disk_layout.get("character_aliases", {}), {})
        entry = self.on_disk()["t3_p1"]
        self.assertEqual(entry["status"], "approved")
        self.assertEqual(entry["character_guess"], ["Selene"])

        routed = archive.route_entry(entry, self.review.layout, self.review.shortname_entries, self.review.series_aliases)
        self.assertEqual((routed.action, routed.dest_dir), ("move", "Moon Saga/Selene"))
        future = make_entry(99, status="approved", franchise=["Moon Saga"], character_guess=["Selene"])
        future_routed = archive.route_entry(future, self.review.layout, self.review.shortname_entries, self.review.series_aliases)
        self.assertEqual((future_routed.action, future_routed.dest_dir), ("move", "Moon Saga/Selene"))

    def test_create_with_changed_name_saves_tagged_name_as_alternate(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene Prime")
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())
        disk_layout = self.on_disk("layout.json")
        self.assertIn("Selene Prime", disk_layout["franchises"]["Moon Saga"]["characters"])
        self.assertEqual(disk_layout["character_aliases"]["Moon Saga"]["Selene"], "Selene Prime")

        entry = self.on_disk()["t3_p1"]
        routed = archive.route_entry(entry, self.review.layout, self.review.shortname_entries, self.review.series_aliases)
        self.assertEqual((routed.action, routed.dest_dir), ("move", "Moon Saga/Selene Prime"))
        future = make_entry(99, status="approved", franchise=["Moon Saga"], character_guess=["Selene"])
        future_routed = archive.route_entry(future, self.review.layout, self.review.shortname_entries, self.review.series_aliases)
        self.assertEqual((future_routed.action, future_routed.dest_dir), ("move", "Moon Saga/Selene Prime"))

    def test_leading_and_trailing_spaces_are_trimmed_silently(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "  Selene  ")
        self.assertTrue(Path("archive/Moon Saga/Selene").is_dir())
        self.assertIn("Selene", self.on_disk("layout.json")["franchises"]["Moon Saga"]["characters"])

    def test_cancel_leaves_no_folder_and_no_setting(self):
        for how in ("cancel", "leave"):
            with self.subTest(how=how):
                before = self.everything()
                self._open_character_panel("Selene", "Moon Saga", map_choice="both")
                if how == "cancel":
                    self.do("undo")
                else:
                    self.quiet(self.review._nav_home_from_review, self.review.page_token())
                self.assertIsNone(self.review.pending_accept)
                self.assertFalse(Path("archive/Moon Saga/Selene").exists())
                self.assertEqual(self.everything(), before)

    def test_failed_manifest_save_rolls_back_removes_empty_folder_and_allows_retry(self):
        self._open_character_panel("Selene", "Moon Saga", map_choice="both")
        before = self.everything()
        with self.failing(self.review):
            render = self.do("character_alias_create", "Selene Prime")
        r = self.review
        self.assertIn("nothing was saved", self.header(render))
        self.assertFalse(Path("archive/Moon Saga/Selene Prime").exists())
        self.assertEqual(self.everything(), before)
        self.assertEqual(r.manifest["t3_p1"]["status"], "pending_review")
        self.assertEqual(render[r.character_box], "Selene")
        self.assertEqual(render[r.char_alias_new_folder_box], "Selene Prime")
        self.assertIsNotNone(r.pending_accept)

        # Retry succeeds and applies every setting once.
        self.do("character_alias_create", "Selene Prime")
        self.assertIsNone(r.pending_accept)
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())
        disk_layout = self.on_disk("layout.json")
        self.assertEqual(disk_layout["franchises"]["Moon Saga"]["characters"].count("Selene Prime"), 1)
        self.assertEqual(disk_layout["character_aliases"]["Moon Saga"]["Selene"], "Selene Prime")
        self.assertIn("newsub", self.on_disk("subreddit_map.json"))
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")
        self.assertEqual(len(r.undo_history.steps), 1)

    def test_cancel_after_failed_save_leaves_no_folder_and_no_setting(self):
        self._open_character_panel("Selene", "Moon Saga", map_choice="both")
        before = self.everything()
        with self.failing(self.review):
            self.do("character_alias_create", "Selene Prime")
        self.do("undo")
        self.assertIsNone(self.review.pending_accept)
        self.assertFalse(Path("archive/Moon Saga/Selene Prime").exists())
        self.assertEqual(self.everything(), before)

    def test_failed_manifest_save_keeps_preexisting_folder(self):
        existing = Path("archive/Moon Saga/Selene")
        existing.mkdir(parents=True)
        self._open_character_panel("Selene", "Moon Saga")
        with self.failing(self.review):
            self.do("character_alias_create", "Selene")
        self.assertTrue(existing.is_dir())

    def test_unreachable_archive_refuses_and_stays_on_image(self):
        gone = self.tmp / "not-mounted"
        for target in (gone, None):
            with self.subTest(archive_dir=target):
                self.setUp()
                self.review.archive_dir = target
                self._open_character_panel("Selene", "Moon Saga")
                before = self.everything()
                render = self.do("character_alias_create", "Selene Prime")
                self.assertIn("nothing was saved", self.header(render))
                header = html.unescape(self.header(render))
                self.assertTrue("isn't reachable" in header or "ARCHIVE_DIR isn't set" in header)
                self.assertEqual(self.current(), "t3_p1")
                self.assertEqual(render[self.review.char_alias_new_folder_box], "Selene Prime")
                self.assertEqual(self.everything(), before)
                self.assertFalse(gone.exists())

    def test_two_tab_click_and_double_click_accept_only_once(self):
        # Two-tab click: tab 1 cancels and re-opens, tab 2 clicks Create with old token.
        self._open_character_panel("Selene", "Moon Saga")
        old_token = self.review.page_token()
        self.do("undo")
        self._open_character_panel("Selene", "Moon Saga")
        before = self.everything()
        render = self.do("character_alias_create", "Selene", page=old_token)
        self.assertIn("out of date", self.header(render))
        self.assertFalse(Path("archive/Moon Saga/Selene").exists())
        self.assertEqual(self.everything(), before)

        # Double click on Create with the same token accepts only once.
        token = self.review.page_token()
        self.do("character_alias_create", "Selene", page=token)
        render2 = self.do("character_alias_create", "Selene", page=token)
        self.assertIn("out of date", self.header(render2))
        self.assertEqual([e["status"] for e in self.on_disk().values()].count("approved"), 1)
        self.assertEqual(len(self.review.undo_history.steps), 1)
        self.assertEqual(self.current(), "t3_p2")

    def test_undo_reverses_create_and_removes_empty_folder(self):
        before_config = self.config_bytes()
        self._open_character_panel("Selene", "Moon Saga", map_choice="both")
        self.do("character_alias_create", "Selene Prime")
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())

        self.do("undo")
        self.assertFalse(Path("archive/Moon Saga/Selene Prime").exists())
        self.assertEqual(self.current(), "t3_p1")
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "pending_review")
        self.assertEqual(
            {k: v and json.loads(v) if k.endswith(".json") else v for k, v in self.config_bytes().items()},
            {k: v and json.loads(v) if k.endswith(".json") else v for k, v in before_config.items()},
        )

    def test_undo_after_restart_reverses_create_and_removes_empty_folder(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene Prime")
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())

        self.sandbox.deactivate()
        again = ReviewSandbox(self.tmp, env={"ARCHIVE_DIR": str(self.tmp / "archive")})
        try:
            review = again.activate()
            self.quiet(review.on_undo, review.page_token())
            self.assertEqual(review.queue[review.current_index], "t3_p1")
        finally:
            again.deactivate()
            self.sandbox.activate()

        self.assertFalse(Path("archive/Moon Saga/Selene Prime").exists())
        disk_layout = self.on_disk("layout.json")
        self.assertNotIn("Selene Prime", disk_layout["franchises"]["Moon Saga"]["characters"])
        self.assertEqual(disk_layout.get("character_aliases", {}), {})
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "pending_review")

    def test_undo_keeps_folder_when_it_already_has_a_file(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene")
        marker = Path("archive/Moon Saga/Selene/existing.png")
        marker.write_bytes(b"img")

        self.do("undo")
        self.assertTrue(marker.exists())
        self.assertNotIn("Selene", self.on_disk("layout.json")["franchises"]["Moon Saga"]["characters"])
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "pending_review")

    def test_undo_keeps_preexisting_empty_folder(self):
        pre = Path("archive/Moon Saga/Selene")
        pre.mkdir(parents=True)
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene")
        self.do("undo")
        self.assertTrue(pre.is_dir())
        self.assertNotIn("Selene", self.on_disk("layout.json")["franchises"]["Moon Saga"]["characters"])

    def test_undo_keeps_empty_folder_when_character_setting_changed_since(self):
        self._open_character_panel("Selene", "Moon Saga")
        self.do("character_alias_create", "Selene Prime")
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())

        # Change the recorded alias since the accept so undo_edits reports layout.json left alone.
        self.review.layout["character_aliases"]["Moon Saga"]["Selene"] = "Luna"
        self.review.resolve.save_layout(self.review.layout)

        render = self.do("undo")
        self.assertIn("layout.json", self.header(render))
        self.assertTrue(Path("archive/Moon Saga/Selene Prime").is_dir())

    def test_refuses_blank_invalid_trailing_dot_windows_reserved_and_group_names(self):
        self._open_character_panel("Selene", "Moon Saga")
        before = self.everything()
        bad_names = [
            "", "   ",
            "A/B", "A\\B", "A:B", "A*B", "A?B", 'A"B', "A<B", "A>B", "A|B", "A\nB",
            "Selene.", "Selene. ", ".", "..",
            "CON", "con", "PRN", "AUX", "NUL", "CON.txt",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
            "Others_Group", "others_group",
        ]
        for bad in bad_names:
            with self.subTest(bad=bad):
                render = self.do("character_alias_create", bad)
                self.assertEqual(self.current(), "t3_p1")
                self.assertIsNotNone(self.review.pending_accept)
                self.assertEqual(self.everything(), before)
                self.assertEqual(render[self.review.char_alias_new_folder_box], bad.strip())

    def test_refuses_existing_and_reversed_character_and_names_folder_to_pick(self):
        self._open_character_panel("Selene", "Moon Saga")
        before = self.everything()
        for typed, expected in (
            ("Luna", "Luna"),
            ("luna", "Luna"),
            ("hu-tao", "Hu Tao"),
            ("Kuki Shinobu", "Shinobu Kuki"),
            ("kuki  shinobu", "Shinobu Kuki"),
        ):
            with self.subTest(typed=typed):
                render = self.do("character_alias_create", typed)
                self.assertIn(expected, self.header(render))
                self.assertIn("Save alternate name", self.header(render))
                self.assertEqual(self.current(), "t3_p1")
                self.assertIsNotNone(self.review.pending_accept)
                self.assertEqual(self.everything(), before)

    def test_refuses_existing_character_alias_and_preserves_it(self):
        aliased_layout = {
            **EXTRA_LAYOUT,
            "character_aliases": {
                "Moon Saga": {"Moon Girl": "Luna", "Kuki": "Shinobu Kuki"},
            },
        }
        self.write("layout.json", aliased_layout)
        self.restart()

        self._open_character_panel("Selene", "Moon Saga")
        before = self.everything()
        for typed, expected in (
            ("Moon Girl", "Luna"),
            ("moon-girl", "Luna"),
            ("moongirl", "Luna"),
            ("Girl Moon", "Luna"),
            ("girl  moon", "Luna"),
            ("Kuki", "Shinobu Kuki"),
            ("kuki", "Shinobu Kuki"),
        ):
            with self.subTest(typed=typed):
                render = self.do("character_alias_create", typed)
                self.assertIn(expected, self.header(render))
                self.assertIn("alternate name", self.header(render))
                self.assertEqual(self.current(), "t3_p1")
                self.assertIsNotNone(self.review.pending_accept)
                self.assertFalse((Path("archive/Moon Saga") / typed.strip()).exists())
                self.assertEqual(self.everything(), before)

        # An alias in Moon Saga does not block creating that folder in another franchise.
        self.do("undo")
        self._open_character_panel("Moon Girl", "Empty Nest")
        self.do("character_alias_create", "Moon Girl")
        self.assertTrue(Path("archive/Empty Nest/Moon Girl").is_dir())
        self.assertEqual(
            self.on_disk("layout.json")["character_aliases"]["Moon Saga"],
            {"Moon Girl": "Luna", "Kuki": "Shinobu Kuki"},
        )

    def test_empty_nested_franchise_opens_panel_hides_and_refuses_save_alternate(self):
        render = self._open_character_panel("Selene", "Empty Nest")
        r = self.review
        self.assertTrue(render[r.char_alias_group]["visible"])
        self.assertEqual(render[r.char_alias_dropdown]["elem_classes"], ["page-hidden"])
        self.assertEqual(render[r.char_alias_save_btn]["elem_classes"], ["page-hidden"])
        self.assertNotIn("Save alternate name", render[r.char_alias_md])
        self.assertEqual(render[r.char_alias_create_btn]["value"], "Create folder in Empty Nest")

        # Server-side refusal even if Save alternate name is invoked directly with a value.
        before = self.everything()
        refused = self.do("character_alias_save", "FakeFolder")
        self.assertIn("no character folders yet", self.header(refused))
        self.assertEqual(self.everything(), before)
        self.assertIsNotNone(r.pending_accept)

        # Creating the first folder succeeds and undo reverses it cleanly.
        self.do("character_alias_create", "Selene")
        self.assertTrue(Path("archive/Empty Nest/Selene").is_dir())
        self.assertEqual(self.on_disk("layout.json")["franchises"]["Empty Nest"]["characters"], ["Selene"])
        self.do("undo")
        self.assertFalse(Path("archive/Empty Nest/Selene").exists())
        self.assertEqual(self.on_disk("layout.json")["franchises"]["Empty Nest"]["characters"], [])

    def test_empty_nested_franchise_with_root_fallback_does_not_open_panel(self):
        self.accept("Selene", "Empty Root")
        if (self.review.pending_accept or {}).get("stage") == "subreddit":
            self.do("map_prompt_confirm", "once")
        self.assertIsNone(self.review.pending_accept)
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")

    def test_nonempty_nested_franchise_with_root_fallback_still_opens_panel(self):
        render = self._open_character_panel("Selene", "Root With Roster")
        self.assertTrue(render[self.review.char_alias_group]["visible"])
        self.assertEqual(render[self.review.char_alias_save_btn]["elem_classes"], [])


class ResolveFolderValidationTest(CreateFolderBase):
    def entries(self):
        return {
            "t3_p1": make_entry(1, status="approved", franchise=["Moon Saga"], character_guess=["Selene"]),
            "t3_p2": make_entry(2, status="approved", franchise=["Moon Saga"], character_guess=["CON"]),
            "t3_p3": make_entry(3, status="approved", franchise=["Moon Saga"], character_guess=["Others_Group"]),
            "t3_p4": make_entry(4, status="approved", franchise=["Brand New"], character_guess=[]),
        }

    def _go_to(self, key):
        self.resolve.current_index = [r["post_id"] for r in self.resolve.rows].index(key)

    def test_resolve_character_folder_refuses_windows_reserved_dot_invalid_and_group(self):
        self._go_to("t3_p1")
        before = self.everything()
        for bad in (
            "Selene.", "Selene. ", "A/B", "A:B",
            "CON", "con", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9", "CON.txt",
            "Others_Group", "others_group",
        ):
            with self.subTest(bad=bad):
                out = self.solve("create_character_folder", bad)
                self.assertNotIn("Resolved.", out[0])
                self.assertEqual(self.everything(), before)

    def test_resolve_character_folder_trims_spaces_and_blank_validates_final_tag(self):
        # Blank box on an invalid tagged name refuses the final name.
        for key in ("t3_p2", "t3_p3"):
            with self.subTest(key=key):
                self._go_to(key)
                before = self.everything()
                out = self.solve("create_character_folder", "")
                self.assertNotIn("Resolved.", out[0])
                self.assertEqual(self.everything(), before)

        # Blank box on a valid tagged name still uses the tagged name.
        self._go_to("t3_p1")
        out = self.solve("create_character_folder", "")
        self.assertIn("Resolved.", out[0])
        self.assertTrue(Path("archive/Moon Saga/Selene").is_dir())
        self.solve("undo")
        self.assertFalse(Path("archive/Moon Saga/Selene").exists())

        # Leading/trailing spaces are trimmed silently.
        self._go_to("t3_p1")
        out = self.solve("create_character_folder", "  Selene  ")
        self.assertIn("Resolved.", out[0])
        self.assertTrue(Path("archive/Moon Saga/Selene").is_dir())
        self.assertIn("Selene", self.on_disk("layout.json")["franchises"]["Moon Saga"]["characters"])

    def test_resolve_character_folder_keeps_reversed_order_refusal_working(self):
        self._go_to("t3_p1")
        before = self.everything()
        out = self.solve("create_character_folder", "Kuki Shinobu")
        self.assertIn("Shinobu Kuki", out[0])
        self.assertEqual(self.everything(), before)

    def test_resolve_character_folder_refuses_existing_character_alias_and_preserves_it(self):
        aliased_layout = {
            **EXTRA_LAYOUT,
            "character_aliases": {
                "Moon Saga": {"Moon Girl": "Luna", "Kuki": "Shinobu Kuki"},
            },
        }
        self.write("layout.json", aliased_layout)
        self.restart()

        self._go_to("t3_p1")
        before = self.everything()
        for typed, expected in (
            ("Moon Girl", "Luna"),
            ("moon-girl", "Luna"),
            ("moongirl", "Luna"),
            ("Girl Moon", "Luna"),
            ("girl  moon", "Luna"),
            ("Kuki", "Shinobu Kuki"),
            ("kuki", "Shinobu Kuki"),
        ):
            with self.subTest(typed=typed):
                out = self.solve("create_character_folder", typed)
                self.assertNotIn("Resolved.", out[0])
                self.assertIn(expected, out[0])
                self.assertIn("alternate name", out[0])
                self.assertFalse((Path("archive/Moon Saga") / typed.strip()).exists())
                self.assertEqual(self.everything(), before)

    def test_resolve_new_franchise_folder_refuses_windows_reserved_and_dot(self):
        self._go_to("t3_p4")
        before = self.everything()
        for bad in ("Series.", "CON", "PRN", "AUX", "NUL", "COM5", "LPT7", "A:B"):
            with self.subTest(bad=bad):
                out = self.solve("create_new_folder", bad, "flat")
                self.assertNotIn("Resolved.", out[0])
                self.assertEqual(self.everything(), before)


if __name__ == "__main__":
    unittest.main()
