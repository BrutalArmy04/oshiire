"""Tests for Part 4: accent-tolerant franchise matching (exact-first, Latin-only),
preserving Japanese characters, keeping configured spellings, and keeping Routing,
Sync, Tagger, Resolve, Review and Undo in agreement.

    python -m unittest tests.test_franchise_accents
"""
import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import archive
import shortname as sn
import sync
import tagger
import undolog
from review_sandbox import ReviewSandbox


def _base_layout(franchises, franchise_aliases=None, character_aliases=None, shortname_file="sn.txt"):
    return {
        "archive_dir_env": "ARCHIVE_DIR",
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
        "shortname_file": str(shortname_file),
        "franchise_aliases": dict(franchise_aliases or {}),
        "character_aliases": dict(character_aliases or {}),
        "franchises": copy.deepcopy(franchises),
    }


class StripLatinAccentsTest(unittest.TestCase):
    def test_strips_latin_accents_precomposed_and_decomposed(self):
        self.assertEqual(sn.strip_latin_accents("Pokémon"), "Pokemon")
        self.assertEqual(sn.strip_latin_accents("Poke\u0301mon"), "Pokemon")
        self.assertEqual(sn.strip_latin_accents("Étoile Café Tōhō Ñoño"), "Etoile Cafe Toho Nono")

    def test_leaves_japanese_and_dakuten_untouched(self):
        for jp in ("ガ", "が", "パ", "ぱ", "ヴ", "カ\u3099", "プロジェクトセカイ", "ガールズバンドクライ"):
            with self.subTest(jp=jp):
                self.assertEqual(sn.strip_latin_accents(jp), jp)
        self.assertEqual(sn.strip_latin_accents("Pokémon ガール"), "Pokemon ガール")

    def test_character_matching_normalize_name_key_is_unchanged(self):
        self.assertEqual(sn.normalize_name_key("Hu Tao"), "hutao")
        self.assertEqual(sn.normalize_name_key("Pokémon"), "pokmon")


