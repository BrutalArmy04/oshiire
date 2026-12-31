"""Slice 4: WD14 AI fallback character tagger. The only module that imports
imgutils/onnxruntime, per tagger.py's "no torch/imgutils import here or
anywhere else" rule. Mirrors tagger.py's two-tier shape:
guess_franchise_and_character_ai() for the driver (needs franchise too),
guess_character_ai() as the thin seam-shaped wrapper.

Only runs on images the metadata path (tagger.py) left unresolved -- see
ai_tag.py for the selection logic. Never sets crossover or status.
"""
import contextlib
import re
import sys

import notelemetry  # noqa: F401  (before anything that imports huggingface_hub)
from PIL import Image
from imgutils.tagging import wd14
from imgutils.tagging.wd14 import get_wd14_tags

from shortname import dedupe_names, normalize_name_key, strip_latin_accents
from tagger import Guess


class UnreadableImageError(Exception):
    """The image file could not be opened or decoded."""


def _open_image(image_path):
    try:
        img = Image.open(image_path)
        try:
            img.load()
        except Exception:
            img.close()
            raise
        return img
    except (OSError, Image.DecompressionBombError, SyntaxError, ValueError, EOFError) as exc:
        raise UnreadableImageError(f"Could not open image {image_path}: {exc}") from exc

# The one Hugging Face repo get_wd14_tags() loads its ONNX model from. imgutils
# 0.19 has no constant for it -- it is a literal inside wd14._get_wd14_model --
# so it is named once here, and tests/test_setup_window.py checks that literal
# is still in imgutils' source so an upgrade can't silently change it.
WD14_EMBEDDINGS_REPO = "deepghs/wd14_tagger_with_embeddings"


def model_files(model_name=None):
    """[(repo_id, filename), ...] -- exactly the files get_wd14_tags() downloads
    for `model_name` (default: imgutils' own default model), built from imgutils'
    constants: the ONNX model from the embeddings repo, the label CSV from the
    model's own repo. Used to pre-download the model and to check the cache."""
    name = model_name or wd14._DEFAULT_MODEL_NAME
    folder = wd14.MODEL_NAMES[name]
    return [
        (WD14_EMBEDDINGS_REPO, f"{folder}/{wd14.MODEL_FILENAME}"),
        (folder, wd14.LABEL_FILENAME),
    ]


def model_is_cached(model_name=None):
    """True when every file of the default model is already in the local
    Hugging Face cache (no network)."""
    from huggingface_hub import try_to_load_from_cache
    return all(isinstance(try_to_load_from_cache(repo, filename), str)
               for repo, filename in model_files(model_name))


def download_model(model_name=None):
    """Download the default model's files into the Hugging Face cache, one at a
    time. huggingface_hub locks each file, so a concurrent download of the same
    file by ai_tag.py waits for this one and then reuses it."""
    from huggingface_hub import hf_hub_download
    return [hf_hub_download(repo_id=repo, filename=filename)
            for repo, filename in model_files(model_name)]


@contextlib.contextmanager
def _offline():
    """huggingface_hub makes no request inside this block. It reads HF_HUB_OFFLINE
    from the environment only once, when it is imported, and checks its own
    constant on every request, so the constant is what has to change."""
    from huggingface_hub import constants
    before = constants.HF_HUB_OFFLINE
    constants.HF_HUB_OFFLINE = True
    try:
        yield
    finally:
        constants.HF_HUB_OFFLINE = before


def _load_model():
    """What get_wd14_tags() loads first. imgutils keeps both in memory."""
    wd14._get_wd14_model(wd14._DEFAULT_MODEL_NAME)
    wd14._get_wd14_labels(wd14._DEFAULT_MODEL_NAME, True)


def _get_tags(img):
    """get_wd14_tags without contacting Hugging Face when the model is already
    here. Only a model that can't be loaded that way is worth trying online: any
    other error is about the image and is raised as it is."""
    def tags():
        return get_wd14_tags(
            img, character_threshold=AI_CHARACTER_THRESHOLD_FLOOR, no_underline=True)

    if not model_is_cached():
        return tags()
    with _offline():
        try:
            return tags()
        except Exception:
            try:
                _load_model()
            except Exception as exc:
                problem = exc
            else:
                raise
    print(f"The downloaded AI model couldn't be loaded ({type(problem).__name__}); "
          "checking it online.", file=sys.stderr)
    return tags()


# Provisional thresholds, sanity-checked against real staging/ images during
# Slice 4 Step 1 (confidence on genuine matches came back 0.98-0.99, well
# clear of these bands).
AI_CHARACTER_THRESHOLD_FLOOR = 0.30   # floor passed to get_wd14_tags(); below
                                       # this WD14 itself never returns the tag
