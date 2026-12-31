"""Slice 3a: archive routing engine. Given approved manifest entries, compute
where each one belongs per layout.json and (only with --apply) move it out of
staging/ into ARCHIVE_DIR. Dry-run (default) prints the planned table and
touches nothing on disk -- no file moves, no manifest writes. Never creates a
destination directory; anything that doesn't resolve to an existing folder is
flagged for Slice 3b's review UI instead.
"""
import argparse
import filecmp
import json
import os
import re
import shutil
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

import runlock
from hash_index import DEFAULT_DB, record_indexed_file
from manifest import load_manifest, save_manifest
from shortname import (
    canonicalize_series,
    franchise_folder_and_def,
    is_group_routed,
    leaves_archive,
    load_layout,
    load_series_aliases,
    load_shortname_map,
    lookup_ci,
    match_shortname,
    normalize_name_key,
    resolve_character,
    resolve_franchise,
    reversed_name_variant,
)

ORIGINAL_RE = re.compile(
    r"\[\s*(?:original(?:\s+character)?|oc|artist(?:['’]s|s)?\s+original)\s*\]",
    re.IGNORECASE,
)


@dataclass
class RouteResult:
    action: str  # "move" or "flag"
    dest_dir: Optional[str] = None       # relative to ARCHIVE_DIR, POSIX-style
    filename_suffix: Optional[str] = None  # e.g. "BtR" for shortname style
    note: Optional[str] = None           # e.g. "alias", "OC" -- shown in table
    flag_reason: Optional[str] = None
    flag_detail: Optional[str] = None


def is_original(title: str) -> bool:
    return bool(ORIGINAL_RE.search(title or ""))


def distinct_characters(character_list, folder_name: str, franchise_def: dict, layout: dict):
    """Collapse a character list to one item per ACTUAL character, in order.

    Returns [(tag_name, matched_subfolder_or_None)]. Two names collapse when
    they resolve to the same subfolder (an alias and the folder name itself),
    or -- for names that resolve to nothing -- when they differ only in
    spacing/casing/punctuation ("Hu Tao" from a title vs "Hutao" from the
    subreddit map, which routinely arrive on the same entry).

    Routing counts characters to decide single-character vs Others_Group, so
    the count has to be of characters, not of spellings: two spellings of one
    character used to file as a group shot of one person."""
    identities = []
    seen = set()
    for name in character_list:
        matched = resolve_character(folder_name, franchise_def, name, layout)
        key = normalize_name_key(matched or name) or (matched or name)
        if key in seen:
            continue
        seen.add(key)
        identities.append((name, matched))
    return identities


