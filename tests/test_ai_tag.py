"""Tests for AI tagging progress/saving (ai_tag.py) and duplicate-character
handling / unreadable-image handling / accent matching (ai_tagger.py).

Uses fake model calls and temporary image files -- never loads the real WD14
model or touches the real manifest.

    python -m unittest tests.test_ai_tag
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import ai_tag
import ai_tagger
import manifest as manifest_mod
from tagger import Guess


def _make_png(path: Path, mode="RGB"):
    color = (10, 20, 30, 128) if mode == "RGBA" else (10, 20, 30)
    Image.new(mode, (8, 8), color).save(path, format="PNG")
    return path


def _make_jpeg(path: Path):
    Image.new("RGB", (32, 32), (100, 150, 200)).save(path, format="JPEG")
    return path


class AiTaggerImageOpenTest(unittest.TestCase):
    """_open_image raises UnreadableImageError for bad/missing/truncated/locked
    files and passes an unconverted PIL Image to get_wd14_tags so imgutils keeps
    handling transparency; errors from get_wd14_tags itself propagate untouched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aitag-open-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_passes_unconverted_rgba_image_to_model(self):
        img_path = _make_png(self.root / "alpha.png", mode="RGBA")
        seen = []

        def fake_wd14(image, **kwargs):
            seen.append((isinstance(image, Image.Image), image.mode))
            return {}, {}, {"yoimiya (genshin impact)": 0.96}

        with mock.patch.object(ai_tagger, "get_wd14_tags", side_effect=fake_wd14):
            franchises, guess = ai_tagger.guess_franchise_and_character_ai(img_path)

        self.assertEqual(seen, [(True, "RGBA")])
        self.assertEqual(franchises, ["Genshin Impact"])
        self.assertEqual(guess, Guess(["Yoimiya"], "high", "ai"))

    def test_corrupt_truncated_missing_and_locked_files_raise_unreadable(self):
        corrupt = self.root / "corrupt.png"
        corrupt.write_bytes(b"not a real image")

        trunc = _make_jpeg(self.root / "trunc.jpg")
        raw = trunc.read_bytes()
        trunc.write_bytes(raw[:len(raw) // 3])

        missing = self.root / "gone.png"

        for bad in (corrupt, trunc, missing):
            with self.subTest(bad=bad.name):
                with mock.patch.object(ai_tagger, "get_wd14_tags") as model:
                    with self.assertRaises(ai_tagger.UnreadableImageError):
                        ai_tagger.guess_franchise_and_character_ai(bad)
                model.assert_not_called()

        locked = _make_png(self.root / "locked.png")
        with mock.patch.object(ai_tagger.Image, "open", side_effect=PermissionError("locked")), \
                mock.patch.object(ai_tagger, "get_wd14_tags") as model:
            with self.assertRaises(ai_tagger.UnreadableImageError):
                ai_tagger.guess_franchise_and_character_ai(locked)
        model.assert_not_called()

    def test_model_oserror_is_not_caught_as_unreadable(self):
        good = _make_png(self.root / "ok.png")
        with mock.patch.object(ai_tagger, "get_wd14_tags",
                               side_effect=OSError("model download failed")):
            with self.assertRaises(OSError) as ctx:
                ai_tagger.guess_franchise_and_character_ai(good)
        self.assertNotIsInstance(ctx.exception, ai_tagger.UnreadableImageError)
        self.assertIn("model download failed", str(ctx.exception))


class OfflineModelTest(unittest.TestCase):
    """With the model in the cache nothing may contact Hugging Face, unless it
    can't be loaded that way."""

    def setUp(self):
        from huggingface_hub import constants
        self.constants = constants
        self.before = constants.HF_HUB_OFFLINE
        self.addCleanup(setattr, constants, "HF_HUB_OFFLINE", self.before)
        constants.HF_HUB_OFFLINE = False
        self.seen = []

    def run_tags(self, results, cached=True, load=None):
        results = iter(results)

        def fake(image, **kwargs):
            self.seen.append(self.constants.HF_HUB_OFFLINE)
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

        with mock.patch.object(ai_tagger, "get_wd14_tags", side_effect=fake), \
                mock.patch.object(ai_tagger, "model_is_cached", return_value=cached), \
                mock.patch.object(ai_tagger, "_load_model", side_effect=load) as loader, \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                return ai_tagger._get_tags(object()), loader
            finally:
                self.assertFalse(self.constants.HF_HUB_OFFLINE)  # always put back

    def test_cached_is_offline_and_not_cached_is_online(self):
        self.run_tags(["ok"])
        self.run_tags(["ok"], cached=False)
        self.assertEqual(self.seen, [True, False])

    def test_a_model_that_cannot_load_offline_is_loaded_online(self):
        result, _ = self.run_tags([OSError("damaged"), "ok"], load=OSError("damaged"))
        self.assertEqual((result, self.seen), ("ok", [True, False]))

    def test_an_image_or_model_run_error_does_not_go_online(self):
        with self.assertRaisesRegex(RuntimeError, "inference"):
            self.run_tags([RuntimeError("inference")])
        self.assertEqual(self.seen, [True])

    def test_the_constant_is_what_stops_a_request(self):
        import huggingface_hub
        with ai_tagger._offline(), mock.patch("socket.socket.connect", side_effect=AssertionError("network")), \
                self.assertRaises(huggingface_hub.errors.LocalEntryNotFoundError), \
                tempfile.TemporaryDirectory() as cache:
            huggingface_hub.hf_hub_download("nobody/nothing", "x.bin", cache_dir=cache)

    def test_the_loaders_it_calls_exist_and_take_these_arguments(self):
        import inspect
        for name, args in (("_get_wd14_model", ("m",)), ("_get_wd14_labels", ("m", True))):
            inspect.signature(getattr(ai_tagger.wd14, name)).bind(*args)

    def test_usage_reporting_is_off(self):
        import os
        self.assertEqual(os.environ["HF_HUB_DISABLE_TELEMETRY"], "1")
        self.assertEqual(os.environ["GRADIO_ANALYTICS_ENABLED"], "False")


class AiTaggerDedupeAndAccentsTest(unittest.TestCase):
    """Part 3 (duplicate characters) and Part 4 (accents in franchise hints)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aitag-dedupe-")
        self.addCleanup(self.tmp.cleanup)
        self.img = _make_png(Path(self.tmp.name) / "a.png")

    def _run(self, char_tags, franchise_hint=None):
        with mock.patch.object(ai_tagger, "get_wd14_tags", return_value=({}, {}, char_tags)):
            return ai_tagger.guess_franchise_and_character_ai(self.img, franchise_hint)

    def test_bare_and_franchised_duplicate_collapse_and_keep_franchise(self):
        franchises, guess = self._run({
            "nero claudius": 0.99,
            "nero claudius (fate)": 0.95,
        })
        self.assertEqual(guess, Guess(["Nero Claudius"], "high", "ai"))
        self.assertEqual(franchises, ["Fate"])

    def test_duplicates_do_not_consume_max_group_character_slots(self):
        tags = {
            "nero claudius": 0.99,
            "nero claudius (fate)": 0.98,
            "char b (fate)": 0.96,
            "char c (fate)": 0.95,
            "char d (fate)": 0.94,
            "char e (fate)": 0.93,
            "char f (fate)": 0.92,
            "char g (fate)": 0.91,
        }
        franchises, guess = self._run(tags)
        self.assertEqual(len(guess.name), ai_tagger.MAX_GROUP_CHARACTERS)
        self.assertEqual(
            guess.name,
            ["Nero Claudius", "Char B", "Char C", "Char D", "Char E", "Char F"],
        )
        self.assertEqual(franchises, ["Fate"])

    def test_weak_duplicate_below_confidence_threshold_does_not_set_franchise(self):
        # High band: duplicate at 0.50 is below AI_CONFIDENCE_HIGH (0.85) -> ignored.
        franchises, guess = self._run({
            "nero claudius": 0.95,
            "nero claudius (fate)": 0.50,
        })
        self.assertEqual(guess, Guess(["Nero Claudius"], "high", "ai"))
        self.assertEqual(franchises, [])

        # Medium band: duplicate at 0.65 meets medium floor -> supplies franchise.
        franchises, guess = self._run({
            "nero claudius": 0.75,
            "nero claudius (fate)": 0.65,
        })
        self.assertEqual(guess, Guess(["Nero Claudius"], "medium", "ai"))
        self.assertEqual(franchises, ["Fate"])

        # Medium band: duplicate at 0.55 is below AI_CONFIDENCE_MEDIUM -> ignored.
        franchises, guess = self._run({
            "nero claudius": 0.75,
            "nero claudius (fate)": 0.55,
        })
        self.assertEqual(guess, Guess(["Nero Claudius"], "medium", "ai"))
        self.assertEqual(franchises, [])

        # Low band: duplicate at 0.35 meets floor -> supplies franchise.
        franchises, guess = self._run({
            "nero claudius": 0.50,
            "nero claudius (fate)": 0.35,
        })
        self.assertEqual(guess, Guess(["Nero Claudius"], "low", "ai"))
        self.assertEqual(franchises, ["Fate"])

    def test_costume_tags_are_unchanged(self):
        franchises, guess = self._run({
            "nero claudius (bride) (fate)": 0.96,
            "nero claudius (fate)": 0.91,
        })
        self.assertEqual(guess.name, ["Nero Claudius (Bride)", "Nero Claudius"])
        self.assertEqual(franchises, ["Fate"])

    def test_accented_franchise_hint_matches_wd14_slug(self):
        self.assertEqual(ai_tagger._normalize_for_match("Pokémon"), "pokemon")
        franchises, guess = self._run(
            {"pikachu (pokemon)": 0.97, "saber (fate)": 0.95},
            franchise_hint=["Pokémon"],
        )
        self.assertEqual(franchises, ["Pokémon"])
        self.assertEqual(guess, Guess(["Pikachu"], "high", "ai"))


class AiTagDriverTest(unittest.TestCase):
    """Part 1: progress output, periodic saving, interrupt/error saving,
    atomic entry update, unreadable-file resilience, and no-op no-save."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aitag-driver-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.prev_cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.prev_cwd)

    def _entry(self, key, path, **extra):
        base = {
            "post_id": key,
            "title": key,
            "subreddit": "S",
            "status": "pending_review",
            "local_path": str(path),
            "franchise": [],
            "character_guess": [],
            "guess_confidence": "zero",
            "guess_source": "title",
            "crossover": False,
        }
        base.update(extra)
        return base

    def test_nothing_to_tag_prints_no_progress_and_does_not_save(self):
        manifest = {
            "t3_done": self._entry("t3_done", self.root / "missing.png"),
            "t3_high": self._entry("t3_high", _make_png(self.root / "hi.png"),
                                   guess_confidence="high"),
        }
        save = mock.Mock()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ai_tag, "model_is_cached", return_value=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            tagged = ai_tag.run_ai_tagging(manifest, save=save)
        self.assertEqual(tagged, [])
        save.assert_not_called()
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue(), "")

    def test_progress_and_periodic_save_every_25_and_at_end(self):
        manifest = {}
        for i in range(55):
            p = _make_png(self.root / f"img_{i}.png")
            manifest[f"t3_{i}"] = self._entry(f"t3_{i}", p)

        snapshots = []

        def fake_save(m):
            count = sum(1 for e in m.values() if e.get("guess_source") == "ai")
            snapshots.append(count)

        out = io.StringIO()
        with mock.patch.object(ai_tag, "model_is_cached", return_value=True), \
                mock.patch.object(
                    ai_tag, "guess_franchise_and_character_ai",
                    return_value=(["Fate"], Guess(["Saber"], "high", "ai")),
                ), \
                contextlib.redirect_stdout(out):
            tagged = ai_tag.run_ai_tagging(manifest, save=fake_save)

        self.assertEqual(len(tagged), 55)
        self.assertEqual(snapshots, [25, 50, 55])
        text = out.getvalue()
        self.assertIn("\r", text)
        self.assertIn("1 of 55", text)
        self.assertIn("55 of 55", text)
        self.assertTrue(text.endswith("\n"))

    def test_unreadable_image_logged_entry_unchanged_and_run_continues(self):
        good1 = _make_png(self.root / "g1.png")
        bad = self.root / "bad.png"
        bad.write_bytes(b"corrupt")
        good2 = _make_png(self.root / "g2.png")

        manifest = {
            "t3_1": self._entry("t3_1", good1),
            "t3_bad": self._entry("t3_bad", bad, franchise=["KeepMe"], guess_confidence="low"),
            "t3_2": self._entry("t3_2", good2),
        }
        bad_before = dict(manifest["t3_bad"])
        saves = []

        def fake_wd14(img, **kwargs):
            return {}, {}, {"saber (fate)": 0.98}

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ai_tag, "model_is_cached", return_value=True), \
                mock.patch.object(ai_tagger, "get_wd14_tags", side_effect=fake_wd14), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            tagged = ai_tag.run_ai_tagging(manifest, save=lambda m: saves.append(len(m)))

        self.assertEqual([e["post_id"] for e in tagged], ["t3_1", "t3_2"])
        self.assertEqual(manifest["t3_bad"], bad_before)
        self.assertIn("bad.png", err.getvalue())
        self.assertEqual(len(saves), 1)
        self.assertIn("3 of 3", out.getvalue())

    def test_interrupt_and_model_error_save_finished_and_exit_nonzero(self):
        for exc_cls, expected_code in (
            (KeyboardInterrupt, 130),
            (OSError, 1),
        ):
            with self.subTest(exc=exc_cls.__name__):
                manifest = {
                    f"t3_{i}": self._entry(f"t3_{i}", _make_png(self.root / f"{exc_cls.__name__}_{i}.png"))
                    for i in range(5)
                }
                manifest_mod.save_manifest(manifest)

                calls = []

                def fake_ai(path, hint):
                    calls.append(path)
                    if len(calls) == 3:
                        raise exc_cls("boom")
                    return ["Fate"], Guess(["Saber"], "high", "ai")

                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(ai_tag.runlock, "guard"), \
                        mock.patch.object(ai_tag, "model_is_cached", return_value=True), \
                        mock.patch.object(ai_tag, "guess_franchise_and_character_ai", side_effect=fake_ai), \
                        mock.patch.object(sys, "argv", ["ai_tag.py"]), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as ctx:
                        ai_tag.main()

                self.assertEqual(ctx.exception.code, expected_code)
                self.assertTrue(out.getvalue().endswith("\n"))
                on_disk = manifest_mod.load_manifest()
                # First two finished entries were saved completely; failing 3rd is untouched.
                self.assertEqual(on_disk["t3_0"]["guess_source"], "ai")
                self.assertEqual(on_disk["t3_1"]["guess_source"], "ai")
                self.assertEqual(on_disk["t3_2"]["guess_source"], "title")
                self.assertEqual(on_disk["t3_2"]["franchise"], [])
                self.assertEqual(on_disk["t3_2"]["character_guess"], [])

    def test_main_does_not_save_when_nothing_to_tag(self):
        manifest_mod.save_manifest({})
        out = io.StringIO()
        with mock.patch.object(ai_tag.runlock, "guard"), \
                mock.patch.object(ai_tag, "save_manifest") as save_mock, \
                mock.patch.object(sys, "argv", ["ai_tag.py"]), \
                contextlib.redirect_stdout(out):
            ai_tag.main()
        save_mock.assert_not_called()
        self.assertIn("ai_tagged=0", out.getvalue())


if __name__ == "__main__":
    unittest.main()
