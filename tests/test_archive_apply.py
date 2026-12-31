"""Tests for archive.py --apply when something goes wrong part-way.

The danger is a file that moved while the manifest still says `approved`, or a
cleanup that deletes something it did not create. A failed shutil.move is
simulated by making os.rename fail (as it does across drives), which sends
shutil down its copy-then-delete path.

Everything runs in a temp dir as the cwd, on a throwaway archive. Neither the
real ARCHIVE_DIR, manifest.json nor index is read or written.

    python -m unittest tests.test_archive_apply
"""
import errno
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import archive  # noqa: E402

LAYOUT = {
    "shortname_file": "known_series_names.txt",
    "group_subfolder": "Others_Group",
    "special_folders": {
        "crossover": "Crossover",
        "wallpaper_root": "Wallpaper",
        "wallpaper_pc": "PC",
        "wallpaper_phone": "Phone",
        "others_oc": "Others/Artist's Original",
        "others_unknown_source": "Others/Unknown Sauce",
        "others_known_series": "Others/Known Series",
    },
    "franchise_aliases": {},
    "character_aliases": {},
    "franchises": {"Neon Ward": {"style": "flat"}},
}

REAL_COPY2 = shutil.copy2
REAL_UNLINK = os.unlink


class ApplyTestCase(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        self.tmp = Path(tempfile.mkdtemp(prefix="oshiire-apply-"))
        os.chdir(self.tmp)
        self.archive = self.tmp / "archive"
        for folder in ("Neon Ward", "Wallpaper/PC", "Wallpaper/Phone"):
            (self.archive / folder).mkdir(parents=True)
        Path("staging").mkdir()
        Path("layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
        self.manifest = {}

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- fixture ------------------------------------------------------------
    def add(self, n, wallpaper="none"):
        key = f"t3_{n:03d}"
        local = Path("staging") / f"{key}.jpg"
        local.write_bytes(f"image {n} ".encode() * 50)
        self.manifest[key] = {
            "post_id": key, "title": key, "status": "approved", "local_path": str(local),
            "franchise": ["Neon Ward"], "character_guess": [], "wallpaper": wallpaper,
        }
        return key

    def filed(self, key):
        return self.archive / "Neon Ward" / f"{key}.jpg"

    def staged(self, key):
        return Path("staging") / f"{key}.jpg"

    # -- running ------------------------------------------------------------
    def run_main(self, *patches):
        """archive.py --apply through main(). Returns (exit code, stdout, stderr);
        the manifest is re-read from disk into self.saved."""
        Path("manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        code = 0
        base = [
            mock.patch.object(sys, "argv", ["archive.py", "--apply"]),
            mock.patch.object(archive, "get_archive_dir", return_value=self.archive),
            mock.patch.object(archive.runlock, "guard"),
        ]
        started = []
        try:
            for patch in [*base, *patches]:
                patch.start()
                started.append(patch)
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    archive.main()
                except SystemExit as exc:
                    code = exc.code
        finally:
            for patch in reversed(started):
                patch.stop()
        self.saved = json.loads(Path("manifest.json").read_text(encoding="utf-8"))
        return code, out.getvalue(), err.getvalue()

    def statuses(self):
        return [self.saved[key]["status"] for key in sorted(self.saved)]

    # -- faults -------------------------------------------------------------
    def cross_drive(self):
        return mock.patch("os.rename", side_effect=OSError(errno.EXDEV, "different drive"))

    def failing_copy(self, name, partial=b"half", folder=""):
        """copy2 that writes `partial` and then fails, for one destination."""
        def copy2(src, dst, **kwargs):
            if Path(dst).name == name and folder in Path(dst).as_posix():
                if partial is None:
                    os.unlink(dst)
                else:
                    Path(dst).write_bytes(partial)
                raise OSError(errno.ENOSPC, "No space left on device")
            return REAL_COPY2(src, dst, **kwargs)
        return mock.patch("shutil.copy2", copy2)

    def locked_staging(self, *keys):
        locked = {f"{key}.jpg" for key in keys}

        def unlink(path, *args, **kwargs):
            if Path(path).name in locked and Path(path).parent.name == "staging":
                raise PermissionError(errno.EACCES, "file is in use")
            return REAL_UNLINK(path, *args, **kwargs)
        return mock.patch("os.unlink", unlink)


class StopTest(ApplyTestCase):
    def test_failure_on_file_3_of_5_keeps_the_first_two(self):
        keys = [self.add(n) for n in range(1, 6)]
        code, out, err = self.run_main(self.cross_drive(), self.failing_copy("t3_003.jpg"))

        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(), ["archived"] * 2 + ["approved"] * 3)
        for key in keys[:2]:
            self.assertTrue(self.filed(key).exists())
            self.assertFalse(self.staged(key).exists())
        for key in keys[2:]:
            self.assertFalse(self.filed(key).exists())
            self.assertTrue(self.staged(key).exists())
        # The app shows the last line as the reason, so the headline is last.
        self.assertIn("filed 2 of 5 image(s)", err.strip().splitlines()[-1])
        self.assertNotIn("Applied:", out)

    def test_partial_copy_is_removed_and_the_original_kept(self):
        key = self.add(1)
        original = self.staged(key).read_bytes()
        code, _out, err = self.run_main(self.cross_drive(), self.failing_copy("t3_001.jpg"))
        self.assertEqual(code, 1)
        self.assertFalse(self.filed(key).exists())
        self.assertEqual(self.staged(key).read_bytes(), original)
        self.assertEqual(self.statuses(), ["approved"])
        self.assertIn("removed the partial file", err)

    def test_failed_move_with_no_destination_just_stays_approved(self):
        key = self.add(1)
        code, _out, err = self.run_main(
            self.cross_drive(), self.failing_copy("t3_001.jpg", partial=None))
        self.assertEqual(code, 1)
        self.assertFalse(self.filed(key).exists())
        self.assertTrue(self.staged(key).exists())
        self.assertEqual(self.statuses(), ["approved"])
        self.assertNotIn("partial", err)

    def test_unverifiable_destination_is_left_alone(self):
        key = self.add(1)
        code, _out, err = self.run_main(
            self.cross_drive(), self.failing_copy("t3_001.jpg"),
            mock.patch("filecmp.cmp", side_effect=OSError("drive went away")))
        self.assertEqual(code, 1)
        self.assertEqual(self.filed(key).read_bytes(), b"half")
        self.assertTrue(self.staged(key).exists())
        self.assertEqual(self.statuses(), ["approved"])
        self.assertIn("Nothing was deleted", err)

    def test_ctrl_c_saves_what_was_filed(self):
        self.add(1)
        self.add(2)
        real_move = shutil.move

        def move(src, dst, **kwargs):
            if Path(dst).name == "t3_002.jpg":
                raise KeyboardInterrupt
            return real_move(src, dst, **kwargs)
        code, _out, err = self.run_main(mock.patch("shutil.move", move))
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(), ["archived", "approved"])
        self.assertIn("filed 1 of 2", err)

    def test_ctrl_c_after_a_complete_copy_still_records_that_file(self):
        first, second = self.add(1), self.add(2)

        def unlink(path, *args, **kwargs):
            if Path(path).name == f"{first}.jpg":
                raise KeyboardInterrupt
            return REAL_UNLINK(path, *args, **kwargs)
        code, _out, err = self.run_main(self.cross_drive(), mock.patch("os.unlink", unlink))
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(), ["archived", "approved"])
        self.assertTrue(self.staged(second).exists())
        self.assertIn("filed 1 of 2 image(s), staging leftovers 1", err)

    def test_unsaved_manifest_is_called_out(self):
        self.add(1)
        code, _out, err = self.run_main(
            mock.patch.object(archive, "save_manifest", side_effect=OSError("disk full")))
        self.assertEqual(code, 1)
        self.assertIn("manifest.json could not be saved", err)