AI_CONFIDENCE_HIGH = 0.85             # matches WD14's own default character_threshold
AI_CONFIDENCE_MEDIUM = 0.60
MAX_GROUP_CHARACTERS = 6              # cap on co-occurring "high" tags treated as a group shot

# WD14 character tags are usually "name (franchise_slug)" (e.g.
# "yoimiya (genshin impact)") but well-known names sometimes come back bare,
# e.g. "yae miko", "raiden shogun" -- confirmed on real staging images.
_TAG_FRANCHISE_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")
_PUNCT_RE = re.compile(r"[^a-z0-9 ]+")


def _split_tag(tag: str):
    """Returns (name, slug_or_None)."""
    match = _TAG_FRANCHISE_RE.match(tag)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return tag.strip(), None


def _normalize_for_match(s: str) -> str:
    return _PUNCT_RE.sub("", strip_latin_accents(s).lower()).strip()


def _franchise_matches_hint(slug: str, hints: list) -> bool:
    """Same fuzzy substring-containment style as tagger.py's
    _lookup_home_franchise, but normalized first: WD14 slugs never contain
    punctuation, while manifest franchise strings sometimes do
    ("NieR: Automata", "Re:Zero"), so a raw substring check would falsely
    reject correct matches."""
    norm_slug = _normalize_for_match(slug)
    for hint in hints:
        norm_hint = _normalize_for_match(hint)
        if norm_hint and (norm_hint in norm_slug or norm_slug in norm_hint):
            return True
    return False


def _humanize_slug(slug: str) -> str:
    return " ".join(w.capitalize() for w in slug.split(" ") if w)


def _merge_duplicate_candidates(candidates):
    titled = [c[0].title() for c in candidates]
    kept_names = dedupe_names(titled)
    by_key = {}
    for (_raw_name, slug, score), display_name in zip(candidates, titled):
        key = normalize_name_key(display_name) or display_name
        if key not in by_key:
            by_key[key] = [display_name, slug, score]
        elif by_key[key][1] is None and slug is not None:
            by_key[key][1] = slug
    return [tuple(by_key[normalize_name_key(name) or name]) for name in kept_names]


def guess_franchise_and_character_ai(image_path, franchise_hint=None):
    """Returns (franchise_list, Guess). No crossover element -- AI never sets
    crossover; that stays exactly as metadata/human left it."""
    franchise_hint = list(franchise_hint or [])
    with _open_image(image_path) as img:
        _, _, character_tags = _get_tags(img)

    candidates = [(*_split_tag(tag), score) for tag, score in character_tags.items()]

    if franchise_hint:
        # A tag with no franchise slug can't confirm OR contradict the hint --
        # keep it. Only reject tags whose slug names a different franchise
        # (a spurious cross-franchise tag).
        candidates = [
            c for c in candidates
            if c[1] is None or _franchise_matches_hint(c[1], franchise_hint)
        ]

    if not candidates:
        # Empty list, not an "Unknown" placeholder -- see the same decision in
        # tagger.py's no-name path. "zero" confidence is what says the model
        # found nothing; the character list must only ever hold real names.
        return franchise_hint, Guess([], "zero", "ai")

    candidates.sort(key=lambda c: c[2], reverse=True)
    top_score = candidates[0][2]

    if top_score >= AI_CONFIDENCE_HIGH:
        eligible = [c for c in candidates if c[2] >= AI_CONFIDENCE_HIGH]
        chosen = _merge_duplicate_candidates(eligible)[:MAX_GROUP_CHARACTERS]
        confidence = "high"
    elif top_score >= AI_CONFIDENCE_MEDIUM:
        eligible = [c for c in candidates if c[2] >= AI_CONFIDENCE_MEDIUM]
        chosen = _merge_duplicate_candidates(eligible)[:1]
        confidence = "medium"
    else:
        eligible = [c for c in candidates if c[2] >= AI_CHARACTER_THRESHOLD_FLOOR]
        chosen = _merge_duplicate_candidates(eligible)[:1]
        confidence = "low"

    names = [c[0] for c in chosen]

    if franchise_hint:
        franchise_list = franchise_hint  # unchanged -- metadata already knew it
    else:
        franchise_list = []
        for c in chosen:
            if not c[1]:
                continue  # bare tag, no slug to infer franchise from
            human = _humanize_slug(c[1])
            if human not in franchise_list:
                franchise_list.append(human)

    return franchise_list, Guess(names, confidence, "ai")


def guess_character_ai(image_path, franchise_hint=None) -> Guess:
    """Thin wrapper matching the guess_character(image_path, ...) seam shape."""
    _, guess = guess_franchise_and_character_ai(image_path, franchise_hint)
    return guess