def route_entry(entry: dict, layout: dict, shortname_entries: list,
                series_aliases: Optional[dict] = None) -> RouteResult:
    franchise_list = entry.get("franchise") or []
    character_list = entry.get("character_guess") or []
    crossover = entry.get("crossover", False)
    title = entry.get("title", "")
    special = layout["special_folders"]
    primary_franchise = franchise_list[0] if franchise_list else None

    if crossover:
        return RouteResult("move", special["crossover"], note="crossover")

    if entry.get("archive_override") == "unknown_source":
        return RouteResult("move", special["others_unknown_source"], note="manual override")

    if entry.get("archive_override") == "artist_original":
        return RouteResult("move", special["others_oc"], note="manual override: OC")

    if entry.get("archive_override") == "known_series":
        code = match_shortname(primary_franchise, shortname_entries, series_aliases) if primary_franchise else None
        if code:
            return RouteResult(
                "move",
                special["others_known_series"],
                filename_suffix=code,
                note="manual override: known series",
            )
        return RouteResult(
            "flag",
            flag_reason="known_series_override_unresolved",
            flag_detail=f"archive_override='known_series' but no shortname entry found for '{primary_franchise}'",
        )

    if primary_franchise:
        folder_name, status = resolve_franchise(primary_franchise, layout, series_aliases)

        if status == "aliased" and folder_name is None:
            return RouteResult(
                "flag",
                flag_reason="no_folder_alias",
                flag_detail=f"franchise_aliases maps '{primary_franchise}' to null -- no folder exists yet",
            )

        matched_folder, franchise_def = lookup_ci(layout.get("franchises", {}), folder_name)
        if matched_folder is not None:
            folder_name = matched_folder
            style = franchise_def["style"]
            note = "alias" if status == "aliased" else None

            if style == "flat":
                return RouteResult("move", folder_name, note=note)

            if style == "nested":
                same_series_group = entry.get("same_series_group", False)
                identities = distinct_characters(character_list, folder_name, franchise_def, layout)
                group_dir = f"{folder_name}/{layout['group_subfolder']}"
                if same_series_group or len(identities) >= 2:
                    return RouteResult("move", group_dir, note=note)

                char_name, matched = identities[0] if identities else (None, None)

                # A recorded "always file this name to the group folder" is a
                # user directive, so it is checked BEFORE the roster match: an
                # explicit answer outranks an incidental subfolder of the same
                # name, and the Settings panel -- not a roster edit -- is where
                # it gets retracted.
                #
                # Two group-routed names on one entry are no dedup hazard:
                # distinct_characters keys on the RESOLVED subfolder, and a name
                # with no subfolder resolves to None and keys on itself, so they
                # stay two identities and take the len >= 2 branch above -- the
                # same destination this returns.
                if char_name and is_group_routed(folder_name, char_name, layout):
                    return RouteResult("move", group_dir, note=note)

                if matched:
                    return RouteResult("move", f"{folder_name}/{matched}", note=note)

                if franchise_def.get("fallback") == "root":
                    return RouteResult("move", folder_name, note=note)

                # char_name is None when nothing was identified at all (an
                # empty character list, which is what the taggers now emit
                # instead of an "Unknown" placeholder) -- say that plainly
                # rather than flagging a character called 'None'.
                subject = f"character '{char_name}'" if char_name else "an untagged image"
                return RouteResult(
                    "flag",
                    flag_reason="needs_folder",
                    flag_detail=f"No subfolder for {subject} in {folder_name}",
                )

        # Unmapped (or aliased/identity to a folder that isn't defined) -> try
        # the shortname file before giving up.
        shortname = match_shortname(primary_franchise, shortname_entries, series_aliases)
        if shortname:
            return RouteResult(
                "move",
                special["others_known_series"],
                filename_suffix=shortname,
                note="shortname",
            )

        if status == "unmapped":
            return RouteResult(
                "flag",
                flag_reason="unresolved_franchise",
                flag_detail=f"Franchise '{primary_franchise}' has no folder or alias configured in layout.json",
            )

        return RouteResult(
            "flag",
            flag_reason="needs_shortname",
            flag_detail=f"No shortname entry for franchise '{primary_franchise}'; propose one",
        )

    if is_original(title):
        return RouteResult("move", special["others_oc"], note="OC")

    return RouteResult("move", special["others_unknown_source"], note="unidentified")


def _dest_filename(local_path: Path, suffix: Optional[str]) -> str:
    if not suffix:
        return local_path.name
    return f"{local_path.stem}_{suffix}{local_path.suffix}"


def _avoid_collision(dest_dir: Path, filename: str):
    """Returns (final_filename, collided). Never overwrites an existing file
    at the destination -- if one is already there, appends _2, _3, ... before
    the extension until landing on a name that doesn't exist yet."""
    dest_path = dest_dir / filename
    if not dest_path.exists():
        return filename, False

    stem = Path(filename).stem
    suffix = Path(filename).suffix
    n = 2
    while True:
        candidate = f"{stem}_{n}{suffix}"
        if not (dest_dir / candidate).exists():
            return candidate, True
        n += 1