class SingleAccentConfigTest(unittest.TestCase):
    """When only one spelling ('Pokémon') is configured, 'Pokemon' matches it
    everywhere without renaming the configured spelling or adding near-duplicates."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="accents-single-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.layout_path = self.tmp / "layout.json"
        self.sn_path = self.tmp / "known_series_names.txt"
        self.sa_path = self.tmp / "series_aliases.json"

    def test_lookup_resolve_routing_and_sync_agree_and_keep_spelling(self):
        layout = _base_layout(
            franchises={"Pokémon": {"style": "nested", "characters": ["Pikachu"]}},
            shortname_file=self.sn_path,
        )
        self.assertEqual(sn.lookup_ci(layout["franchises"], "Pokemon")[0], "Pokémon")
        self.assertEqual(sn.resolve_franchise("Pokemon", layout), ("Pokémon", "identity"))

        entry = {"franchise": ["Pokemon"], "character_guess": ["Pikachu"], "crossover": False}
        route = archive.route_entry(entry, layout, [])
        self.assertEqual((route.action, route.dest_dir), ("move", "Pokémon/Pikachu"))

        # Sync agrees with routing for both spellings.
        self.assertTrue(sync.dest_dir_is_known("Pokémon/Pikachu", layout))
        self.assertTrue(sync.dest_dir_is_known("Pokemon/Pikachu", layout))
        # Layout audit also resolves the character_aliases franchise key via lookup_ci.
        layout["character_aliases"] = {"Pokemon": {"Pika": "MissingFolder"}}
        findings = sync.audit_layout(layout)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].franchise, "Pokémon")

    def test_saving_and_removing_other_spelling_updates_or_removes_existing(self):
        # Franchise aliases
        layout = _base_layout(franchises={"Pocket Monsters": {"style": "flat"}},
                              franchise_aliases={"Pokémon": "Pocket Monsters"})
        sn.save_franchise_alias("Pokemon", None, layout, self.layout_path)
        self.assertEqual(list(layout["franchise_aliases"].keys()), ["Pokémon"])
        self.assertIsNone(layout["franchise_aliases"]["Pokémon"])
        sn.remove_franchise_alias("Pokemon", layout, self.layout_path)
        self.assertNotIn("franchise_aliases", layout)

        # Series aliases
        sn.save_series_alias("Pokémon", "Pocket Monsters", self.sa_path)
        self.assertEqual(sn.canonicalize_series("Pokemon", sn.load_series_aliases(self.sa_path)),
                         "Pocket Monsters")
        sn.save_series_alias("Pokemon", "Monster Collection", self.sa_path)
        self.assertEqual(sn.load_series_aliases(self.sa_path), {"Pokémon": "Monster Collection"})
        sn.remove_series_alias("Pokemon", self.sa_path)
        self.assertEqual(sn.load_series_aliases(self.sa_path), {})

        # Shortnames
        sn.save_shortname_entry(self.sn_path, "PKM", "Pokémon")
        entries = sn.load_shortname_map({"shortname_file": str(self.sn_path)})
        self.assertEqual(sn.match_shortname("Pokemon", entries), "PKM")
        self.assertEqual(sn.propose_shortname_code("Pokémon", []), "P")
        self.assertIsNone(sn.find_shortname_collision(self.sn_path, "PKM", "Pokemon"))
        sn.save_shortname_entry(self.sn_path, "PK2", "Pokemon")
        self.assertEqual(sn.load_shortname_map({"shortname_file": str(self.sn_path)}),
                         [("PK2", "Pokémon")])
        self.assertTrue(sn.verify_shortname_entry(self.sn_path, "PK2", "Pokemon"))
        sn.remove_shortname_entry(self.sn_path, "Pokemon")
        self.assertEqual(sn.load_shortname_map({"shortname_file": str(self.sn_path)}), [])

    def test_tagger_parenthetical_collab_and_crossover_treat_accents_as_same(self):
        sub_map = {
            "pokemon": {"franchise": "Pokemon"},
            "pikachu": {"franchise": "Pokémon", "character": "Pikachu"},
            "eevee": {"franchise": "Pokemon", "character": "Eevee"},
        }
        layout = _base_layout(franchises={"Pokémon": {"style": "flat"}})
        known = tagger._build_known_franchise_index(sub_map, layout)
        rem, fran = tagger.extract_parenthetical_franchise("Pikachu (Pokemon)", known)
        self.assertEqual(rem, "Pikachu")
        self.assertEqual(fran, "Pokemon")  # exact match in sub_map wins

        known_only_accent = tagger._build_known_franchise_index({}, layout)
        _, fran2 = tagger.extract_parenthetical_franchise("Pikachu (Pokemon)", known_only_accent)
        self.assertEqual(fran2, "Pokémon")

        char_index = tagger._build_character_index(sub_map)
        # Same franchise under different accent spelling is NOT a collab or crossover.
        self.assertEqual(tagger._apply_collab("Pikachu", char_index, "Pokemon"), ["Pokemon"])
        self.assertEqual(
            tagger._apply_group_crossover(["Pikachu", "Eevee"], char_index, "Pokemon"),
            (["Pokemon"], False),
        )


class DualSpellingConfigTest(unittest.TestCase):
    """Refinement #8: when BOTH 'Pokémon' and 'Pokemon' are configured, each keeps
    its own folder, shortname and alias; find, save, remove and undo touch only
    the targeted one."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="accents-dual-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.layout_path = self.tmp / "layout.json"
        self.sn_path = self.tmp / "known_series_names.txt"
        self.sa_path = self.tmp / "series_aliases.json"

    def test_find_route_and_sync_keep_both_spellings_separate(self):
        layout = _base_layout(
            franchises={
                "Pokémon": {"style": "flat"},
                "Pokemon": {"style": "nested", "characters": ["Pikachu"]},
            },
            franchise_aliases={
                "Café": "Pokémon",
                "Cafe": "Pokemon",
            },
            shortname_file=self.sn_path,
        )
        self.sn_path.write_text("PKA = Pokémon\nPKB = Pokemon\n", encoding="utf-8", newline="")
        entries = sn.load_shortname_map(layout)

        sn.save_series_alias("Pokémon", "TargetAccent", self.sa_path)
        # Add the second spelling directly to simulate both configured.
        raw_sa = sn.load_series_aliases(self.sa_path)
        raw_sa["Pokemon"] = "TargetPlain"
        sn.save_series_aliases(raw_sa, self.sa_path)
        aliases = sn.load_series_aliases(self.sa_path)

        # Find / canonicalize / resolve / match_shortname
        self.assertEqual(sn.lookup_ci(layout["franchises"], "Pokémon")[0], "Pokémon")
        self.assertEqual(sn.lookup_ci(layout["franchises"], "Pokemon")[0], "Pokemon")
        self.assertEqual(sn.canonicalize_series("Pokémon", aliases), "TargetAccent")
        self.assertEqual(sn.canonicalize_series("Pokemon", aliases), "TargetPlain")
        self.assertEqual(sn.resolve_franchise("Pokémon", layout), ("Pokémon", "identity"))
        self.assertEqual(sn.resolve_franchise("Pokemon", layout), ("Pokemon", "identity"))
        self.assertEqual(sn.resolve_franchise("Café", layout), ("Pokémon", "aliased"))
        self.assertEqual(sn.resolve_franchise("Cafe", layout), ("Pokemon", "aliased"))
        self.assertEqual(sn.match_shortname("Pokémon", entries), "PKA")
        self.assertEqual(sn.match_shortname("Pokemon", entries), "PKB")

        # Routing & Sync agree on each folder's own style
        r_accent = archive.route_entry({"franchise": ["Pokémon"], "character_guess": ["Pikachu"]}, layout, entries)
        r_plain = archive.route_entry({"franchise": ["Pokemon"], "character_guess": ["Pikachu"]}, layout, entries)
        self.assertEqual(r_accent.dest_dir, "Pokémon")
        self.assertEqual(r_plain.dest_dir, "Pokemon/Pikachu")
        self.assertTrue(sync.dest_dir_is_known("Pokémon", layout))
        self.assertFalse(sync.dest_dir_is_known("Pokémon/Pikachu", layout))
        self.assertTrue(sync.dest_dir_is_known("Pokemon/Pikachu", layout))

    def test_save_remove_and_undo_touch_only_the_right_spelling(self):
        # 1. Franchise aliases (layout) + undo
        layout = _base_layout(
            franchises={"FolderA": {"style": "flat"}, "FolderB": {"style": "flat"}},
            franchise_aliases={"Pokémon": "FolderA", "Pokemon": "FolderB"},
            shortname_file=self.sn_path,
        )
        sn.save_layout(layout, self.layout_path)

        before = copy.deepcopy(layout)
        sn.save_franchise_alias("Pokemon", "FolderA", layout, self.layout_path)
        self.assertEqual(layout["franchise_aliases"], {"Pokémon": "FolderA", "Pokemon": "FolderA"})
        edit = undolog.layout_edit(before, layout)
        with mock.patch.object(undolog, "save_layout",
                               side_effect=lambda l: sn.save_layout(l, self.layout_path)):
            self.assertEqual(undolog.undo_edits([edit], layout), [])
        self.assertEqual(layout["franchise_aliases"], {"Pokémon": "FolderA", "Pokemon": "FolderB"})

        sn.remove_franchise_alias("Pokemon", layout, self.layout_path)
        self.assertEqual(layout["franchise_aliases"], {"Pokémon": "FolderA"})

        # 2. Series aliases + undo
        sn.save_series_aliases({"Pokémon": "CanonA", "Pokemon": "CanonB"}, self.sa_path)
        prior = sn.load_series_aliases(self.sa_path)["Pokemon"]
        sn.save_series_alias("Pokemon", "CanonC", self.sa_path)
        self.assertEqual(sn.load_series_aliases(self.sa_path), {"Pokémon": "CanonA", "Pokemon": "CanonC"})
        sa_edit = {"op": "series_alias", "variant": "Pokemon", "canonical": "CanonC", "prior": prior}
        with mock.patch.object(undolog, "load_series_aliases",
                               side_effect=lambda: sn.load_series_aliases(self.sa_path)), \
                mock.patch.object(undolog, "save_series_aliases",
                                  side_effect=lambda a: sn.save_series_aliases(a, self.sa_path)):
            self.assertEqual(undolog.undo_edits([sa_edit], layout), [])
        self.assertEqual(sn.load_series_aliases(self.sa_path), {"Pokémon": "CanonA", "Pokemon": "CanonB"})

        sn.remove_series_alias("Pokemon", self.sa_path)
        self.assertEqual(sn.load_series_aliases(self.sa_path), {"Pokémon": "CanonA"})

        # 3. Shortname entries + collision + undo
        self.sn_path.write_text("PKA = Pokémon\nPKB = Pokemon\n", encoding="utf-8", newline="")
        self.assertEqual(sn.find_shortname_collision(self.sn_path, "PKA", "Pokemon"), "Pokémon")
        prior_line = sn.shortname_line(self.sn_path, "Pokemon")
        self.assertEqual(prior_line, "PKB = Pokemon")
        sn.save_shortname_entry(self.sn_path, "PKC", "Pokemon")
        self.assertEqual(sn.load_shortname_map({"shortname_file": str(self.sn_path)}),
                         [("PKA", "Pokémon"), ("PKC", "Pokemon")])
        sn_edit = {"op": "shortname", "path": str(self.sn_path), "code": "PKC", "full": "Pokemon",
                   "prior_line": prior_line, "existed": True}
        self.assertEqual(undolog.undo_edits([sn_edit], layout), [])
        self.assertEqual(sn.load_shortname_map({"shortname_file": str(self.sn_path)}),
                         [("PKA", "Pokémon"), ("PKB", "Pokemon")])

        sn.remove_shortname_entry(self.sn_path, "Pokemon")
        self.assertEqual(sn.load_shortname_map({"shortname_file": str(self.sn_path)}),
                         [("PKA", "Pokémon")])


