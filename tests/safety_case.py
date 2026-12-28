"""Shared base for the Review/Resolve safety tests: one ReviewSandbox per class,
put back to the same files and memory before every test. Not a test module."""
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from PIL import Image

from review_sandbox import ReviewSandbox, build_sandbox

CONFIG_FILES = ("layout.json", "known_series_names.txt", "subreddit_map.json", "series_aliases.json")
LAYOUT = {
    "group_subfolder": "Others_Group",
    "special_folders": {
        "crossover": "Crossover", "wallpaper_root": "Wallpaper", "wallpaper_pc": "PC",
        "wallpaper_phone": "Phone", "others_oc": "Others/Artist's Original",
        "others_unknown_source": "Others/Unknown Sauce", "others_known_series": "Others/Known Series",
    },
    "shortname_file": "known_series_names.txt",
    "franchises": {"Moon Saga": {"style": "nested", "characters": ["Luna"]}, "Sun Port": {"style": "flat"}},
    "franchise_aliases": {"Homeless Series": None},
    "character_aliases": {},
}


def make_entry(n, status="pending_review", **fields):
    return {
        "post_id": f"t3_p{n}", "title": f"Post {n}", "subreddit": "MappedSub",
        "permalink": f"https://www.reddit.com/r/x/comments/p{n}/", "image_url": f"https://i.redd.it/p{n}.png",
        "local_path": f"staging/t3_p{n}.png", "fetched_at": f"2026-01-01T00:00:{n:02d}+00:00",
        "status": status, "franchise": ["Sun Port"], "character_guess": [], "guess_confidence": "low",
        "guess_source": "title", "crossover": False,
        # Cached, so no test waits for hashing; far apart, so none looks like a duplicate.
        "phash": f"{(1 << 63 | 0x0101010101010101 * (n * 37 % 256)):016x}", "phash_bits": 64,
        "width": 8, "height": 8, **fields,
    }


class SafetyCase(unittest.TestCase):
    COUNT = 4

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="oshiire-safety-"))
        build_sandbox(cls.tmp)
        (cls.tmp / "layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
        cls.sandbox = ReviewSandbox(cls.tmp, env={"ARCHIVE_DIR": str(cls.tmp / "archive")})
        cls.review = cls.sandbox.activate()
        cls.resolve = cls.review.resolve
        cls.undolog = cls.review.undolog

    @classmethod
    def tearDownClass(cls):
        cls.sandbox.deactivate()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def entries(self):
        return {f"t3_p{n}": make_entry(n) for n in range(1, self.COUNT + 1)}

    def setUp(self):
        for folder in ("staging", "data/rejected", "archive"):
            shutil.rmtree(folder, ignore_errors=True)
            Path(folder).mkdir(parents=True)
        for folder in ("Moon Saga/Luna", "Moon Saga/Others_Group", "Sun Port", "Others/Known Series"):
            (Path("archive") / folder).mkdir(parents=True)
        Path("data/undo.json").unlink(missing_ok=True)
        Path("series_aliases.json").unlink(missing_ok=True)
        self.write("layout.json", LAYOUT)
        Path("known_series_names.txt").write_text("TK = Taken Kingdom\n", encoding="utf-8", newline="")
        self.write("subreddit_map.json", {"mappedsub": {"franchise": "Sun Port"}})
        manifest = self.entries()
        for key, entry in manifest.items():
            Image.new("RGB", (8, 8), (int(entry["fetched_at"][17:19]) * 20 % 255, 0, 0)).save(entry["local_path"])
        self.write("manifest.json", manifest)
        self.review.archive_dir = self.resolve.archive_dir = self.tmp / "archive"
        self.restart()

    @staticmethod
    def write(name, data):
        Path(name).write_text(json.dumps(data), encoding="utf-8")

    def restart(self):
        """What a restart leaves: the files, and nothing from memory."""
        self.review.undo_history = self.undolog.UndoHistory()
        self.review.skipped.clear()
        self.quiet(self.review._reload_from_disk)
        self.quiet(self.resolve.reload_state)

    @staticmethod
    def quiet(fn, *args):
        with redirect_stdout(StringIO()):
            return fn(*args)

    def do(self, name, *args, page=None):
        """Press a Review button on an up-to-date page, or on `page`."""
        page = self.review.page_token() if page is None else page
        return self.quiet(getattr(self.review, "on_" + name), *args, page)

    def solve(self, name, *args, page=None):
        """The same for Resolve; returns the output tuple."""
        page = self.resolve.page_token() if page is None else page
        return self.quiet(getattr(self.resolve, "on_" + name), *args, page)

    def accept(self, characters="", franchise="Sun Port", crossover=False, group=False,
               wallpaper="none", known=False, oc=False, page=None):
        return self.do("accept", characters, franchise, crossover, group, wallpaper, known, oc, page=page)

    def current(self):
        r = self.review
        return r.queue[r.current_index] if r.current_index < len(r.queue) else None

    def header(self, render):
        return render[self.review.header_md]

    def on_disk(self, name="manifest.json"):
        return json.loads(Path(name).read_text(encoding="utf-8"))

    def config_bytes(self):
        return {n: Path(n).read_bytes() if Path(n).exists() else None for n in CONFIG_FILES}

    def everything(self):
        """All files under the data root, for "changed nothing" checks."""
        return {str(p): p.read_bytes() for p in Path(".").rglob("*") if p.is_file() and p.suffix != ".lock"}

    def failing(self, module, name="save_manifest"):
        return mock.patch.object(module, name, side_effect=OSError("disk full"))