def _setting_outside(entry, dest_dir, layout, series_aliases) -> str:
    """Which setting sends this entry to `dest_dir`, outside the archive, and where
    it is changed."""
    for key, value in layout["special_folders"].items():
        if value == dest_dir:
            return (f"'{key}' under special_folders is '{value}'. "
                    "Change it in layout.json.")

    tag = (entry.get("franchise") or [""])[0]
    folder, franchise_def = franchise_folder_and_def(tag, layout, series_aliases)
    if folder is None:
        return f"The folder is '{dest_dir}'. Change it in layout.json."
    if leaves_archive(folder):
        alias, target = lookup_ci(layout.get("franchise_aliases") or {},
                                  canonicalize_series(tag, series_aliases))
        if target is not None:
            return (f"The franchise alias '{alias}' points to '{target}'. "
                    "Change it in Manage > Settings > Franchise aliases.")
        return (f"The series folder is named '{folder}'. "
                "Change it under franchises in layout.json.")

    last = dest_dir[len(folder) + 1:]
    if last == layout.get("group_subfolder"):
        return f"group_subfolder is '{last}'. Change it in layout.json."
    aliases = (layout.get("character_aliases") or {}).get(folder) or {}
    for name in entry.get("character_guess") or []:
        for variant, target in aliases.items():
            if target == last and normalize_name_key(variant) in (
                    normalize_name_key(name), normalize_name_key(reversed_name_variant(name) or "")):
                return (f"The character alias '{variant}' in {folder} points to '{target}'. "
                        "Change it in Manage > Settings > Character aliases.")
    return (f"The character folder in {folder} is named '{last}'. "
            "Change it under franchises in layout.json.")


def _wallpaper_dirs(entry, special):
    """[(target, configured folder)] for the wallpaper copies this entry asks for."""
    wanted = entry.get("wallpaper", "none")
    return [(name, special[f"wallpaper_{name}"]) for name in ("pc", "phone")
            if wanted in (name, "both")]


def _outside_problem(entry, result, filename, layout, series_aliases) -> Optional[str]:
    """Why this entry must not be filed: something configured leads out of the
    archive. None when every destination, wallpaper copies included, is inside.
    Decided on the names alone, so a slow or missing drive doesn't matter."""
    if leaves_archive(result.dest_dir):
        return _setting_outside(entry, result.dest_dir, layout, series_aliases)
    if "/" in filename or "\\" in filename:
        return (f"The shortname code '{result.filename_suffix}' can't be part of a file name. "
                "Change it in Manage > Settings > Shortnames.")
    special = layout["special_folders"]
    targets = _wallpaper_dirs(entry, special)
    for key, folder in ([("root", special["wallpaper_root"])] if targets else []) + targets:
        if leaves_archive(folder):
            return (f"'wallpaper_{key}' under special_folders is '{folder}'. "
                    "Change it in layout.json, or set this image's Wallpaper to none.")
    return None


def _is_inside(row) -> bool:
    """The check again, on the finished path, just before a file is written."""
    if leaves_archive(row["dest_rel"]):
        return False
    root = row.get("archive_dir")
    return root is None or Path(os.path.normpath(row["dest_path"])).is_relative_to(
        os.path.normpath(root))


