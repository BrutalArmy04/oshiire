"""Tests for export_unsave_list.py -- which posts may be unsaved on Reddit.

Unsaving cannot be undone, so every rule here errs towards keeping a post saved:
only a post whose LATEST fetch says `removed` counts as gone, and the manifest
outranks the log.

Runs in a temp dir as the cwd; the real manifest, log and unsave list are never
read or written.

    python -m unittest tests.test_export_unsave_list
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import export_unsave_list as export  # noqa: E402


def dead(reason):
    return {"outcome": "dead", "reason": reason}


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        self.tmp = Path(tempfile.mkdtemp(prefix="oshiire-unsave-"))
        os.chdir(self.tmp)
        self.lines = []
        self.manifest = {}

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def log(self, bare_id, *records):
        for rec in records:
            rec = {"outcome": rec} if isinstance(rec, str) else rec
            self.lines.append({"post_id": f"t3_{bare_id}", **rec})

    def entries(self, bare_id, *statuses):
        for i, status in enumerate(statuses, start=1):
            key = f"t3_{bare_id}" + (f"_{i}" if len(statuses) > 1 else "")
            self.manifest[key] = {"post_id": f"t3_{bare_id}", "status": status}

    def build(self):
        export.LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        export.LOG_PATH.write_text(
            "".join(json.dumps(rec) + "\n" for rec in self.lines), encoding="utf-8")
        Path("manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        return export.build_whitelist()

    def ids(self):
        return self.build()["whitelist"]


class DeadPostTest(ExportTestCase):
    def test_only_removed_is_safe(self):
        for reason in ("removed", "no_image", "gallery_no_images", "gallery_parse_error",
                       "forbidden", "fetch_failed", None):
            self.log(f"x{reason}", dead(reason))
        self.assertEqual(self.ids(), {"xremoved"})

    def test_any_later_fetch_result_cancels_removed(self):
        later = ["new", "uncertain", "tombstone", "failed", "some_future_outcome",
                 dead("no_image"), dead("gallery_no_images"), dead("gallery_parse_error"),
                 dead("forbidden"), dead("fetch_failed")]
        for i, rec in enumerate(later):
            self.log(f"p{i}", dead("removed"), rec)
        self.assertEqual(self.ids(), set())

    def test_removed_counts_when_it_is_the_latest(self):
        for i, rec in enumerate(["new", "tombstone", dead("no_image"), dead("removed")]):
            self.log(f"p{i}", rec, dead("removed"))
        self.assertEqual(self.ids(), {"p0", "p1", "p2", "p3"})

    def test_manifest_skip_is_not_a_fetch_result(self):
        self.log("gone", dead("removed"), "manifest_skip")
        self.log("alive", dead("removed"), "tombstone", "manifest_skip")
        self.assertEqual(self.ids(), {"gone"})


class ManifestVetoTest(ExportTestCase):
    STATUSES = ("pending_review", "approved", "rejected", "download_failed", "skipped")

    def test_unarchived_status_beats_owned_and_removed(self):
        for status in self.STATUSES:
            self.log(f"o{status}", "owned")
            self.log(f"d{status}", dead("removed"))
            self.entries(f"o{status}", status)
            self.entries(f"d{status}", status)
        result = self.build()
        self.assertEqual(result["whitelist"], set())
        self.assertEqual(len(result["vetoed"]), 2 * len(self.STATUSES))

    def test_partly_archived_gallery_is_held_back(self):
        self.log("part", "owned", "new", "new")
        self.entries("part", "archived", "rejected")
        self.entries("full", "archived", "archived")
        self.assertEqual(self.ids(), {"full"})

    def test_entry_without_a_status_is_held_back(self):
        self.log("odd", "owned")
        self.manifest["t3_odd"] = {"post_id": "t3_odd"}
        self.assertEqual(self.ids(), set())

    def test_owned_without_a_manifest_entry_is_emitted(self):
        self.log("mine", "owned")
        self.assertEqual(self.ids(), {"mine"})


class TaintTest(ExportTestCase):
    def test_failed_and_fetch_failed_win_even_when_archived_or_resolved_later(self):
        self.entries("a", "archived")
        self.log("a", "failed")
        self.entries("b", "archived")
        self.log("b", dead("fetch_failed"))
        self.log("c", dead("fetch_failed"), "owned")
        self.log("d", "failed", dead("removed"))
        self.assertEqual(self.ids(), set())


class SummaryTest(ExportTestCase):
    def test_attribution_sums_to_the_total_and_main_writes_the_list(self):
        self.entries("arch", "archived")
        self.log("arch", "owned")
        self.log("own", "owned")
        self.log("gone", dead("removed"))
        self.log("veto", "owned")
        self.entries("veto", "rejected")
        self.build()

        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            export.main()  # print_summary asserts the parts add up

        self.assertEqual(json.loads(export.OUTPUT_PATH.read_text(encoding="utf-8")),
                         ["arch", "gone", "own"])
        self.assertRegex(out.getvalue(), r"excluded \(not all archived\)\s+1\b")
        self.assertEqual(out.getvalue().splitlines()[-1], "OSHIIRE_UNSAVE total=3")


if __name__ == "__main__":
    unittest.main(verbosity=2)
