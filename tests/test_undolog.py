"""undolog.py: the undo history, the rejected folder's upkeep, and reversing one change."""
import copy
import errno
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import undolog  # noqa: E402
from shortname import (  # noqa: E402
    ArchiveUnavailable,
    make_archive_folder,
    save_shortname_entry,
    shortname_code_problem,
    shortname_line,
)


class InTempDir(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cwd = os.getcwd()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()


class HistoryTest(InTempDir):
    def test_the_limit_counts_accepts_and_rejects_only(self):
        h = undolog.UndoHistory()
        for n in range(15):
            h.push({"type": "accept" if n % 2 else "reject", "key": f"d{n}"})
            for m in range(5):
                h.push({"type": "skip", "key": f"s{n}.{m}"})
        self.assertEqual(len(h.steps), 90)  # 75 skips pushed nothing out
        for n in range(15, 21):
            h.push({"type": "accept", "key": f"d{n}"})
        decisions = [s["key"] for s in h.steps if s["type"] != "skip"]
        self.assertEqual(decisions, [f"d{n}" for n in range(1, 21)])
        self.assertEqual(h.steps[0]["key"], "s0.0")  # still in order, right after d0

    def test_ids_are_never_reused_and_survive_a_restart(self):
        h = undolog.UndoHistory()
        h.push({"type": "skip", "key": "a"})
        first = h.last_id()
        h.drop_last()
        again = undolog.UndoHistory()
        again.push({"type": "skip", "key": "a"})
        self.assertGreater(again.last_id(), first)

    def test_a_damaged_file_starts_empty(self):
        Path("data").mkdir()
        for text in ("{", "[]", '{"next_id": 2, "steps": [{"type": "nope", "key": "a", "id": 1}]}'):
            Path("data/undo.json").write_text(text, encoding="utf-8")
            with redirect_stdout(StringIO()):
                self.assertIsNone(undolog.UndoHistory().last())


class RejectedFolderTest(InTempDir):
    def setUp(self):
        super().setUp()
        Path("staging").mkdir()
        self.now = datetime(2026, 5, 20, tzinfo=timezone.utc)

    def entry(self, key, status, days=None):
        e = {"local_path": f"staging/{key}.png", "status": status}
        if days is not None:
            e["rejected_at"] = (self.now - timedelta(days=days)).isoformat()
        return e

    def kept(self, key):
        path = undolog.REJECTED_DIR / f"{key}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(key.encode())
        return path

    def test_only_files_past_seven_days_go(self):
        old, new, stranger = self.kept("old"), self.kept("new"), self.kept("stranger")
        legacy = self.kept("legacy")  # rejected before rejected_at existed
        manifest = {"old": self.entry("old", "rejected", 7.1), "new": self.entry("new", "rejected", 6.9),
                    "legacy": self.entry("legacy", "rejected")}
        before = copy.deepcopy(manifest)
        self.assertEqual(undolog.tidy_rejected(manifest, self.now), (0, 1))
        self.assertEqual([p.exists() for p in (old, new, stranger, legacy)], [False, True, True, True])
        self.assertEqual(manifest, before)

    def test_a_reject_cut_off_before_the_save_is_put_back(self):
        kept = self.kept("a")
        self.assertEqual(undolog.tidy_rejected({"a": self.entry("a", "pending_review")}, self.now), (1, 0))
        self.assertFalse(kept.exists())
        self.assertEqual(Path("staging/a.png").read_bytes(), b"a")

    def test_an_undo_cut_off_before_the_save_is_finished_the_other_way(self):
        Path("staging/a.png").write_bytes(b"a")
        self.assertEqual(undolog.tidy_rejected({"a": self.entry("a", "rejected", 1)}, self.now), (1, 0))
        self.assertFalse(Path("staging/a.png").exists())
        self.assertEqual((undolog.REJECTED_DIR / "a.png").read_bytes(), b"a")

    def test_a_move_to_another_drive_copies_then_deletes(self):
        Path("staging/a.png").write_bytes(b"a")
        real = undolog.fsutil.replace

        def replace(src, dst):
            if Path(src).parent != Path(dst).parent:
                raise OSError(errno.EXDEV, "cross-device")
            real(src, dst)

        with mock.patch.object(undolog.fsutil, "replace", replace):
            undolog.move_file("staging/a.png", "data/rejected/a.png")
        self.assertFalse(Path("staging/a.png").exists())
        self.assertEqual([p.name for p in Path("data/rejected").iterdir()], ["a.png"])


class OwnChangeTest(InTempDir):
    BASE = {"franchises": {"A": {"style": "nested", "characters": ["x"]}, "B": {"style": "flat"}},
            "franchise_aliases": {"n": None, "b": "B"}}

    def change(self, fn):
        after = copy.deepcopy(self.BASE)
        fn(after)
        return after, [undolog.layout_edit(self.BASE, after)]

    def test_every_kind_of_change_goes_back_exactly(self):
        def fn(l):
            l["franchises"]["New"] = {"style": "nested", "characters": []}
            l["franchises"]["A"]["characters"].append("y")
            l["character_aliases"] = {"A": {"why": "y"}}
            del l["franchise_aliases"]["n"]
            l["franchise_aliases"]["b"] = "New"
        after, edits = self.change(fn)
        self.assertEqual(undolog.undo_edits(json.loads(json.dumps(edits)), after), [])
        self.assertEqual(json.dumps(after), json.dumps(self.BASE))  # order too
        self.assertEqual(json.loads(Path("layout.json").read_text(encoding="utf-8")), self.BASE)

    def test_later_changes_are_kept_and_reported(self):
        after, edits = self.change(lambda l: l["franchises"].update(New={"style": "flat"}))
        after["franchises"]["New"]["style"] = "nested"
        after["franchises"]["Other"] = {"style": "flat"}
        self.assertEqual(undolog.undo_edits(edits, after), ["layout.json"])
        self.assertEqual(after["franchises"]["New"], {"style": "nested"})
        self.assertIn("Other", after["franchises"])

    def test_shortname_undo_keeps_lines_added_since(self):
        path = Path("names.txt")
        path.write_text("# mine\nOLD = Some Series\n", encoding="utf-8")
        prior = shortname_line(path, "Some Series")
        save_shortname_entry(path, "NEW", "Some Series")
        save_shortname_entry(path, "ZZ", "Later")
        edit = {"op": "shortname", "path": str(path), "code": "NEW", "full": "Some Series",
                "prior_line": prior, "existed": True}
        self.assertEqual(undolog.undo_edits([edit], {}), [])
        self.assertEqual(path.read_text(encoding="utf-8"), "# mine\nOLD = Some Series\nZZ = Later\n")
        self.assertEqual(undolog.undo_edits([edit], {}), ["names.txt"])


class HelpersTest(InTempDir):
    def test_a_blank_code_is_never_written(self):
        for code in ("", "  ", None):
            with self.assertRaises(ValueError):
                save_shortname_entry(Path("names.txt"), code, "Series")
        self.assertFalse(Path("names.txt").exists())
        for bad in ("", " ", "#A", "A=B", "A/B", "A\nB", "A?"):
            self.assertIsNotNone(shortname_code_problem(bad), bad)
        self.assertIsNone(shortname_code_problem("呪術"))

    def test_the_archive_root_is_never_created(self):
        for root in (None, Path("gone")):
            with self.assertRaises(ArchiveUnavailable):
                make_archive_folder(root, "A/B")
        self.assertFalse(Path("gone").exists())
        Path("root").mkdir()
        for bad in ("../out", "/abs", "A//B", "C:/x", ""):
            with self.assertRaises(ArchiveUnavailable, msg=bad):
                make_archive_folder(Path("root"), bad)
        self.assertEqual(make_archive_folder(Path("root"), "A/B"), [Path("root/A"), Path("root/A/B")])
        self.assertEqual(make_archive_folder(Path("root"), "A/B"), [])


if __name__ == "__main__":
    unittest.main()