def plan_moves(manifest: dict, layout: dict, shortname_entries: list, archive_dir: Path,
               series_aliases: Optional[dict] = None):
    """Returns (rows, skipped_status_counts). Each row is a dict describing
    one approved entry's planned outcome; nothing here touches disk."""
    rows = []
    skipped_status_counts = {}
    special = layout["special_folders"]

    for post_id, entry in manifest.items():
        status = entry.get("status")
        if status != "approved":
            skipped_status_counts[status] = skipped_status_counts.get(status, 0) + 1
            continue

        local_path = Path(entry["local_path"])
        if not local_path.exists():
            rows.append({
                "post_id": post_id,
                "entry": entry,
                "outcome": "missing_file",
                "franchise": entry.get("franchise") or [],
                "characters": entry.get("character_guess") or [],
                "dest_display": "-",
                "note": f"staging file not found: {local_path}",
            })
            continue

        result = route_entry(entry, layout, shortname_entries, series_aliases)

        if result.action == "flag":
            rows.append({
                "post_id": post_id,
                "entry": entry,
                "outcome": "flag",
                "franchise": entry.get("franchise") or [],
                "characters": entry.get("character_guess") or [],
                "dest_display": "-",
                "note": f"{result.flag_reason}: {result.flag_detail}",
                "flag_reason": result.flag_reason,
                "flag_detail": result.flag_detail,
            })
            continue

        wanted_filename = _dest_filename(local_path, result.filename_suffix)
        problem = _outside_problem(entry, result, wanted_filename, layout, series_aliases)
        if problem:
            detail = f"This image would be filed outside the archive folder. {problem}"
            rows.append({
                "post_id": post_id,
                "entry": entry,
                "outcome": "flag",
                "franchise": entry.get("franchise") or [],
                "characters": entry.get("character_guess") or [],
                "dest_display": "-",
                "note": f"outside_archive: {detail}",
                "flag_reason": "outside_archive",
                "flag_detail": detail,
            })
            continue

        dest_dir = archive_dir / result.dest_dir

        if not dest_dir.exists():
            rows.append({
                "post_id": post_id,
                "entry": entry,
                "outcome": "flag",
                "franchise": entry.get("franchise") or [],
                "characters": entry.get("character_guess") or [],
                "dest_display": "-",
                "note": f"missing_directory: {result.dest_dir}/ does not exist under ARCHIVE_DIR",
                "flag_reason": "missing_directory",
                "flag_detail": f"Destination directory '{result.dest_dir}' does not exist under ARCHIVE_DIR",
                "dest_dir": result.dest_dir,
            })
            continue

        dest_filename, collided = _avoid_collision(dest_dir, wanted_filename)
        dest_path = dest_dir / dest_filename

        note_parts = [result.note] if result.note else []
        if collided:
            note_parts.append(f"renamed to avoid overwriting existing '{wanted_filename}'")
        note = f"({', '.join(note_parts)})" if note_parts else ""

        rows.append({
            "post_id": post_id,
            "entry": entry,
            "outcome": "move",
            "franchise": entry.get("franchise") or [],
            "characters": entry.get("character_guess") or [],
            "dest_display": f"{result.dest_dir}/{dest_filename}",
            "note": note,
            "local_path": local_path,
            "dest_path": dest_path,
            "dest_rel": f"{result.dest_dir}/{dest_filename}",
            "archive_dir": archive_dir,
        })

        # Wallpaper copies ride alongside a successful move only -- a flagged
        # or missing-file entry has no fixed archive location yet to copy
        # from, so wallpaper copying waits for a future run once it's routed.
        for target_name, target_folder in _wallpaper_dirs(entry, special):
            wp_dir = archive_dir / special["wallpaper_root"] / target_folder
            wp_dir_rel = f"{special['wallpaper_root']}/{target_folder}"

            if not wp_dir.exists():
                rows.append({
                    "post_id": post_id,
                    "entry": entry,
                    "outcome": "copy_missing_directory",
                    "franchise": entry.get("franchise") or [],
                    "characters": entry.get("character_guess") or [],
                    "dest_display": "-",
                    "note": f"wallpaper dir missing: {wp_dir_rel}/",
                })
                continue

            wp_filename, wp_collided = _avoid_collision(wp_dir, dest_filename)
            wp_note_parts = [f"wallpaper copy ({target_name})"]
            if wp_collided:
                wp_note_parts.append(f"renamed to avoid overwriting existing '{dest_filename}'")

            rows.append({
                "post_id": post_id,
                "entry": entry,
                "outcome": "copy",
                "copy_target": target_name,
                "franchise": entry.get("franchise") or [],
                "characters": entry.get("character_guess") or [],
                "dest_display": f"{wp_dir_rel}/{wp_filename}",
                "note": f"({', '.join(wp_note_parts)})",
                # The copy source is the primary move's destination, which only
                # exists on disk once that move row has actually been applied.
                # plan_moves always appends an entry's copy rows immediately
                # after its move row, and apply_moves processes rows in list
                # order, so the source is guaranteed to exist by the time this
                # copy runs.
                "source_path": dest_path,
                "dest_path": wp_dir / wp_filename,
                "dest_rel": f"{wp_dir_rel}/{wp_filename}",
                "archive_dir": archive_dir,
            })

    return rows, skipped_status_counts


def print_table(rows) -> None:
    if not rows:
        print("(no approved entries to route)")
        return

    columns = ["post_id", "franchise", "character(s)", "action", "destination", "note"]
    table_rows = [columns]
    for row in rows:
        action = {
            "move": "MOVE",
            "flag": "FLAG",
            "missing_file": "MISSING_FILE",
            "copy": "COPY",
            "copy_missing_directory": "COPY_MISSING_DIR",
        }[row["outcome"]]
        table_rows.append([
            row["post_id"],
            ", ".join(row["franchise"]) or "-",
            ", ".join(row["characters"]) or "-",
            action,
            row["dest_display"],
            row["note"],
        ])

    widths = [max(len(r[i]) for r in table_rows) for i in range(len(columns))]
    for r in table_rows:
        print(" | ".join(cell.ljust(widths[i]) for i, cell in enumerate(r)))


