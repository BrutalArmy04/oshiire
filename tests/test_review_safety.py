"""Review over a long session: out-of-date pages, cancel, skip, reject and undo."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from review_sandbox import ReviewSandbox
from safety_case import SafetyCase, make_entry


class StalePageTest(SafetyCase):
    def test_every_button_on_an_out_of_date_page_changes_nothing(self):
        old = self.review.page_token()
        self.do("skip")  # the other tab moves on
        before, here = self.everything(), self.current()
        for name, args in (("skip", ()), ("reject", ()), ("reject_duplicate", ()), ("undo", ()),
                           ("accept", ("", "Sun Port", False, False, "none", False, False)),
                           ("code_confirm", ("X",)), ("map_prompt_confirm", ("once",)),
                           ("character_alias_save", ("Luna",)), ("character_alias_create", ("Selene",)),
                           ("character_alias_skip", ()),
                           ("character_alias_group_route", ()), ("character_alias_dismiss", ()),
                           ("review_skipped", ())):
            with self.subTest(button=name):
                render = self.do(name, *args, page=old)
                self.assertIn("out of date", self.header(render))
                self.assertEqual(render[self.review.page_box], self.review.page_token())
                self.assertIn("Post 2", render[self.review.title_md])
                self.assertEqual(self.current(), here)
                self.assertEqual(self.everything(), before)

    def test_a_double_click_acts_once(self):
        page = self.review.page_token()
        self.do("reject", page=page)
        self.do("reject", page=page)
        self.assertEqual([e["status"] for e in self.on_disk().values()].count("rejected"), 1)

    def test_a_panel_answer_from_another_tab_is_refused(self):
        self.accept("Selene", "Moon Saga")
        old = self.review.page_token()
        self.do("undo")
        self.accept("Selene", "Moon Saga")  # the same question, opened again
        before = self.everything()
        self.assertIn("out of date", self.header(self.do("character_alias_save", "Luna", page=old)))
        self.assertEqual(self.everything(), before)
        self.assertIsNotNone(self.review.pending_accept)

    def test_back_on_an_old_page_leaves_the_other_tabs_question_open(self):
        old = self.review.page_token()
        self.accept("Selene", "Moon Saga")
        self.quiet(self.review._nav_home_from_review, old)
        self.assertIsNotNone(self.review.pending_accept)
        self.quiet(self.review._nav_home_from_review, self.review.page_token())
        self.assertIsNone(self.review.pending_accept)

    def test_nothing_happens_while_a_job_runs(self):
        before = self.everything()
        for where, value in (("running", "Ingest"), ("run_lock_busy", "Backfill is already running.")):
            with self.subTest(where=where), mock.patch.object(self.review.jobs, where, return_value=value):
                for name in ("skip", "reject", "undo"):
                    self.assertIn("othing was changed", self.header(self.do(name)).replace("nothing", "othing"))
                self.accept()
                self.assertEqual(self.everything(), before)
                self.assertEqual(self.current(), "t3_p1")

    def test_a_manifest_changed_on_disk_is_read_first_but_our_own_saves_are_not(self):
        for _ in range(2):
            self.do("reject")
        self.do("undo")
        loads = self.resolve._loads
        self.accept()
        self.do("undo")
        self.assertEqual(self.resolve._loads, loads)
        data = self.on_disk()
        data["t3_new"] = make_entry(30, post_id="t3_new")
        self.write("manifest.json", data)
        self.do("skip")
        self.assertEqual(self.resolve._loads, loads + 1)
        self.do("reject")
        self.assertIn("t3_new", self.on_disk())

    def test_an_image_resolve_sent_back_or_decided_elsewhere_is_not_acted_on_twice(self):
        page = self.review.page_token()
        self.review.manifest["t3_p1"]["status"] = "approved"
        self.assertIn("out of date", self.header(self.do("reject", page=page)))
        self.assertEqual(self.review.manifest["t3_p1"]["status"], "approved")


class CancelTest(SafetyCase):
    """An unmapped subreddit, a series no code can be proposed for, an unknown character."""

    def entries(self):
        return {**super().entries(), "t3_p1": make_entry(1, subreddit="NewSub")}

    def leave(self, how):
        if how == "cancel":
            self.do("undo")
        else:
            self.quiet(self.review._nav_home_from_review, self.review.page_token())

    def check_untouched(self, before, how):
        self.leave(how)
        self.assertIsNone(self.review.pending_accept)
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.review.manifest["t3_p1"]["status"], "pending_review")

    def test_cancel_at_each_step_saves_nothing(self):
        for how in ("cancel", "leave"):
            before = self.everything()
            with self.subTest(step="code", how=how):
                self.accept(franchise="呪術廻戦", known=True)
                self.assertEqual(self.review.pending_accept["stage"], "code")
                self.check_untouched(before, how)
            with self.subTest(step="subreddit after code", how=how):
                self.accept(franchise="呪術廻戦", known=True)
                self.do("code_confirm", "JJK")
                self.assertEqual(self.review.pending_accept["stage"], "subreddit")
                self.check_untouched(before, how)
            with self.subTest(step="character after subreddit", how=how):
                self.accept("Selene", "Moon Saga")
                self.do("map_prompt_confirm", "both")
                self.assertEqual(self.review.pending_accept["stage"], "character")
                self.check_untouched(before, how)

    def test_undo_takes_back_everything_the_accept_saved(self):
        for path in (("Selene", "Moon Saga", False), ("", "呪術廻戦", True)):
            with self.subTest(path=path):
                config, entry = self.config_bytes(), self.on_disk()["t3_p1"]
                self.accept(path[0], path[1], known=path[2])
                if path[2]:
                    self.do("code_confirm", "JJK")
                self.do("map_prompt_confirm", "franchise_only")
                if not path[2]:
                    self.do("character_alias_save", "Luna")
                self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")
                self.assertNotEqual(self.config_bytes(), config)
                self.do("undo")
                self.assertEqual({n: b and (json.loads(b) if n.endswith("json") else b)
                                  for n, b in self.config_bytes().items()},
                                 {n: b and (json.loads(b) if n.endswith("json") else b)
                                  for n, b in config.items()})
                self.assertEqual(self.on_disk()["t3_p1"]["franchise"], entry["franchise"])
                self.assertEqual(self.current(), "t3_p1")

    def test_undo_keeps_settings_changed_since(self):
        self.accept("Selene", "Moon Saga")
        self.do("map_prompt_confirm", "franchise_only")
        self.do("character_alias_save", "Luna")
        self.review.layout["franchises"]["Added Later"] = {"style": "flat"}
        self.review.resolve.save_layout(self.review.layout)
        self.do("undo")
        layout = self.on_disk("layout.json")
        self.assertIn("Added Later", layout["franchises"])
        self.assertEqual(layout["character_aliases"], {})

    def test_a_failed_save_puts_every_file_back(self):
        self.accept("Selene", "Moon Saga")
        self.do("map_prompt_confirm", "both")
        before = self.everything()
        with self.failing(self.review):
            render = self.do("character_alias_save", "Luna")
        self.assertIn("nothing was saved", self.header(render))
        self.assertEqual(render[self.review.character_box], "Selene")
        self.assertEqual(self.everything(), before)
        self.assertEqual(self.review.layout["character_aliases"], {})
        self.assertEqual(self.review.manifest["t3_p1"]["status"], "pending_review")

    def test_map_prompt_retry_after_failed_save_clears_or_updates_answer(self):
        # Fail with "both", retry with "once": the stale subreddit answer must be cleared.
        self.accept("Luna", "Moon Saga")
        self.assertEqual(self.review.pending_accept["stage"], "subreddit")
        before = self.everything()
        with self.failing(self.review):
            render = self.do("map_prompt_confirm", "both")
        self.assertIn("nothing was saved", self.header(render))
        self.assertEqual(self.review.pending_accept["stage"], "subreddit")
        self.assertEqual(self.everything(), before)

        self.do("map_prompt_confirm", "once")
        self.assertIsNone(self.review.pending_accept)
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")
        self.assertNotIn("newsub", self.on_disk("subreddit_map.json"))

        # Reverse: fail with "once", retry with "both" saves the subreddit mapping.
        self.do("undo")
        self.accept("Luna", "Moon Saga")
        self.assertEqual(self.review.pending_accept["stage"], "subreddit")
        before = self.everything()
        with self.failing(self.review):
            render = self.do("map_prompt_confirm", "once")
        self.assertIn("nothing was saved", self.header(render))
        self.assertEqual(self.review.pending_accept["stage"], "subreddit")
        self.assertEqual(self.everything(), before)

        self.do("map_prompt_confirm", "both")
        self.assertIsNone(self.review.pending_accept)
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")
        self.assertEqual(
            self.on_disk("subreddit_map.json")["newsub"],
            {"franchise": "Moon Saga", "character": "Luna"},
        )

    def test_code_and_character_retries_after_failed_save_drop_stale_answers(self):
        # Move to t3_p2 (MappedSub) so code / character is the final panel.
        self.do("skip")
        self.accept("", "呪術廻戦", known=True)
        self.assertEqual(self.review.pending_accept["stage"], "code")
        with self.failing(self.review):
            render = self.do("code_confirm", "JJK")
        self.assertIn("nothing was saved", self.header(render))
        self.assertEqual(self.review.pending_accept["stage"], "code")
        self.assertIsNone(self.review.pending_accept["code"])
        self.do("code_confirm", "JJ2")
        self.assertIsNone(self.review.pending_accept)
        shortnames = Path("known_series_names.txt").read_text(encoding="utf-8")
        self.assertIn("JJ2 = 呪術廻戦", shortnames)
        self.assertNotIn("JJK = 呪術廻戦", shortnames)

        # Character panel: fail with create, retry with skip leaves no folder and no layout change.
        self.do("undo")
        self.accept("Selene", "Moon Saga")
        self.assertEqual(self.review.pending_accept["stage"], "character")
        with self.failing(self.review):
            render = self.do("character_alias_create", "Selene")
        self.assertIn("nothing was saved", self.header(render))
        self.assertEqual(self.review.pending_accept["stage"], "character")
        self.assertIsNone(self.review.pending_accept["alias_create_folder"])
        self.do("character_alias_skip")
        self.assertIsNone(self.review.pending_accept)
        self.assertFalse(Path("archive/Moon Saga/Selene").exists())
        self.assertNotIn("Selene", self.on_disk("layout.json")["franchises"]["Moon Saga"]["characters"])

    def test_a_reloaded_page_gets_the_open_panel_and_the_typing_back(self):
        self.accept("Selene", "Moon Saga", wallpaper="pc")
        render = self.quiet(self.review._review_open, "")
        self.assertEqual(render[self.review.character_box], "Selene")
        self.assertEqual(render[self.review.wallpaper_box]["value"], "pc")
        self.assertTrue(render[self.review.map_prompt_group]["visible"])


class KnownSeriesTest(SafetyCase):
    def test_without_a_franchise_it_stays_and_keeps_the_typing(self):
        before = self.everything()
        render = self.accept("Someone", "", known=True)
        self.assertIn("needs a franchise", self.header(render))
        self.assertEqual(render[self.review.character_box], "Someone")
        self.assertTrue(render[self.review.known_series_box])
        self.assertEqual(self.everything(), before)

    def test_a_japanese_name_asks_for_a_code(self):
        render = self.accept(franchise="呪術廻戦", known=True)
        self.assertEqual(render[self.review.code_group]["elem_classes"], ["confirm-panel"])
        self.assertIn("呪術廻戦", render[self.review.code_md])
        before = self.everything()
        for bad in ("", "  ", "A=B", "tk"):  # tk is Taken Kingdom's
            render = self.do("code_confirm", bad)
            self.assertEqual(self.everything(), before)
            self.assertEqual(render[self.review.code_box], bad.strip())
        self.do("code_confirm", "JJK")
        self.assertIn("JJK = 呪術廻戦", Path("known_series_names.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.on_disk()["t3_p1"]["archive_override"], "known_series")

    def test_a_code_that_can_be_proposed_needs_no_question(self):
        self.accept(franchise="Quiet Harbor", known=True)
        self.assertIn("QH = Quiet Harbor", Path("known_series_names.txt").read_text(encoding="utf-8"))

    def test_a_plain_accept_clears_any_old_override(self):
        for old in ("unknown_source", "known_series", "artist_original"):
            with self.subTest(old=old):
                key = self.current()
                self.review.manifest[key]["archive_override"] = old
                self.accept()
                self.assertNotIn("archive_override", self.on_disk()[key])
                self.do("undo")
                self.assertEqual(self.on_disk()[key]["archive_override"], old)
                self.accept()


class SkipTest(SafetyCase):
    COUNT = 3

    def test_the_end_offers_the_skipped_images(self):
        self.do("skip")
        self.accept()
        render = self.do("skip")
        r = self.review
        self.assertIn("2 skipped images are still waiting", self.header(render))
        self.assertNotIn("All reviewed", self.header(render))
        self.assertEqual(render[r.review_skipped_btn]["elem_classes"], [])
        self.assertEqual(render[r.end_row]["elem_classes"], [])
        self.do("review_skipped")
        self.assertEqual(self.current(), "t3_p1")
        self.accept()
        render = self.accept()
        self.assertIn("All reviewed", self.header(render))
        self.assertEqual(render[r.review_skipped_btn]["elem_classes"], ["page-hidden"])

    def test_opening_from_home_brings_them_after_the_unseen_ones(self):
        self.do("skip")
        self.quiet(self.review._review_open, self.review.page_token())
        self.assertEqual(self.review.queue[self.review.current_index:], ["t3_p2", "t3_p3", "t3_p1"])
        for _ in range(3):
            self.do("skip")
        self.assertIsNone(self.current())
        render = self.quiet(self.review._review_open, "")
        self.assertIsNotNone(self.current())
        self.assertTrue(render[self.review.review_group]["visible"])

    def test_undo_from_the_end_screen(self):
        for _ in range(3):
            self.do("skip")
        self.do("undo")
        self.assertEqual(self.current(), "t3_p3")
        self.assertEqual(self.review.skipped, ["t3_p1", "t3_p2"])


class RejectTest(SafetyCase):
    COUNT = 25

    def staged(self, n=1):
        return Path(f"staging/t3_p{n}.png")

    def kept(self, n=1):
        return Path(f"data/rejected/t3_p{n}.png")

    def test_the_file_moves_and_undo_survives_a_restart(self):
        data = self.staged().read_bytes()
        self.do("reject")
        entry = self.on_disk()["t3_p1"]
        self.assertEqual((entry["status"], entry["local_path"]), ("rejected", "staging/t3_p1.png"))
        self.assertIn("rejected_at", entry)
        self.assertFalse(self.staged().exists())
        self.assertEqual(self.kept().read_bytes(), data)
        self.do("reject")
        # A real second copy of the app on the same files.
        self.sandbox.deactivate()
        again = ReviewSandbox(self.tmp, env={"ARCHIVE_DIR": str(self.tmp / "archive")})
        try:
            review = again.activate()
            self.quiet(review.on_undo, review.page_token())
            self.quiet(review.on_undo, review.page_token())
            self.assertEqual(review.queue[review.current_index], "t3_p1")
        finally:
            again.deactivate()
            self.sandbox.activate()
        entry = self.on_disk()["t3_p1"]
        self.assertEqual(entry["status"], "pending_review")
        self.assertNotIn("rejected_at", entry)
        self.assertEqual(self.staged().read_bytes(), data)
        self.assertFalse(self.kept().exists())

    def test_twenty_undos_in_order_with_skips_between_and_no_twenty_first(self):
        order = []
        for n in range(21):
            order.append(self.current())
            self.do("reject") if n % 2 else self.accept()
            if n % 7 == 3:
                order.append(self.current())
                self.do("skip")
        back = []
        while self.review.undo_history.last():
            self.do("undo")
            back.append(self.current())
        self.assertEqual(back, order[:0:-1])  # everything but the very first
        self.assertEqual(self.on_disk()["t3_p1"]["status"], "approved")
        self.assertEqual(len(list(Path("data/rejected").iterdir())), 0)

    def test_a_failed_move_or_save_changes_nothing(self):
        for name, patch in (("move", mock.patch.object(self.undolog, "move_file", side_effect=OSError("busy"))),
                            ("save", self.failing(self.review))):
            with self.subTest(fails=name):
                before = self.everything()
                with patch:
                    render = self.do("reject")
                self.assertIn("Not rejected", self.header(render))
                self.assertEqual(self.everything(), before)
                self.assertEqual(self.review.manifest["t3_p1"], self.on_disk()["t3_p1"])
                self.assertEqual(self.current(), "t3_p1")
        self.do("reject")
        before = self.everything()
        for patch in (mock.patch.object(self.undolog, "move_file", side_effect=OSError("busy")),
                      self.failing(self.review)):
            with patch:
                self.assertIn("Undo didn't work", self.header(self.do("undo")))
            self.assertEqual(self.everything(), before)
        self.do("undo")
        self.assertTrue(self.staged().exists())

    def test_a_crash_between_the_move_and_the_save(self):
        self.undolog.move_file(self.staged(), self.kept())
        self.assertEqual(self.undolog.tidy_rejected(self.review.manifest), (1, 0))
        self.assertTrue(self.staged().exists())

    def test_an_expired_or_missing_file_is_never_restored(self):
        for days, why in ((8, "more than 7 days ago"), (0, "missing from")):
            with self.subTest(days=days):
                self.accept()
                key = self.current()
                self.do("reject")
                entry = self.review.manifest[key]
                entry["rejected_at"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
                self.review.save_manifest(self.review.manifest)
                if days:
                    self.assertEqual(self.undolog.tidy_rejected(self.review.manifest), (0, 1))
                else:
                    (Path("data/rejected") / f"{key}.png").unlink()
                before = dict(entry)
                self.assertIn(why, self.header(self.do("undo")))
                self.assertEqual(self.on_disk()[key], before)
                # That step is gone; the next one still works.
                self.do("undo")
                self.assertNotEqual(self.current(), key)
                self.assertEqual(self.on_disk()[self.current()]["status"], "pending_review")
                self.accept()

    def test_an_accept_filed_since_is_left_alone(self):
        self.accept()
        self.review.manifest["t3_p1"]["status"] = "archived"
        self.assertIn("has been filed since", self.header(self.do("undo")))
        self.assertEqual(self.review.manifest["t3_p1"]["status"], "archived")
        self.assertIsNone(self.review.undo_history.last())

    def test_an_unsaved_history_is_mentioned(self):
        with mock.patch.object(self.undolog, "_write_bytes", side_effect=OSError("full")):
            self.assertIn("won't survive closing", self.header(self.do("reject")))
        self.do("undo")
        self.assertTrue(self.staged().exists())


class IngestPageTest(SafetyCase):
    def run_ingest(self, full=False, new=0, unfinished=False):
        r = self.review
        res = r.job_result("ingest", "success", {"new_waiting": new})
        with mock.patch.object(r, "_job_stream", return_value=iter(())) as stream, \
                mock.patch.object(r.jobs, "full_walk_due", return_value=unfinished):
            list(r.on_ingest_run(full))
        kw = stream.call_args.kwargs
        return kw["extra_running"], kw["extra_done"](True), kw["extra_result"]("success", res)

    def test_the_box_follows_the_run_button(self):
        r = self.review
        running, done, _ = self.run_ingest()
        self.assertFalse(running[r.ingest_full_chk]["interactive"])
        self.assertEqual(done[r.ingest_full_chk]["elem_classes"], ["page-hidden"])
        box = r._reset_ingest()[-1]
        self.assertEqual((box["value"], box["interactive"], box["elem_classes"]), (False, True, []))

    def test_the_whole_list_button_appears_only_when_it_would_help(self):
        r = self.review
        for kwargs, shown in (({}, True), ({"new": 2}, False), ({"full": True}, False),
                              ({"unfinished": True}, False)):
            with self.subTest(**kwargs):
                classes = self.run_ingest(**kwargs)[2][r.ingest_whole_btn]["elem_classes"]
                self.assertEqual(classes == [], shown)
        with mock.patch.object(r, "on_ingest_run", return_value=iter(())) as run:
            list(r.on_ingest_whole_list())
        run.assert_called_once_with(True)

    def test_job_stream_hides_listing_line_and_passes_it_to_job_result(self):
        r = self.review
        events = [
            ("step", "Ingest"),
            ("line", "downloaded=0 skipped=0 failed=0 tagged=0 pages=40 gallery_retried=0 gallery_expanded=0"),
            ("line", "OSHIIRE_LISTING items=980 whole=1"),
            ("done", True, ""),
        ]
        with mock.patch.object(r.jobs, "run_steps", side_effect=lambda *a, **k: (e for e in events)), \
                mock.patch.object(r, "_reload_after_job"):
            yielded = list(r.on_ingest_run(False))
        final = yielded[-1]
        self.assertNotIn("OSHIIRE_LISTING", final[r.ingest_log_box])
        self.assertIn("1,000", final[r.ingest_result_text])
        self.assertEqual(final[r.ingest_freeup_btn]["elem_classes"], [])


class CharacterBoxDedupeTest(SafetyCase):
    """Refinement #6: Review deduplicates lines in the character box case-
    insensitively (keeping first spelling), without stripping accents."""

    def test_accept_dedupes_case_duplicates_but_keeps_distinct_accented_names(self):
        r = self.review
        self.assertEqual(
            r._parse_character_lines("Nero Claudius\nnero claudius\nNero Claudius"),
            ["Nero Claudius"],
        )
        # Must NOT use dedupe_names (which strips non-ASCII accents).
        self.assertEqual(
            r._parse_character_lines("Éclair\nEclair"),
            ["Éclair", "Eclair"],
        )

        # Accepting an existing manifest entry with a duplicate cleans it up.
        key = self.current()
        r.manifest[key]["character_guess"] = ["Nero Claudius", "Nero Claudius"]
        r.manifest[key]["franchise"] = ["Sun Port"]
        self.accept("Nero Claudius\nnero claudius", "Sun Port")
        self.assertEqual(r.manifest[key]["character_guess"], ["Nero Claudius"])


if __name__ == "__main__":
    unittest.main()