class ExistingDestinationTest(ApplyTestCase):
    """A file that was there before the move is never overwritten or deleted."""

    def plan_then_occupy(self, key, rel):
        """The destination appears after planning, before the move."""
        real_plan = archive.plan_moves

        def plan(*args, **kwargs):
            result = real_plan(*args, **kwargs)
            (self.archive / rel).write_bytes(b"someone else's art")
            return result
        return mock.patch.object(archive, "plan_moves", plan)

    def test_refusal_never_deletes_the_existing_file(self):
        key = self.add(1)
        code, _out, err = self.run_main(self.plan_then_occupy(key, f"Neon Ward/{key}.jpg"))
        self.assertEqual(code, 1)
        self.assertEqual(self.filed(key).read_bytes(), b"someone else's art")
        self.assertTrue(self.staged(key).exists())
        self.assertEqual(self.statuses(), ["approved"])
        self.assertIn("Refusing to overwrite", err)

    def test_same_for_an_existing_wallpaper_copy(self):
        key = self.add(1, wallpaper="pc")
        rel = f"Wallpaper/PC/{key}.jpg"
        code, _out, _err = self.run_main(self.plan_then_occupy(key, rel))
        self.assertEqual(code, 1)
        self.assertEqual((self.archive / rel).read_bytes(), b"someone else's art")

    def test_file_the_check_could_not_see_survives_a_failed_move(self):
        """Path.exists() answers False when a drive hiccups. The copy must still
        refuse to overwrite, and the cleanup must not delete what it finds."""
        key = self.add(1)
        real_exists = Path.exists
        target = self.filed(key)

        def exists(path, **kwargs):
            return False if path == target else real_exists(path, **kwargs)
        code, _out, err = self.run_main(
            self.plan_then_occupy(key, f"Neon Ward/{key}.jpg"), self.cross_drive(),
            mock.patch.object(Path, "exists", exists))
        self.assertEqual(code, 1)
        self.assertEqual(target.read_bytes(), b"someone else's art")
        self.assertTrue(self.staged(key).exists())
        self.assertEqual(self.statuses(), ["approved"])
        self.assertIn("did not create it", err)