def print_summary(rows, skipped_status_counts) -> None:
    would_move = sum(1 for r in rows if r["outcome"] == "move")
    flagged = [r for r in rows if r["outcome"] == "flag"]
    missing_file = sum(1 for r in rows if r["outcome"] == "missing_file")
    copies = [r for r in rows if r["outcome"] == "copy"]
    copy_missing_dir = sum(1 for r in rows if r["outcome"] == "copy_missing_directory")

    flag_breakdown = {}
    for r in flagged:
        flag_breakdown[r["flag_reason"]] = flag_breakdown.get(r["flag_reason"], 0) + 1
    flag_str = ", ".join(f"{k}={v}" for k, v in sorted(flag_breakdown.items())) or "none"

    copy_breakdown = {}
    for r in copies:
        copy_breakdown[r["copy_target"]] = copy_breakdown.get(r["copy_target"], 0) + 1
    copy_str = ", ".join(f"{k}={v}" for k, v in sorted(copy_breakdown.items())) or "none"

    skipped_total = sum(skipped_status_counts.values())
    skipped_str = ", ".join(f"{k}={v}" for k, v in sorted(skipped_status_counts.items())) or "none"

    print()
    print(f"would_move: {would_move}")
    print(f"flagged_for_review: {len(flagged)}  ({flag_str})")
    print(f"missing_staging_file: {missing_file}")
    print(f"wallpaper_copies: {len(copies)}  ({copy_str})")
    print(f"wallpaper_dir_missing: {copy_missing_dir}")
    print(f"skipped (not approved): {skipped_total}  ({skipped_str})")


def _record_in_index(dest_path: Path, dest_rel: str, entry: dict) -> int:
    """Add a just-filed file to the pHash duplicate index. Returns 1 if written.

    Why here: the moment a file lands in ARCHIVE_DIR it drops out of the review
    UI's staging corpus, and until the index knows about it, it is compared
    against NOTHING -- which is how a stale index quietly stops catching real
    duplicates. The entry already carries the hash imagemeta.py computed at
    review time, at the index's own depth, so this costs one INSERT and never
    re-reads the image.

    Best-effort by design. The index is a convenience, `hash_index.py build`
    is the source of truth for it, and an entry with no cached hash (anything
    filed before imagemeta.py existed) is simply left for that sweep. Nothing
    here may ever fail an archiving run: the files have already moved, and the
    manifest write that records where they went still has to happen.
    """
    phash = entry.get("phash")
    if not phash:
        return 0
    try:
        stat = dest_path.stat()
        written = record_indexed_file(
            DEFAULT_DB, dest_rel, phash, stat.st_size, stat.st_mtime,
            entry.get("width"), entry.get("height"),
        )
    except (OSError, sqlite3.Error) as exc:
        print(f"  warning: could not index {dest_rel}: {exc}", file=sys.stderr)
        return 0
    return 1 if written else 0


# Save the manifest this often during an apply, so a hard kill (where no
# `finally` runs) can only leave this many files' records behind.
SAVE_EVERY = 25


@dataclass
class ApplyProgress:
    """What an apply run has done so far. The caller passes it in so the numbers
    survive an exception."""
    moved: int = 0
    copied: set = field(default_factory=set)       # dest_rel of each wallpaper copy made
    leftovers: list = field(default_factory=list)  # filed, but still in staging too
    manifest_saved: bool = False


class _NewFileCopy:
    """shutil.copy2 that never overwrites, and remembers whether IT created the
    destination -- the only case in which a failed write may be cleaned up."""

    def __init__(self):
        self.created = False

    def __call__(self, src, dst):
        with open(dst, "xb"):
            self.created = True
        return shutil.copy2(src, dst)


def _settle_failed_write(source: Path, dest: Path, created: bool) -> bool:
    """After a move or copy raised: True when `dest` is nevertheless a complete
    copy of `source`. A partial file is deleted only when this run created it
    and the source is still there to compare with; anything uncertain is left
    in place and reported."""
    if not os.path.lexists(dest):
        return False
    if not created:
        print(f"  warning: left {dest} alone: this run did not create it by copying. "
              "Check it by hand.", file=sys.stderr)
        return False
    try:
        complete = filecmp.cmp(source, dest, shallow=False)
    except OSError as exc:
        print(f"  warning: could not check {dest} against {source} ({exc}). "
              "Nothing was deleted; the archive copy may be incomplete.", file=sys.stderr)
        return False
    if complete:
        return True
    try:
        os.unlink(dest)
        print(f"  removed the partial file {dest}", file=sys.stderr)
    except OSError as exc:
        print(f"  warning: could not remove the partial file {dest}: {exc}", file=sys.stderr)
    return False