class PlainConfigUnchangedTest(unittest.TestCase):
    """Refinement #8: a config with no accented names behaves identically across
    routing, shortname matching, and Sync."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="accents-plain-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.archive_dir = self.tmp / "archive"
        (self.archive_dir / "Genshin Impact" / "Hu Tao").mkdir(parents=True)
        (self.archive_dir / "Genshin Impact" / "Others_Group").mkdir(parents=True)
        (self.archive_dir / "Azur Lane").mkdir(parents=True)
        (self.archive_dir / "Others" / "Known Series").mkdir(parents=True)
        self.sn_path = self.tmp / "known_series_names.txt"
        self.sn_path.write_text("BTR = Bocchi the Rock\nNIKKE = NIKKE The Goddess of Victory\n",
                                encoding="utf-8", newline="")
        self.layout = _base_layout(
            franchises={
                "Genshin Impact": {"style": "nested", "characters": ["Hu Tao", "Raiden"]},
                "Azur Lane": {"style": "flat"},
            },
            franchise_aliases={"Azure Lane": "Azur Lane"},
            character_aliases={"Genshin Impact": {"Raiden Shogun": "Raiden"}},
            shortname_file=self.sn_path,
        )
        self.entries = sn.load_shortname_map(self.layout)

    def test_routing_shortname_and_sync_unchanged(self):
        # Nested single character, alias, flat via franchise alias, shortname exact & prefix
        r1 = archive.route_entry({"franchise": ["Genshin Impact"], "character_guess": ["Hutao"]},
                                 self.layout, self.entries)
        self.assertEqual((r1.action, r1.dest_dir), ("move", "Genshin Impact/Hu Tao"))

        r2 = archive.route_entry({"franchise": ["Azure Lane"], "character_guess": ["Belfast"]},
                                 self.layout, self.entries)
        self.assertEqual((r2.action, r2.dest_dir), ("move", "Azur Lane"))

        r3 = archive.route_entry({"franchise": ["Bocchi the Rock!"], "character_guess": []},
                                 self.layout, self.entries)
        self.assertEqual((r3.action, r3.dest_dir, r3.filename_suffix),
                         ("move", "Others/Known Series", "BTR"))

        self.assertEqual(sn.match_shortname("NIKKE", self.entries), "NIKKE")
        self.assertEqual(sn.match_shortname("bocchi the rock!", self.entries), "BTR")

        # Sync build_plan: unchanged vs moved_ok vs moved_unknown
        img_ok = self.archive_dir / "Genshin Impact" / "Hu Tao" / "t3_1.png"
        img_moved = self.archive_dir / "Azur Lane" / "t3_2.png"
        img_bad = self.archive_dir / "Mystery" / "t3_3.png"
        img_bad.parent.mkdir(parents=True)
        for p in (img_ok, img_moved, img_bad):
            Image.new("RGB", (4, 4)).save(p)

        manifest = {
            "t3_1": {"post_id": "t3_1", "status": "archived", "archive_path": "Genshin Impact/Hu Tao/t3_1.png"},
            "t3_2": {"post_id": "t3_2", "status": "archived", "archive_path": "Others/Known Series/t3_2.png"},
            "t3_3": {"post_id": "t3_3", "status": "archived", "archive_path": "Azur Lane/t3_3.png"},
        }
        plan = sync.build_plan(manifest, self.layout, self.archive_dir)
        by_key = {item.key: item.bucket for item in plan.items}
        self.assertEqual(by_key, {
            "t3_1": sync.UNCHANGED,
            "t3_2": sync.MOVED_OK,
            "t3_3": sync.MOVED_UNKNOWN,
        })
        self.assertEqual(plan.audit, [])


class ResolveAndReviewAccentIntegrationTest(unittest.TestCase):
    """Checks resolve.on_create_new_folder / on_learn_save and review validation
    & Settings with accented franchise spellings."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = Path(tempfile.mkdtemp(prefix="accents-ui-"))
        layout = _base_layout(
            franchises={"Pokémon": {"style": "flat"}},
            franchise_aliases={"Pokémon": "Pokémon", "Pokemon": "Pokémon"},
            shortname_file="known_series_names.txt",
        )
        (cls._tmp / "layout.json").write_text(json.dumps(layout, indent=2), encoding="utf-8")
        (cls._tmp / "data").mkdir()
        (cls._tmp / "data" / "series_aliases.json").write_text(
            json.dumps({"aliases": {"Café": "Pokémon", "Cafe": "Pokémon"}}, indent=2),
            encoding="utf-8",
        )
        (cls._tmp / "known_series_names.txt").write_text("PKA = Pokémon\nPKB = Pokemon\n",
                                                         encoding="utf-8", newline="")
        shutil.copy(REPO / "examples" / "subreddit_map.example.json", cls._tmp / "subreddit_map.json")
        (cls._tmp / "staging").mkdir()
        img = cls._tmp / "staging" / "t3_1.png"
        Image.new("RGB", (8, 8)).save(img)
        (cls._tmp / "manifest.json").write_text(json.dumps({
            "t3_1": {
                "post_id": "t3_1", "title": "Pic", "subreddit": "S",
                "permalink": "https://reddit.com/r/S/comments/1/",
                "local_path": str(img), "fetched_at": "2026-01-01T00:00:00+00:00",
                "status": "approved", "franchise": ["UnmappedSeries"],
                "character_guess": [], "crossover": False,
            }
        }, indent=2), encoding="utf-8")
        (cls._tmp / "archive").mkdir()
        cls._sandbox = ReviewSandbox(cls._tmp)
        cls.review = cls._sandbox.activate()
        cls.resolve = cls.review.resolve
        cls.resolve.archive_dir = cls._tmp / "archive"
        cls.resolve.reload_state()

    @classmethod
    def tearDownClass(cls):
        cls._sandbox.deactivate()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_review_franchise_validation_accepts_accent_variant(self):
        self.assertEqual(self.review._franchise_validation_md(["Pokemon"]), "")

    def test_settings_rename_clash_between_dual_spellings(self):
        intent, label, _v, interactive = self.review._form_intent(
            "Pokemon", "Pokémon", ["Pokemon", "Pokémon"], sn.same_series_name, "franchise alias"
        )
        self.assertEqual(intent, "rename_clash")
        self.assertFalse(interactive)
        self.assertIn("Pokémon", label)

    def test_resolve_create_new_folder_rejects_accent_duplicate(self):
        token = self.resolve.page_token()
        out = self.resolve.on_create_new_folder("Pokemon", "flat", token)
        self.assertIn("already exists", out[0])
        self.assertIn("Pokémon", out[0])