class LeftoverTest(ApplyTestCase):
    def test_failed_source_delete_is_archived_and_the_run_continues(self):
        keys = [self.add(n) for n in range(1, 4)]
        code, out, err = self.run_main(self.cross_drive(), self.locked_staging(keys[1]))
        self.assertEqual(code, 0)
        self.assertEqual(self.statuses(), ["archived"] * 3)
        self.assertEqual(self.filed(keys[1]).read_bytes(), self.staged(keys[1]).read_bytes())
        self.assertIn("staging file could not be deleted", err)
        self.assertIn("Applied: moved 3, flagged 0, wallpaper-copied 0, staging leftovers 1.", out)
        self.assertEqual(out.splitlines()[-1], "OSHIIRE_LEFTOVERS total=1")

    def test_a_clean_run_reports_none(self):
        self.add(1)
        code, out, _err = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("staging leftovers 0.", out)


class WallpaperTest(ApplyTestCase):
    def test_failed_copy_keeps_the_main_image_and_lists_what_is_owed(self):
        key = self.add(1, wallpaper="both")
        code, _out, err = self.run_main(self.failing_copy(f"{key}.jpg", folder="Wallpaper/PC"))
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(), ["archived"])
        self.assertTrue(self.filed(key).exists())
        self.assertFalse((self.archive / f"Wallpaper/PC/{key}.jpg").exists())
        self.assertNotIn("wallpaper_paths", self.saved[key])
        self.assertIn("still owed (2)", err)  # the failed one and the unreached one
        self.assertIn(f"Wallpaper/PC/{key}.jpg", err)
        self.assertIn(f"Wallpaper/Phone/{key}.jpg", err)

    def test_failure_on_a_later_main_image_lists_only_real_debts(self):
        """Rows can be reordered or interleaved by a future planner, so debts are
        read off the state: archived main image, copy not made."""
        first, second = self.add(1, wallpaper="both"), self.add(2, wallpaper="pc")
        real_plan = archive.plan_moves

        def moves_first(*args, **kwargs):
            rows, skipped = real_plan(*args, **kwargs)
            phone_last = [r for r in rows if r.get("copy_target") == "phone"]
            return [r for r in rows if r not in phone_last] + phone_last, skipped
        code, _out, err = self.run_main(
            mock.patch.object(archive, "plan_moves", moves_first),
            self.cross_drive(), self.failing_copy(f"{second}.jpg", folder="Neon Ward"))
        self.assertEqual(code, 1)
        self.assertEqual(self.statuses(), ["archived", "approved"])
        self.assertEqual(self.saved[first]["wallpaper_paths"], [f"Wallpaper/PC/{first}.jpg"])
        self.assertIn("still owed (1)", err)
        self.assertIn(f"-> Wallpaper/Phone/{first}.jpg", err)
        self.assertNotIn(f"-> Wallpaper/PC/{second}.jpg", err)  # still approved: a rerun does it

    def test_a_missing_wallpaper_folder_counts_as_owed_after_a_stop(self):
        first, second = self.add(1, wallpaper="phone"), self.add(2)
        (self.archive / "Wallpaper/Phone").rmdir()
        code, _out, err = self.run_main(
            self.cross_drive(), self.failing_copy(f"{second}.jpg"))
        self.assertEqual(code, 1)
        self.assertIn("still owed (1)", err)
        self.assertIn("wallpaper dir missing: Wallpaper/Phone/", err)