def owed_wallpaper_copies(rows, progress: ApplyProgress) -> list:
    """Planned wallpaper copies whose main image is archived but whose copy was
    not made. Later runs only look at approved entries, so nothing retries these."""
    return [
        row for row in rows
        if row["outcome"] in ("copy", "copy_missing_directory")
        and row["entry"].get("status") == "archived"
        and row.get("dest_rel") not in progress.copied
    ]


def apply_moves(manifest: dict, rows, progress: Optional[ApplyProgress] = None) -> int:
    """Execute the planned rows. Returns how many files were added to the pHash
    index along the way (see _record_in_index)."""
    progress = ApplyProgress() if progress is None else progress
    try:
        return _apply_rows(manifest, rows, progress)
    finally:
        progress.manifest_saved = False
        save_manifest(manifest)
        progress.manifest_saved = True


def _apply_rows(manifest: dict, rows, progress: ApplyProgress) -> int:
    now = datetime.now(timezone.utc).isoformat()
    indexed = 0
    operations = 0
    refused = set()  # images not moved after all; their wallpaper copies have no source

    for row in rows:
        entry = row["entry"]

        if row["outcome"] in ("move", "copy") and (
                row["post_id"] in refused or not _is_inside(row)):
            if row["post_id"] not in refused:
                print(f"  warning: {row['post_id']} was not filed: {row['dest_path']} is "
                      "outside the archive folder.", file=sys.stderr)
            if row["outcome"] == "move":
                refused.add(row["post_id"])
                entry["archive_flag"] = "outside_archive"
                entry["archive_flag_detail"] = (
                    f"Not filed: '{row['dest_rel']}' is outside the archive folder.")
                entry["archive_flag_at"] = now
            continue

        if row["outcome"] == "move":
            if row["dest_path"].exists():
                raise RuntimeError(
                    f"Refusing to overwrite existing file at {row['dest_path']} "
                    f"(post_id={row['post_id']}) -- this should have been caught during planning."
                )
            interrupt = None
            copier = _NewFileCopy()
            try:
                shutil.move(str(row["local_path"]), str(row["dest_path"]), copy_function=copier)
            except BaseException as exc:
                if not _settle_failed_write(row["local_path"], row["dest_path"], copier.created):
                    raise
                progress.leftovers.append(row["local_path"])
                print(f"  warning: {row['post_id']} was filed, but its staging file could not "
                      f"be deleted: {row['local_path']} ({exc})", file=sys.stderr)
                if not isinstance(exc, Exception):  # Ctrl-C: record this file, then stop
                    interrupt = exc
            entry["status"] = "archived"
            entry["archive_path"] = row["dest_rel"]
            entry["archived_at"] = now
            entry.pop("archive_flag", None)
            entry.pop("archive_flag_detail", None)
            entry.pop("archive_flag_at", None)
            progress.moved += 1
            if interrupt is not None:
                raise interrupt
            indexed += _record_in_index(row["dest_path"], row["dest_rel"], entry)
        elif row["outcome"] == "flag":
            entry["archive_flag"] = row["flag_reason"]
            entry["archive_flag_detail"] = row["flag_detail"]
            entry["archive_flag_at"] = now
        elif row["outcome"] == "copy":
            if row["dest_path"].exists():
                raise RuntimeError(
                    f"Refusing to overwrite existing wallpaper copy at {row['dest_path']} "
                    f"(post_id={row['post_id']}) -- this should have been caught during planning."
                )
            interrupt = None
            copier = _NewFileCopy()
            try:
                copier(str(row["source_path"]), str(row["dest_path"]))
            except BaseException as exc:
                if not _settle_failed_write(row["source_path"], row["dest_path"], copier.created):
                    raise
                if not isinstance(exc, Exception):
                    interrupt = exc
            entry.setdefault("wallpaper_paths", []).append(row["dest_rel"])
            progress.copied.add(row["dest_rel"])
            if interrupt is not None:
                raise interrupt
            # A wallpaper copy is a second archive file of the same artwork, so
            # it belongs in the index too -- otherwise a `build` sweep would add
            # it later anyway and the two halves would disagree in between.
            # find_duplicates collapses the copies back into one banner.
            indexed += _record_in_index(row["dest_path"], row["dest_rel"], entry)
        # "missing_file"/"copy_missing_directory" rows: nothing to write. A
        # missing_file entry stays approved for a future run. A copy whose
        # wallpaper directory is missing is NOT retried once its main image is
        # archived, because plan_moves only looks at approved entries.

        if row["outcome"] in ("move", "copy"):
            operations += 1
            if operations % SAVE_EVERY == 0:
                save_manifest(manifest)

    return indexed


