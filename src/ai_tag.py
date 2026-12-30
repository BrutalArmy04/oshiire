"""Slice 4: run the WD14 AI fallback tagger over manifest.json for entries
the fast metadata path (tag.py) left unresolved. NOT wired into ingest.py --
must be invoked explicitly:  python src/ai_tag.py [--force]
"""
import argparse
import sys
import time
from pathlib import Path

from PIL import UnidentifiedImageError

import runlock
from ai_tagger import UnreadableImageError, guess_franchise_and_character_ai, model_is_cached
from hash_index import _print_progress
from manifest import load_manifest, save_manifest
from tag import print_table

DOWNLOAD_NOTICE = "Downloading the AI tagging model (one time, about 450 MB)..."
SAVE_EVERY = 25


def _announce_download_if_needed():
    """Say so once, in plain words, when the first tagging call is about to
    download the model -- otherwise a first run looks frozen for minutes."""
    try:
        cached = model_is_cached()
    except Exception:
        return  # a cache check must never stop tagging
    if not cached:
        print(DOWNLOAD_NOTICE, flush=True)


def _is_candidate(entry: dict, force: bool) -> bool:
    if entry.get("status") != "pending_review":
        return False
    if entry.get("guess_source") == "manual":
        return False
    if entry.get("guess_confidence") in ("high", "medium"):
        return False           # metadata already resolved it well
    if entry.get("guess_source") == "ai" and not force:
        return False           # already tried; don't re-run the model every invocation
    return True


def run_ai_tagging(manifest: dict, force: bool = False, *, save=None) -> list:
    todo = [
        entry for entry in manifest.values()
        if _is_candidate(entry, force)
        and entry.get("local_path")
        and Path(entry["local_path"]).exists()  # can't run AI without the image; leave metadata result untouched
    ]
    if not todo:
        return []

    _announce_download_if_needed()  # before the tagger first loads the model

    tagged = []
    unsaved = 0
    total = len(todo)
    done = 0
    printed_progress = False
    started = time.monotonic()

    try:
        for i, entry in enumerate(todo, start=1):
            local_path = entry["local_path"]
            try:
                franchise_list, guess = guess_franchise_and_character_ai(
                    local_path, entry.get("franchise", [])
                )
            except (UnreadableImageError, UnidentifiedImageError) as exc:
                print(
                    f"\n  ! skipped (unreadable): {local_path} -- {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
            else:
                entry.update(
                    franchise=franchise_list,
                    character_guess=guess.name,
                    guess_confidence=guess.confidence,
                    guess_source="ai",
                )
                # status and crossover are deliberately never touched here.
                tagged.append(entry)
                unsaved += 1
                if save is not None and unsaved >= SAVE_EVERY:
                    save(manifest)
                    unsaved = 0

            done = i
            _print_progress(done, total, started)
            printed_progress = True
    finally:
        if printed_progress:
            _print_progress(done, total, started, final=True)
        if save is not None and unsaved > 0:
            save(manifest)
            unsaved = 0

    return tagged


def main() -> None:
    parser = argparse.ArgumentParser(description="Slice 4: WD14 AI fallback tagging.")
    parser.add_argument("--force", action="store_true",
                         help="Re-run AI even on entries already guess_source == 'ai'")
    args = parser.parse_args()
    runlock.guard("AI tagging")

    manifest = load_manifest()
    try:
        tagged = run_ai_tagging(manifest, force=args.force, save=save_manifest)
    except KeyboardInterrupt:
        print("Interrupted -- finished AI tagging was saved.", file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        print(f"AI tagging failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
    print_table(tagged)
    print(f"ai_tagged={len(tagged)}")


if __name__ == "__main__":
    main()