class OutsideTheArchiveTest(ApplyTestCase):
    """A setting that leads out of ARCHIVE_DIR is flagged by name, never followed."""

    BAD = ("../out", "..", "Neon Ward/../../out", "C:/out", "C:out", "/out", "\\\\server\\share", "..\\out", ".. /out")

    def plan(self, layout, **entry):
        key = self.add(1)
        self.manifest[key].update(entry)
        rows, _ = archive.plan_moves(self.manifest, layout, [("TK", "Taken Kingdom")], self.archive)
        return rows

    def assert_flagged(self, rows, *words):
        self.assertEqual([(r["outcome"], r["flag_reason"]) for r in rows], [("flag", "outside_archive")])
        for word in words:
            self.assertIn(word, rows[0]["flag_detail"])

    def layout(self, **changes):
        layout = json.loads(json.dumps(LAYOUT))
        layout.update(changes)
        return layout

    def test_franchise_folders_and_aliases(self):
        for bad in self.BAD:
            with self.subTest(bad=bad):
                franchises = {bad: {"style": "flat"}}
                self.assert_flagged(
                    self.plan(self.layout(franchises=franchises, franchise_aliases={"Port": bad}), franchise=["Port"]),
                    "franchise alias 'Port'", bad, "Franchise aliases")
                self.assert_flagged(self.plan(self.layout(franchises=franchises), franchise=[bad]),
                                    "under franchises in layout.json")

    def test_character_and_group_folders(self):
        nested = {"Moon": {"style": "nested", "characters": ["../../out"]}}
        self.assert_flagged(self.plan(self.layout(franchises=nested, character_aliases={"Moon": {"Lu": "../../out"}}),
                                      franchise=["Moon"], character_guess=["Lu"]),
                            "character alias 'Lu' in Moon", "Character aliases")
        self.assert_flagged(self.plan(self.layout(franchises=nested, group_subfolder="../../g"),
                                      franchise=["Moon"], same_series_group=True), "group_subfolder", "layout.json")

    def test_special_and_wallpaper_folders(self):
        special = LAYOUT["special_folders"]
        self.assert_flagged(self.plan(self.layout(special_folders={**special, "crossover": "../x"}), crossover=True),
                            "'crossover' under special_folders")
        for key in ("wallpaper_root", "wallpaper_pc"):
            rows = self.plan(self.layout(special_folders={**special, key: "../../x"}), wallpaper="pc")
            self.assert_flagged(rows, key)  # the whole image, not just the copy
        rows = self.plan(self.layout(special_folders={**special, "wallpaper_pc": "../../x"}), wallpaper="phone")
        self.assertEqual([r["outcome"] for r in rows], ["move", "copy"])  # not asked for, so not in the way

    def test_a_code_with_a_path_in_it(self):
        (self.archive / "Others/Known Series").mkdir(parents=True)
        key = self.add(1)
        self.manifest[key].update(franchise=["Taken Kingdom"])
        rows, _ = archive.plan_moves(self.manifest, self.layout(), [("../../x", "Taken Kingdom")], self.archive)
        self.assert_flagged(rows, "shortname code")

    def test_valid_names_still_file(self):
        for name in ("Neon Ward", "...And Justice", "Neon..Ward", "Re Zero (2)"):
            with self.subTest(name=name):
                (self.archive / name).mkdir(exist_ok=True)
                rows = self.plan(self.layout(franchises={name: {"style": "flat"}}), franchise=[name])
                self.assertEqual([r["outcome"] for r in rows], ["move"])

    def test_the_archive_is_not_resolved(self):
        with mock.patch.object(Path, "resolve", side_effect=AssertionError("touched the drive")):
            self.plan(self.layout())

    def test_checked_again_before_the_move_and_the_run_goes_on(self):
        first, second = self.add(1, wallpaper="pc"), self.add(2)
        outside = self.tmp / "out"
        outside.mkdir()
        real = archive.plan_moves

        def plan(*args, **kwargs):
            rows, skipped = real(*args, **kwargs)
            for r in rows:
                if r["post_id"] == first and r["outcome"] == "move":
                    r["dest_path"], r["dest_rel"] = self.archive / ".." / "out" / "a.jpg", "../out/a.jpg"
            return rows, skipped

        code, _, err = self.run_main(mock.patch.object(archive, "plan_moves", side_effect=plan))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(self.statuses(), ["approved", "archived"])
        self.assertEqual(self.saved[first]["archive_flag"], "outside_archive")
        self.assertIn("was not filed", err)
        self.assertTrue(self.staged(first).exists())
        self.assertTrue(self.filed(second).exists())
        self.assertEqual(list((self.archive / "Wallpaper/PC").iterdir()), [])


class SaveCadenceTest(ApplyTestCase):
    def test_saves_every_25_operations_and_at_the_end(self):
        for n in range(1, 31):  # 30 moves + 30 copies = 60 operations
            self.add(n, wallpaper="pc")
        real_save = archive.save_manifest
        operations = []

        def save(manifest):
            operations.append(sum((e["status"] == "archived") + len(e.get("wallpaper_paths", []))
                                  for e in manifest.values()))
            real_save(manifest)
        code, _out, _err = self.run_main(mock.patch.object(archive, "save_manifest", save))
        self.assertEqual(code, 0)
        self.assertEqual(operations, [25, 50, 60])


if __name__ == "__main__":
    unittest.main(verbosity=2)