def print_stopped(rows, progress: ApplyProgress, exc: BaseException) -> None:
    """Explain an apply run that stopped early. The headline comes last because
    the app shows a failed step's last line as the reason."""
    planned = sum(1 for r in rows if r["outcome"] == "move")
    owed = owed_wallpaper_copies(rows, progress)
    if owed:
        print(f"\nWallpaper copies still owed ({len(owed)}). The main image is archived, so a "
              "later run will NOT retry these; make them by hand:", file=sys.stderr)
        for row in owed:
            target = (row["dest_display"] if row["outcome"] == "copy"
                      else row["note"])
            print(f"  {row['post_id']}: {row['entry']['archive_path']} -> {target}",
                  file=sys.stderr)
    if not progress.manifest_saved:
        print("\nWARNING: manifest.json could not be saved. Files moved since its last save "
              "are in the archive but still recorded as approved.", file=sys.stderr)
    print(f"\nStopped early: filed {progress.moved} of {planned} image(s), staging leftovers "
          f"{len(progress.leftovers)}. {type(exc).__name__}: {exc}", file=sys.stderr)


def get_archive_dir() -> Path:
    load_dotenv()
    archive_dir_value = os.environ.get("ARCHIVE_DIR")
    if not archive_dir_value:
        print("ARCHIVE_DIR is not set in .env. Add ARCHIVE_DIR=<path to your archive root> and retry.", file=sys.stderr)
        sys.exit(1)

    archive_dir = Path(archive_dir_value)
    if not archive_dir.exists():
        print(f"ARCHIVE_DIR does not exist: {archive_dir}", file=sys.stderr)
        sys.exit(1)

    return archive_dir


def check_statuses(manifest: dict) -> None:
    """Refuse to route a manifest containing an entry with no `status`.

    Every writer sets `status`, so a missing one is corruption -- a half-written
    entry or a hand-edit -- not an edge case. Routing is keyed entirely off that
    field, so continuing would mean archiving files on the strength of a record
    nobody can vouch for.

    This used to surface as a TypeError from print_summary's sort (str vs None),
    which failed loudly in the right place but named the sort rather than the
    entry, leaving the operator to go grepping. Failing loudly is correct and is
    kept; what is added is saying WHICH entries are broken. Runs before the
    dry-run table so a corrupt manifest can't reach --apply at all.
    """
    statusless = sorted(k for k, e in manifest.items()
                        if not isinstance(e, dict) or not e.get("status"))
    if not statusless:
        return
    shown = statusless[:10]
    print(
        f"Malformed manifest: {len(statusless)} entr"
        f"{'y has' if len(statusless) == 1 else 'ies have'} no 'status' field: "
        f"{', '.join(shown)}"
        f"{f' (and {len(statusless) - len(shown)} more)' if len(statusless) > len(shown) else ''}.\n"
        "Every stage routes off `status`, so these cannot be filed. Fix them in "
        "manifest.json before archiving.",
        file=sys.stderr,
    )
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Route approved manifest entries into the archive.")
    parser.add_argument("--apply", "--execute", dest="apply", action="store_true",
                         help="Actually move files and update the manifest. Default is dry-run.")
    parser.add_argument("--json", dest="json", action="store_true",
                         help="After the human table, print the plan rows as machine-readable "
                              "JSON lines (consumed by the app's Preview filing table).")
    args = parser.parse_args()
    if args.apply:  # the dry run only reads
        runlock.guard("File images")

    archive_dir = get_archive_dir()
    layout = load_layout()
    shortname_entries = load_shortname_map(layout)
    series_aliases = load_series_aliases()
    manifest = load_manifest()
    check_statuses(manifest)

    rows, skipped_status_counts = plan_moves(manifest, layout, shortname_entries, archive_dir, series_aliases)
    print_table(rows)
    print_summary(rows, skipped_status_counts)

    if args.json:
        print_plan_json(rows)

    if args.apply:
        actionable = [r for r in rows if r["outcome"] in ("move", "flag", "copy")]
        progress = ApplyProgress()
        try:
            indexed = apply_moves(manifest, actionable, progress)
        except (Exception, KeyboardInterrupt) as exc:
            sys.stdout.flush()
            print_stopped(rows, progress, exc)
            sys.exit(1)
        moved = sum(1 for r in actionable if r["outcome"] == "move")
        flagged = sum(1 for r in actionable if r["outcome"] == "flag")
        copied = sum(1 for r in actionable if r["outcome"] == "copy")
        print()
        print(f"Applied: moved {moved}, flagged {flagged}, wallpaper-copied {copied}, "
              f"staging leftovers {len(progress.leftovers)}.")
        print(f"Duplicate index: {indexed} new file(s) recorded in {DEFAULT_DB}.")
        print(leftovers_line(len(progress.leftovers)))
    else:
        print()
        print("Dry-run only -- nothing was moved. Re-run with --apply to perform these moves.")
        print(summary_line(rows))