class ResolveNewFolderReachesTagTest(unittest.TestCase):
    """Resolve's "create new folder" must leave the tag routing to that folder, even
    when a "no folder yet" (null) alias stands in the way, and one Undo reverses it."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = Path(tempfile.mkdtemp(prefix="accents-newfolder-"))
        (cls._tmp / "data").mkdir()
        (cls._tmp / "archive").mkdir()
        cls._write({}, "Pokemon", {})
        shutil.copy(REPO / "examples" / "subreddit_map.example.json", cls._tmp / "subreddit_map.json")
        cls._sandbox = ReviewSandbox(cls._tmp)
        cls.resolve = cls._sandbox.activate().resolve
        cls.resolve.archive_dir = cls._tmp / "archive"

    @classmethod
    def tearDownClass(cls):
        cls._sandbox.deactivate()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    @classmethod
    def _write(cls, franchise_aliases, tag, series_aliases):
        layout = _base_layout(franchises={"Azur Lane": {"style": "flat"}},
                              franchise_aliases=franchise_aliases,
                              shortname_file="known_series_names.txt")
        (cls._tmp / "layout.json").write_text(json.dumps(layout, indent=2), encoding="utf-8")
        (cls._tmp / "known_series_names.txt").write_text("", encoding="utf-8")
        (cls._tmp / "data" / "series_aliases.json").write_text(
            json.dumps({"aliases": series_aliases}), encoding="utf-8")
        (cls._tmp / "staging").mkdir(exist_ok=True)
        img = cls._tmp / "staging" / "t3_1.png"
        Image.new("RGB", (8, 8)).save(img)
        (cls._tmp / "manifest.json").write_text(json.dumps({"t3_1": {
            "post_id": "t3_1", "title": "Pic", "subreddit": "S",
            "permalink": "https://reddit.com/r/S/comments/1/", "local_path": str(img),
            "fetched_at": "2026-01-01T00:00:00+00:00", "status": "approved",
            "franchise": [tag], "character_guess": [], "crossover": False}}), encoding="utf-8")

    def _check(self, tag, folder, aliases, expected_aliases, series_aliases=None):
        resolve = self.resolve
        self._write(aliases, tag, series_aliases or {})
        resolve.reload_state()
        before = json.loads((self._tmp / "layout.json").read_text(encoding="utf-8"))
        self.assertEqual(len(resolve.rows), 1)

        resolve.on_create_new_folder(folder, "flat", resolve.page_token())
        saved = json.loads((self._tmp / "layout.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["franchise_aliases"], expected_aliases)
        route = archive.route_entry(resolve.manifest["t3_1"], saved, [], resolve.series_aliases)
        self.assertEqual((route.action, route.dest_dir), ("move", folder))
        self.assertEqual(resolve.rows, [])
        self.assertTrue((self._tmp / "archive" / folder).is_dir())

        resolve.on_undo(resolve.page_token())
        self.assertEqual(json.loads((self._tmp / "layout.json").read_text(encoding="utf-8")), before)
        self.assertEqual(resolve.layout, before)
        self.assertEqual(len(resolve.rows), 1)
        self.assertFalse((self._tmp / "archive" / folder).exists())

    def test_null_alias_is_replaced_when_the_folder_name_matches_the_tag(self):
        for tag, folder in (("Pokemon", "Pokémon"), ("pokemon", "Pokemon"),
                            ("Nikke", "NIKKE!"), ("Pokemon", "Pokemon")):
            with self.subTest(tag=tag, folder=folder):
                self._check(tag, folder, {"Azure Lane": "Azur Lane", tag: None},
                            {"Azure Lane": "Azur Lane", tag: folder})

    def test_no_alias_is_added_when_the_tag_already_reaches_the_folder(self):
        self._check("Pokemon", "Pokémon", {}, {})

    def test_null_alias_behind_a_series_alias_is_replaced(self):
        self._check("PKMN", "Pokémon", {"Pokemon": None}, {"Pokemon": "Pokémon"},
                    series_aliases={"PKMN": "Pokemon"})

    def test_different_folder_name_still_gets_an_alias(self):
        self._check("Pokemon", "Pocket Monsters", {}, {"Pokemon": "Pocket Monsters"})


class NormalizingCacheTest(unittest.TestCase):
    """A lookup that matches nothing compares every configured name twice, so each
    string's normalized form is worked out once and kept, up to a limit."""

    def test_repeat_lookups_do_not_normalize_again(self):
        table = {f"Cache Séries {i}": i for i in range(50)}
        sn.lookup_ci(table, "no such cached séries")
        with mock.patch.object(sn, "unicodedata") as counted:
            self.assertEqual(sn.lookup_ci(table, "no such cached séries"), (None, None))
        self.assertEqual(counted.mock_calls, [])

    def test_caches_are_bounded_and_accept_none(self):
        for helper in (sn.strip_latin_accents, sn._normalize_series_name,
                       sn._normalize_series_name_folded):
            with self.subTest(helper=helper.__name__):
                self.assertIsNotNone(helper.cache_info().maxsize)
                self.assertEqual(helper(None), "")
                self.assertEqual(helper(""), "")


if __name__ == "__main__":
    unittest.main()