def summary_line(rows) -> str:
    """The dry run's machine-readable last line, read by the app's Preview
    filing page (jobs.parse_summary) and hidden from its log. CLI users can
    ignore it. moves = images that would be filed, flagged = images that need
    Resolve first."""
    moves = sum(1 for r in rows if r["outcome"] == "move")
    flagged = sum(1 for r in rows if r["outcome"] == "flag")
    return f"OSHIIRE_SUMMARY moves={moves} flagged={flagged}"


def leftovers_line(count: int) -> str:
    """The apply run's machine-readable last line, read by the app's File images
    page (jobs.parse_leftovers) and hidden from its log."""
    return f"OSHIIRE_LEFTOVERS total={int(count)}"


# The Preview filing page renders the plan as a real table rather than parsing
# the padded text one. --json emits one machine-readable PLAN_PREFIX line per
# planned row; jobs.parse_plan_row reads them and they are hidden from the log,
# exactly like OSHIIRE_SUMMARY.
PLAN_PREFIX = "OSHIIRE_PLAN "

# Human-facing Status for one planned row. A single post id can appear on more
# than one row -- a move row plus a "wallpaper copy" row for the same artwork --
# and this column is what tells those apart at a glance.
_PLAN_STATUS = {
    "move": "move",
    "flag": "needs Resolve",
    "missing_file": "missing file",
    "copy_missing_directory": "wallpaper copy (needs folder)",
}


def _plan_status(row) -> str:
    if row["outcome"] == "copy":
        target = row.get("copy_target")
        return f"wallpaper copy ({target})" if target else "wallpaper copy"
    return _PLAN_STATUS.get(row["outcome"], row["outcome"])


def plan_display_rows(rows):
    """The plan as structured rows for the Preview filing table: one dict per
    planned row, with needs-Resolve (flag) rows first. Display only -- apply_moves
    still consumes the raw rows in their original order (a wallpaper copy must
    stay after the move it copies from)."""
    def to_dict(row):
        return {
            "image": row["post_id"],
            "franchise": ", ".join(row.get("franchise") or []) or "-",
            "character": ", ".join(row.get("characters") or []) or "-",
            "destination": row.get("dest_display") or "-",
            "status": _plan_status(row),
            "needs_resolve": row["outcome"] == "flag",
        }
    # sorted() is stable, so order WITHIN each group is the original plan order.
    return sorted((to_dict(r) for r in rows),
                  key=lambda d: 0 if d["needs_resolve"] else 1)


def print_plan_json(rows) -> None:
    """Emit one PLAN_PREFIX JSON line per planned row (see plan_display_rows).
    Read by the Preview filing page; CLI users and the log ignore these lines."""
    for row in plan_display_rows(rows):
        print(PLAN_PREFIX + json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
