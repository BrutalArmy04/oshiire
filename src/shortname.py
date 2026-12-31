"""Shared layout.json + shortname-file I/O, matching, and proposal helpers.

Used by archive.py (Slice 3a routing), resolve.py (Slice 3b flag resolution),
and review.py (Slice 2 review UI). Generic read/parse/write/match/propose over
layout.json and the shortname file, so all three call sites share one
implementation instead of drifting apart.

Name RESOLUTION (resolve_franchise / resolve_character / franchise_folder_and_def)
lives here too, rather than in archive.py, because all three UIs need it: the
review UI must know whether a typed character resolves to a folder in order to
offer to learn an alias, and it must not import Slice 3a's routing engine to
find out. The routing DECISIONS built on top of these (route_entry, the
precedence ladder, Others_Group/Crossover) stay in archive.py.
"""
import copy
import json
import os
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import Optional

import fsutil

LAYOUT_PATH = Path("layout.json")
SERIES_ALIASES_PATH = Path("data/series_aliases.json")


def load_layout(path: Path = LAYOUT_PATH) -> dict:
    if not path.exists():
        print(
            f"{path} not found. Copy examples/layout.example.json to {path} and fill in "
            "your archive layout, then retry.",
            file=sys.stderr,
        )
        sys.exit(1)
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_layout(layout: dict, path: Path = LAYOUT_PATH) -> None:
    """Atomic write, preserving layout.json's hand-curated key order -- no
    sort_keys, since the file is loaded, mutated in place, and re-dumped.

    `newline=""` so the "\\n" json.dump emits reaches disk as LF on every
    platform. Text mode's default (newline=None) translates it to the OS
    line ending, which makes the on-disk bytes depend on which machine
    happened to write the file -- see .gitattributes."""
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        json.dump(layout, f, indent=2, ensure_ascii=False)
    fsutil.replace(tmp_path, path)


def load_series_aliases(path: Path = SERIES_ALIASES_PATH) -> dict:
    """Returns the {variant_name: canonical_name} map, or {} when the file
    doesn't exist yet. Unlike load_layout this never exits -- the alias store
    is optional, and every caller must work fine without one."""
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        return json.load(f).get("aliases", {})


def save_series_aliases(aliases: dict, path: Path = SERIES_ALIASES_PATH) -> None:
    """Atomic write, same tmp+os.replace discipline as save_layout. Sorted,
    since this file has no hand-curated order to preserve.

    Load-mutate-redump, same as save_layout: the existing file is read as RAW
    JSON and only its "aliases" key is replaced, so any top-level sibling
    survives the write. Reading it back via load_series_aliases would NOT do --
    that strips the envelope down to .get("aliases") and the siblings with it.
    The example file already carries a top-level "_comment", and the Settings
    alias panel writes through here, so the envelope has to be preserved rather
    than rebuilt.

    A non-object top level is REFUSED with ValueError, never silently coerced to
    {} and overwritten: the Settings series panel writes the whole table through
    here, so flattening a malformed file would discard whatever the user
    actually had in it.

    `newline=""` for the same reason as save_layout: LF on disk everywhere."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError(
                f"{path} has a non-object top level "
                f"({type(loaded).__name__}); refusing to overwrite it."
            )
        data = loaded
    data["aliases"] = aliases
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
    fsutil.replace(tmp_path, path)


def canonicalize_series(name: str, aliases: Optional[dict]) -> str:
    """Maps a variant series name to its canonical name, case-insensitively.
    Returns `name` unchanged when there's no alias for it. Single-hop by
    design: save_series_alias resolves the target before storing, so an alias
    never points at another alias and no chain-following is needed here."""
    if not name or not aliases:
        return name
    matched, canonical = lookup_ci(aliases, name)
    return canonical if matched is not None else name


def _respell_key(table: dict, old: str, new: str) -> None:
    """Rename the key spelled exactly `old` to `new`, in place, keeping its value
    and position. Every other key is left alone."""
    items = [(new if key == old else key, value) for key, value in table.items()]
    table.clear()
    table.update(items)


def save_series_alias(variant: str, canonical: str, path: Path = SERIES_ALIASES_PATH,
                      respell: Optional[str] = None) -> dict:
    """Records variant -> canonical and returns the updated map. Resolves
    `canonical` through the existing aliases first, so pointing a new variant
    at something that is itself an alias stores the real canonical instead of
    building a chain."""
    aliases = load_series_aliases(path)
    resolved = canonicalize_series(canonical, aliases)
    # `respell` (Settings only) is the stored key that takes `variant` as its new spelling.
    if respell in aliases:
        _respell_key(aliases, respell, variant.strip())
    existing_key, _ = lookup_ci(aliases, variant.strip())
    stored_key = existing_key if existing_key is not None else variant.strip()
    aliases[stored_key] = resolved.strip()
    save_series_aliases(aliases, path)
    return aliases


def remove_series_alias(variant: str, path: Path = SERIES_ALIASES_PATH) -> dict:
    """Deletes the alias for `variant` and returns the updated map. The
    counterpart to save_series_alias, for retracting an alias recorded by
    mistake -- answering the review UI's "remember this?" prompt with the wrong
    target silently re-points every future tag of that name, and until now
    nothing but hand-editing the file could take it back.

    The key is matched the way canonicalize_series FINDS an alias -- an exact
    _normalize_series_name match first, then one without Latin accents -- so a
    variant is removed by the name that resolves it, not by the exact casing it happens to be stored
    under. Anything canonicalize_series would honour, this can retract; a
    caller reading a name off a UI label can never miss the key it can see.

    A variant that isn't there is a clean no-op: the file is not rewritten at
    all, so removing an already-absent alias can't touch its mtime or reorder
    anything. Removes every key that matches `variant` at that step, not just the
    first -- a file hand-edited to hold two casings of one name would otherwise
    keep resolving through the survivor."""
    aliases = load_series_aliases(path)
    target = _normalize_series_name(variant)
    doomed = [key for key in aliases if _normalize_series_name(key) == target] if target else []
    if not doomed:
        folded = _normalize_series_name_folded(variant)
        doomed = [key for key in aliases if _normalize_series_name_folded(key) == folded] if folded else []
    if not doomed:
        return aliases
    for key in doomed:
        del aliases[key]
    save_series_aliases(aliases, path)
    return aliases


def _alias_set(layout: dict, franchise_folder: str, variant: str, canonical: str) -> bool:
    """In-memory core of save_character_alias: store variant -> canonical in
    layout without persisting. Returns True iff the stored value changed.

    Split out so an intent-level writer (promote_character / merge_character)
    can compose an alias edit with a roster edit and reach disk through ONE
    save_layout -- a half-applied promotion is a routing bug, and two writers
    each saving for themselves is exactly how you get one.

    Resolves `canonical` single-hop through the existing table, same rule as
    save_character_alias, so a new variant pointed at something that is itself
    an alias stores the real target instead of building a chain."""
    table = layout.setdefault("character_aliases", {}).setdefault(franchise_folder, {})
    _, existing = _lookup_character(table, canonical)
    resolved = (existing if existing is not None else canonical).strip()
    stored_variant = (variant or "").strip()
    if table.get(stored_variant) == resolved:
        return False
    table[stored_variant] = resolved
    return True


def _alias_drop(layout: dict, franchise_folder: str, variant: str) -> bool:
    """In-memory core of remove_character_alias: drop every key normalizing to
    `variant`, prune an emptied franchise dict and then an emptied table.
    Returns True iff anything changed; see remove_character_alias for why it
    matches on normalize_name_key and why it removes ALL matches."""
    table = (layout or {}).get("character_aliases")
    franchise_table = (table or {}).get(franchise_folder)
    if not franchise_table:
        return False
    target = normalize_name_key(variant)
    doomed = [key for key in franchise_table if normalize_name_key(key) == target] if target else []
    if not doomed:
        return False
    for key in doomed:
        del franchise_table[key]
    if not franchise_table:
        del table[franchise_folder]
        if not table:
            layout.pop("character_aliases", None)
    return True


def save_character_alias(folder_name: str, variant: str, canonical: str,
                         layout: dict, path: Path = LAYOUT_PATH) -> dict:
    """Records a per-franchise character alias (variant -> canonical folder) and
    returns the updated layout. The character-level twin of save_series_alias.

    Scoped by franchise FOLDER because two franchises can have different
    characters sharing one short name -- a global store would make "Marine"
    ambiguous. Lives in layout.json's existing `character_aliases` rather than a
    data/ file of its own: that block is already {folder: {variant: canonical}}
    and is already the only thing character matching consults, so there is
    exactly one source of truth and hand-written entries keep working.

    Resolves `canonical` through the existing aliases first, so pointing a new
    variant at something that is itself an alias stores the real target instead
    of building a chain (same rule as save_series_alias). Writing goes through
    save_layout, so it is atomic (tmp file + os.replace)."""
    _alias_set(layout, folder_name, variant, canonical)
    save_layout(layout, path)
    return layout


def remove_character_alias(folder_name: str, variant: str, layout: dict,
                           path: Path = LAYOUT_PATH) -> dict:
    """Deletes the character alias for `variant` under `folder_name` and returns
    the updated layout. The counterpart to save_character_alias, and the
    character-level twin of remove_series_alias -- an alias answered with the
    wrong target at the review UI's prompt silently re-points every future tag
    of that name into the wrong character folder, and until now nothing but
    hand-editing layout.json could take it back.

    The key is matched through _lookup_character -- the SAME normalizer
    character matching uses, NOT lookup_ci's series rule -- so an alias is
    removed by any spelling that would resolve it ("hutao" retracts a "Hu Tao"
    key). Anything resolve_character would honour, this can retract; a caller
    reading a name off a UI label can never miss the key it can see.

    An absent franchise or key is a clean no-op: the file is not rewritten at
    all, so removing an already-absent alias can't touch layout.json's mtime or
    reorder its hand-curated keys. Removes every key that normalizes to
    `variant`, not just the first -- a hand-edited file holding two spellings of
    one name would otherwise keep resolving through the survivor. An emptied
    franchise dict (and then an emptied character_aliases table) is pruned, so
    retracting the only alias leaves layout.json as it was before it was
    recorded."""
    if _alias_drop(layout, folder_name, variant):
        save_layout(layout, path)
    return layout


def save_franchise_alias(variant, folder, layout, path=LAYOUT_PATH, respell=None):
    """Records a franchise alias (variant -> folder) and returns the updated
    layout. The franchise-level twin of save_character_alias, but FLAT.
    `folder` may be None, which writes JSON null -- the deliberate SHAPE meaning
    "franchise is known but has no folder yet" (archive.py reads null that way).
    A real folder name is stored stripped. Atomic via save_layout."""
    table = layout.setdefault("franchise_aliases", {})
    # `respell` (Settings only) is the stored key that takes `variant` as its new spelling.
    if respell in table:
        _respell_key(table, respell, variant.strip())
    existing_key, _ = lookup_ci(table, variant.strip())
    stored_key = existing_key if existing_key is not None else variant.strip()
    table[stored_key] = folder.strip() if folder else None
    save_layout(layout, path)
    return layout


def remove_franchise_alias(variant, layout, path=LAYOUT_PATH):
    """Deletes the franchise alias for `variant`; franchise-level twin of
    remove_series_alias. Key matched the way lookup_ci/resolve_franchise FIND
    it -- an exact _normalize_series_name match first, then one without Latin
    accents -- so it's removed by any spelling that resolves it. Removes every
    key that matches `variant` at that step.
    Absent key or missing table: clean no-op, file not rewritten. Emptied table
    pruned."""
    table = (layout or {}).get("franchise_aliases")
    if not table:
        return layout
    target = _normalize_series_name(variant)
    doomed = [k for k in table if _normalize_series_name(k) == target] if target else []
    if not doomed:
        folded = _normalize_series_name_folded(variant)
        doomed = [k for k in table if _normalize_series_name_folded(k) == folded] if folded else []
    if not doomed:
        return layout
    for k in doomed:
        del table[k]
    if not table:
        layout.pop("franchise_aliases", None)
    save_layout(layout, path)
    return layout


# ---------------------------------------------------------------------------
# Persistent answers to the review UI's character-alias prompt.
#
# Declining that prompt used to write nothing at all, so the same unmatched name
# was re-offered on every image that carried it, forever. These two tables are
# the durable answers: "this name always files to the group folder" and "stop
# asking about this name."
#
# They are TOP-LEVEL keys, deliberately not folded into `character_aliases`.
# That table is a variant -> canonical identity map -- every value in it is a
# real folder name, and resolve_character interpolates it straight into a path.
# A sentinel or a null value there would either build a literal bogus directory
# or force every reader to special-case it; the Settings panels read it as a
# plain identity map too. Both keys below are OPTIONAL: a layout.json with
# neither behaves exactly as it did before they existed, so there is no
# migration.
#
# Shape of both: {folder_name: [character_name, ...]}, keyed by the franchise
# FOLDER name for the same reason character_aliases is -- two franchises can
# have different characters sharing one short name.
# ---------------------------------------------------------------------------

CHARACTER_GROUP_ROUTE_KEY = "character_group_route"
CHARACTER_ALIAS_DISMISSED_KEY = "character_alias_dismissed"


def _stored_name_match(stored_names, character_name: str) -> Optional[str]:
    """The stored spelling in `stored_names` that `character_name` resolves to,
    or None.

    Matching is resolve_character's exact rule: normalize_name_key (casefold,
    drop every non-alphanumeric) with a second pass over reversed_name_variant
    for a two-token name. That equivalence has to hold, because the name asked
    about here is the name the prompt showed, and the name asked about LATER is
    whatever spelling the next post happens to carry -- if the two didn't
    compare the same way, an answered prompt would come back under a variant
    spelling. Reversing only the query is enough: the swap is symmetric, so a
    stored "Shinobu Kuki" is found by querying "Kuki Shinobu" and vice versa.

    Returning the stored spelling rather than a bool is what lets the remove_*
    functions retract by any spelling that would have matched -- anything
    settable is retractable.
    """
    if not stored_names or not character_name:
        return None
    for candidate in (character_name, reversed_name_variant(character_name)):
        if not candidate:
            continue
        target = normalize_name_key(candidate)
        if not target:
            continue
        for stored in stored_names:
            if normalize_name_key(stored) == target:
                return stored
    return None


def _character_name_list(layout: dict, key: str, folder_name: str) -> list:
    """The stored name list for one franchise folder, or [] when either the
    table or the folder is absent. Both keys are optional, so every read has to
    tolerate them missing entirely."""
    return ((layout or {}).get(key) or {}).get(folder_name) or []


def _add_character_name(layout: dict, key: str, folder_name: str, name: str,
                        path: Path) -> dict:
    """Append `name` to layout[key][folder_name] and persist. A name already
    present (by _stored_name_match, so a spacing/casing/order variant counts) is
    a clean no-op: nothing is appended and the file is not rewritten at all, so
    re-answering the same prompt can't grow a list of near-duplicates or churn
    layout.json's mtime."""
    existing = _character_name_list(layout, key, folder_name)
    if _stored_name_match(existing, name) is not None:
        return layout
    layout.setdefault(key, {}).setdefault(folder_name, []).append(name.strip())
    save_layout(layout, path)
    return layout


def _remove_character_name(layout: dict, key: str, folder_name: str, name: str,
                           path: Path) -> dict:
    """Drop every stored name that `name` matches, and persist.

    Removes ALL matches rather than the first, on the same reasoning as
    remove_series_alias: a hand-edited file holding two spellings of one name
    would otherwise keep answering through the survivor. An emptied folder entry
    (and then an emptied table) is pruned, so retracting the only answer leaves
    layout.json byte-identical to before it was given. A name that isn't there
    is a no-op that doesn't rewrite the file."""
    if _character_name_drop(layout, key, folder_name, name):
        save_layout(layout, path)
    return layout


def _character_name_drop(layout: dict, key: str, folder_name: str, name: str) -> bool:
    """In-memory core of _remove_character_name -- same all-matches removal and
    same pruning, but it neither saves nor returns the layout. Returns True iff
    anything changed.

    Exists so promote_character can clear a group-route pin as part of a larger
    edit that reaches disk through ONE save_layout."""
    table = (layout or {}).get(key)
    names = (table or {}).get(folder_name)
    if not names:
        return False
    survivors = [stored for stored in names if _stored_name_match([stored], name) is None]
    if len(survivors) == len(names):
        return False
    if survivors:
        table[folder_name] = survivors
    else:
        del table[folder_name]
        if not table:
            layout.pop(key, None)
    return True


def save_character_group_route(folder_name: str, name: str, layout: dict,
                               path: Path = LAYOUT_PATH) -> dict:
    """Record "always file `name` to this franchise's group subfolder" and
    return the updated layout. Read by archive.py's nested routing, which
    honours it ahead of a roster match, and by the review UI, which stops
    prompting about the name."""
    return _add_character_name(layout, CHARACTER_GROUP_ROUTE_KEY, folder_name, name, path)


def remove_character_group_route(folder_name: str, name: str, layout: dict,
                                 path: Path = LAYOUT_PATH) -> dict:
    """Retract a group route recorded by save_character_group_route."""
    return _remove_character_name(layout, CHARACTER_GROUP_ROUTE_KEY, folder_name, name, path)


def save_character_alias_dismissal(folder_name: str, name: str, layout: dict,
                                   path: Path = LAYOUT_PATH) -> dict:
    """Record "stop prompting about `name` for this franchise" and return the
    updated layout. Review-side ONLY -- this has no routing effect whatsoever.
    An unresolved character on a nested franchise without `"fallback": "root"`
    still flags needs_folder at archive time, which is intended: the reviewer
    said they didn't want to be asked, not that they'd decided where it goes."""
    return _add_character_name(layout, CHARACTER_ALIAS_DISMISSED_KEY, folder_name, name, path)


def remove_character_alias_dismissal(folder_name: str, name: str, layout: dict,
                                     path: Path = LAYOUT_PATH) -> dict:
    """Retract a dismissal recorded by save_character_alias_dismissal, so the
    review UI asks about the name again."""
    return _remove_character_name(layout, CHARACTER_ALIAS_DISMISSED_KEY, folder_name, name, path)


def is_group_routed(folder_name: str, character_name: str, layout: dict) -> bool:
    """Whether `character_name` is pinned to this franchise's group subfolder."""
    return _stored_name_match(
        _character_name_list(layout, CHARACTER_GROUP_ROUTE_KEY, folder_name),
        character_name,
    ) is not None


def is_alias_dismissed(folder_name: str, character_name: str, layout: dict) -> bool:
    """Whether the review UI has been told to stop asking about this name."""
    return _stored_name_match(
        _character_name_list(layout, CHARACTER_ALIAS_DISMISSED_KEY, folder_name),
        character_name,
    ) is not None


# ---------------------------------------------------------------------------
# Intent-level layout writers: "give this name its own folder" / "group this
# name under another folder."
#
# resolve_character consults character_aliases BEFORE the roster, so a name
# aliased to a group folder ("Sandrone" -> "Fatui") keeps resolving there even
# once it IS in the roster. Promoting a name therefore takes TWO edits -- drop
# the alias AND add the roster entry -- and grouping one takes the two inverse
# edits. Every caller that spelled those out by hand had to get both right and
# had to save twice; a run that applied one and not the other left layout.json
# in a state that routes to neither the old folder nor the new one.
#
# These two functions are that pair of edits expressed as the single intent
# they serve, applied in memory and persisted through ONE save_layout (or none
# at all, when nothing changed).
# ---------------------------------------------------------------------------


def _roster_add(layout: dict, franchise_folder: str, name: str) -> bool:
    """Append `name` to a franchise's `characters` roster in memory. Returns
    True iff it was added.

    Deduped with _stored_name_match, the same rule the answer tables use, so a
    spacing/casing/order variant already on the roster is a no-op -- a roster
    holding both "Kuki Shinobu" and "Shinobu Kuki" would be two folders'
    worth of intent for one character. The name is stored as given (stripped),
    never normalized: it becomes a real folder name on disk."""
    stripped = (name or "").strip()
    if not stripped:
        return False
    characters = layout["franchises"][franchise_folder].setdefault("characters", [])
    if _stored_name_match(characters, stripped) is not None:
        return False
    characters.append(stripped)
    return True


def _roster_drop(layout: dict, franchise_folder: str, name: str) -> bool:
    """Drop every roster entry `name` matches, in memory. Returns True iff
    anything was dropped.

    Removes ALL matches rather than the first, mirroring _remove_character_name
    and for the same reason: a hand-edited roster can hold two spellings of one
    character, and leaving the survivor keeps it resolving after a 'removal'.
    An emptied roster stays as an empty list -- unlike the optional answer
    tables, `characters` is part of the franchise's declared shape and every
    reader expects the key to be there."""
    franchise_def = ((layout or {}).get("franchises") or {}).get(franchise_folder)
    if not isinstance(franchise_def, dict):
        return False
    characters = franchise_def.get("characters")
    if not characters:
        return False
    survivors = [stored for stored in characters if _stored_name_match([stored], name) is None]
    if len(survivors) == len(characters):
        return False
    franchise_def["characters"] = survivors
    return True


def _resolved_franchise_key(layout: dict, franchise_folder: str):
    """(configured_key, franchise_def) for a franchise FOLDER name, raising
    ValueError when it isn't configured.

    Every write below goes through the CONFIGURED key rather than the caller's
    label: character_aliases and character_group_route are keyed by folder name
    with no case-insensitive read path of their own, so writing under a
    caller's casing would create a second, divergent table that nothing ever
    reads."""
    matched, franchise_def = lookup_ci((layout or {}).get("franchises") or {}, franchise_folder)
    if matched is None:
        raise ValueError(f"Unknown franchise folder: {franchise_folder!r}")
    return matched, franchise_def


def promote_character(franchise_folder: str, name: str, layout: dict,
                      path: Path = LAYOUT_PATH) -> dict:
    """Give `name` its own character subfolder under `franchise_folder`, and
    return the updated layout. The "unhook" half of the pair.

    Three edits, because three things can currently be sending the name
    somewhere else, and any one left behind wins over the new folder:
      - the character alias that points it at a group folder, dropped (it is
        consulted BEFORE the roster, so adding the roster entry alone changes
        nothing at all);
      - the roster entry itself, added (this is what resolve_character matches
        and what archive.py interpolates into the path);
      - any `character_group_route` pin for the name, cleared -- archive.py
        honours a pin ahead of a roster match, so a stale one would silently
        keep filing the promoted character into the group folder. Promoting is
        the more recent and more specific instruction, so it wins.
    The dismissal table is deliberately NOT touched: it is review-side only,
    has no routing effect, and "stop asking me about this name" stays true.

    Raises ValueError for an unconfigured franchise -- creating a roster under
    a folder that doesn't exist would flag every entry that reached it, with no
    hint of why. Writes at most once, and not at all when all three edits are
    already satisfied, so re-running it can't churn layout.json's mtime or
    reorder its hand-curated keys."""
    folder, _ = _resolved_franchise_key(layout, franchise_folder)

    changed = _alias_drop(layout, folder, name)
    changed |= _roster_add(layout, folder, name)
    changed |= _character_name_drop(layout, CHARACTER_GROUP_ROUTE_KEY, folder, name)

    if changed:
        save_layout(layout, path)
    return layout


def merge_character(franchise_folder: str, name: str, into: str, layout: dict,
                    path: Path = LAYOUT_PATH) -> dict:
    """File `name` under the existing `into` folder from now on, and return the
    updated layout. The "hook" half of the pair, and the exact inverse of
    promote_character -- this is the Saber/Artoria (or Sandrone/Fatui)
    consolidation primitive.

    `into` must ALREADY be on the franchise's roster. An alias pointing at a
    folder that doesn't exist resolves to nothing, so the entry flags
    needs_folder at archive time -- looking, from the review UI, exactly like
    an alias that was never recorded. Refusing up front is the only way that
    failure is visible at the moment it is caused.

    The alias value stored is the CONFIGURED roster spelling, never the
    caller's casing, so the path built from it points at the real folder on
    disk. Both edits land in one save_layout, and an already-satisfied merge
    writes nothing."""
    folder, franchise_def = _resolved_franchise_key(layout, franchise_folder)

    roster = (franchise_def or {}).get("characters") or []
    resolved_into, _ = _lookup_character(roster, into)
    if resolved_into is None:
        raise ValueError(
            f"{into!r} is not a character folder in {folder!r} -- an alias "
            "pointing at a folder that doesn't exist flags at archive time"
        )
    if _stored_name_match([resolved_into], name) is not None:
        raise ValueError(
            f"Cannot merge {name!r} into itself ({resolved_into!r}) -- that "
            "would drop the roster entry the alias points at"
        )

    changed = _roster_drop(layout, folder, name)
    changed |= _alias_set(layout, folder, name, resolved_into)

    if changed:
        save_layout(layout, path)
    return layout


# ---------------------------------------------------------------------------
# Intent-level SERIES writers: "give a series filed under Others/Known Series
# its own folder" / "create a brand-new series folder."
#
# The FRANCHISE-level twin of promote_character / merge_character: one named
# intent, applied in memory, persisted through ONE save_layout (or none when
# nothing changed), refusing incoherent input up front rather than leaving
# layout.json half-written.
#
# Two decisions shape everything here and must NOT be re-litigated:
#
#   1. The shortname file is NEVER written by these functions. The
#      "CODE = Full Name" line is the permanent decoder for the `_CODE` suffix
#      every already-filed image keeps in its filename; deleting it would strip
#      the meaning off those bytes on disk AND free the code for
#      propose_shortname_code to hand to a DIFFERENT series, giving one suffix
#      two meanings. Routing doesn't need it gone either -- route_entry resolves
#      layout.json franchises BEFORE the shortname fallback, and the "File as
#      Known Series" override still reuses the line. So promotion adds a
#      franchise folder and leaves the legend exactly where it is.
#
#   2. No file on disk is moved or renamed. layout.json decides where FUTURE
#      images file; the already-archived ones keep their `_CODE` filenames and
#      are dragged across by the user in their file browser, then reconciled by
#      the Sync tab (MOVED_OK). Nothing here writes inside ARCHIVE_DIR.
#
# Why the aliases are load-bearing: match_shortname matches a tag that is a
# LEADING TOKEN of a longer full name ("NIKKE" reaches "NIKKE The Goddess of
# Victory"), but resolve_franchise / lookup_ci do NOT -- they match a tag to a
# folder only on the whole normalized name. So a tag like "NIKKE" that used to
# reach the shortname entry by that leading-token rule does not resolve to a new
# "NIKKE The Goddess of Victory" folder on its own; without an explicit
# franchise_alias it would keep falling through to Others/Known Series. Each
# promoted tag therefore gets a franchise_alias pointing at the folder.
# ---------------------------------------------------------------------------

_INVALID_FOLDER_CHARS = '/\\<>:"|?*'
_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def folder_name_problem(name: str) -> Optional[str]:
    """Why `name` can't be a folder name on Windows/Drive, or None. Leading and
    trailing spaces are trimmed; a trailing dot, forbidden path characters,
    control characters, and Windows reserved device names are refused."""
    stripped = (name or "").strip()
    if not stripped:
        return "Type a folder name first."
    if any(ch in _INVALID_FOLDER_CHARS or ord(ch) < 32 for ch in stripped):
        return (
            f"{stripped!r} contains a character that a folder name can't hold "
            f"(one of {_INVALID_FOLDER_CHARS})."
        )
    if stripped.endswith("."):
        return f"{stripped!r} can't end with a dot."
    if stripped.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        return f"{stripped!r} is a reserved Windows name and can't be used as a folder."
    return None


def folder_path_problem(path: str) -> Optional[str]:
    """folder_name_problem for a folder that may be given as a path inside the
    archive ("Others/Known Series"): every part has to be a usable name."""
    stripped = (path or "").strip()
    if not stripped:
        return folder_name_problem(stripped)
    if any(not part.strip() for part in stripped.split("/")):
        return f"{stripped!r} has an empty part. Type a folder inside the archive, like Series/Name."
    return next(filter(None, map(folder_name_problem, stripped.split("/"))), None)


def leaves_archive(rel: str) -> bool:
    """True when `rel`, a configured folder or a path built from them, isn't
    inside the archive it is joined to: absolute, on a drive, or going up. Looks
    at the names only, never at the disk."""
    windows = PureWindowsPath(rel)
    if windows.drive or windows.root:  # a leading / counts as root, too
        return True
    return any(
        re.fullmatch(r"[A-Za-z]:", part)
        # Windows drops trailing dots and spaces, so ".. " is ".." as well.
        or (part.startswith("..") and not part.strip(". "))
        for part in re.split(r"[\\/]", rel))


def find_character_folder_match(characters, name: str):
    """Return (existing_folder, is_reversed) when `name` matches an existing
    folder in `characters` directly or via reversed_name_variant, else
    (None, False)."""
    existing, _ = _lookup_character(characters, name)
    if existing is not None:
        return existing, False
    swapped = reversed_name_variant(name)
    if swapped:
        existing_swapped, _ = _lookup_character(characters, swapped)
        if existing_swapped is not None:
            return existing_swapped, True
    return None, False


def find_character_alias_match(folder_name: str, franchise_def: dict, name: str, layout: dict):
    """Return the folder name `name` is already an alternate name for in
    `folder_name`, matching as resolve_character does (normalize_name_key,
    direct then two-token reversed), or None."""
    if not name or not folder_name:
        return None
    aliases = (layout.get("character_aliases") or {}).get(folder_name) or {}
    if not aliases:
        return None
    characters = (franchise_def or {}).get("characters") or []
    for candidate_name in (name, reversed_name_variant(name)):
        if not candidate_name:
            continue
        alias_key, alias_target = _lookup_character(aliases, candidate_name)
        if alias_key is not None and alias_target:
            matched, _ = _lookup_character(characters, alias_target)
            return matched if matched is not None else alias_target
    return None


def _validate_new_series_folder(layout: dict, folder: str) -> str:
    """Returns the stripped folder name, or raises ValueError when it can't be a
    NEW flat franchise folder in `layout`. The checks, and why each matters:

      - empty: there is no folder to create;
      - contains a character Windows/Drive forbids in a path segment
        (``/ \\ < > : " | ? *``), ends with a dot or space, or is a Windows
        reserved name (CON, PRN, AUX, NUL, COM1-9, LPT1-9): the name becomes
        a real directory, so one the filesystem would reject (or silently trim)
        must be refused here, not at move time;
      - already a `franchises` key (lookup_ci, the same case-insensitive rule
        routing uses): the folder already exists, so "create" is the wrong verb;
      - the first path segment of any `special_folders` value: "Others",
        "Crossover", "Wallpaper" and friends are reserved routing roots, and a
        franchise sharing that name would collide with a special route;
      - a `franchise_aliases` key (matched via lookup_ci: an exact
        _normalize_series_name match first, then one without Latin accents) whose
        value is anything OTHER than this same folder, INCLUDING an explicit
        null: resolve_franchise consults franchise_aliases BEFORE franchises, so
        such an alias would intercept the tag and send it elsewhere (or, for
        null, flag it), leaving the new folder unreachable. The message names
        the alias and its value and points at Settings -> Franchise aliases,
        where it is retracted."""
    stripped = (folder or "").strip()
    if not stripped:
        raise ValueError("Series folder name is empty.")
    if any(ch in stripped for ch in _INVALID_FOLDER_CHARS):
        raise ValueError(
            f"{stripped!r} contains a character that a folder name can't hold "
            f'(one of {_INVALID_FOLDER_CHARS}).'
        )
    if stripped.endswith((".", " ")):
        raise ValueError(f"{stripped!r} can't end with a dot or a space.")
    if stripped.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise ValueError(
            f"{stripped!r} is a reserved Windows name and can't be used as a folder."
        )

    matched, _ = lookup_ci((layout or {}).get("franchises") or {}, stripped)
    if matched is not None:
        raise ValueError(f"A series folder {matched!r} already exists.")

    folded = stripped.casefold()
    for value in ((layout or {}).get("special_folders") or {}).values():
        if not value:
            continue
        first_segment = str(value).strip("/").split("/")[0]
        if first_segment.casefold() == folded:
            raise ValueError(
                f"{stripped!r} is reserved -- it is the {first_segment!r} "
                "routing folder."
            )

    alias_key, alias_val = lookup_ci((layout or {}).get("franchise_aliases") or {}, stripped)
    if alias_key is not None and not (alias_val is not None and same_series_name(alias_val, stripped)):
        shown = alias_val if alias_val is not None else "null"
        raise ValueError(
            f"{stripped!r} is already an alias ({alias_key!r} -> {shown}) that would "
            "intercept it. Remove it under Settings -> Franchise aliases first."
        )

    return stripped


def create_series(folder: str, layout: dict, path: Path = LAYOUT_PATH) -> dict:
    """Create a new flat franchise folder `folder` in `layout`, and return the
    updated layout. Validates through _validate_new_series_folder (so a name the
    filesystem would reject, or one colliding with an existing folder, a
    reserved routing root, or an intercepting alias, is refused), then appends
    ``"<folder>": {"style": "flat"}`` to `franchises` and persists via
    save_layout.

    Appended at the END so layout.json's hand-curated franchise order survives
    -- the same reason save_layout never sorts keys. Flat only: this feature
    files a created/promoted series directly under its own folder, with no
    character subfolders (see the module header). Always a real change
    (validation refuses a folder that already exists), so there is no no-op path
    -- it either writes the new folder or raises."""
    name = _validate_new_series_folder(layout, folder)
    layout.setdefault("franchises", {})[name] = {"style": "flat"}
    save_layout(layout, path)
    return layout


def _apply_series_promotion(layout: dict, code: str, full_name: str,
                            into_folder: str, tags: list,
                            series_aliases: Optional[dict]) -> dict:
    """Pure in-memory core of the series promotion: hook every tag that used to
    reach the shortname entry `code` onto a flat franchise folder, creating that
    folder when it doesn't exist yet. NO I/O -- preview_series_promotion and
    promote_series wrap it. Returns a report dict:

        created       bool  -- a new flat folder was added
        folder        str   -- the CONFIGURED franchise key files land in
        aliases_added [(key, folder), ...]  -- franchise_aliases written
        skipped       [(tag, reason), ...]  -- tags deliberately left alone
        changed       bool  -- layout was mutated (a save is warranted)

    `into_folder` may name an EXISTING franchise (used as-is; it must be flat,
    else ValueError -- this feature files flat) or a NEW one (validated and
    created flat). Either way `folder` in the report is the configured key, via
    lookup_ci, exactly as franchise_folder_and_def re-keys it, so callers build
    paths and messages on the real on-disk spelling.

    For each tag in ``tags + [full_name]``, de-duplicated on
    _normalize_series_name:
      - if, AFTER the folder exists, resolve_franchise (re-keyed through
        lookup_ci the way franchise_folder_and_def does) already lands the tag
        on `folder`, nothing is done -- the folder's own identity match, or an
        existing alias pointing at it, already routes the tag;
      - else if the tag's canonical name is already a franchise_aliases key
        (with ANY value, including null), it is left untouched and recorded in
        `skipped`: an explicit alias the user wrote outranks inferred routing,
        and silently overwriting it here would lose that intent;
      - else a franchise_alias ``canonical-tag -> folder`` is added. The KEY is
        the CANONICALIZED tag, never the raw tag: resolve_franchise canonicalizes
        a tag through the series-alias store BEFORE consulting franchise_aliases,
        so a raw-tag key that differed from its canonical form would never be
        read.

    Why the aliases are needed at all (see the module header): match_shortname
    reaches the entry from a leading-token prefix of the full name, but
    resolve_franchise does not, so a tag like "NIKKE" would keep falling through
    to Others/Known Series unless an alias points it at the folder.

    `code` is not written anywhere -- the shortname line stays as the permanent
    `_CODE` decoder (decision 1 in the module header). It is in the signature so
    the three entry points share one shape and callers can log which entry was
    promoted."""
    matched, franchise_def = lookup_ci((layout or {}).get("franchises") or {}, into_folder)
    if matched is not None:
        style = (franchise_def or {}).get("style")
        if style != "flat":
            raise ValueError(
                f"{matched!r} is a {style!r} series, not flat -- this only files "
                "a series into one flat folder."
            )
        folder = matched
        created = False
    else:
        folder = _validate_new_series_folder(layout, into_folder)
        layout.setdefault("franchises", {})[folder] = {"style": "flat"}
        created = True

    aliases_added = []
    skipped = []
    seen = set()
    for tag in list(tags or []) + [full_name]:
        tag = (tag or "").strip()
        if not tag:
            continue
        tag_norm = _normalize_series_name(tag)
        if not tag_norm or tag_norm in seen:
            continue
        seen.add(tag_norm)

        landed, _ = franchise_folder_and_def(tag, layout, series_aliases)
        if landed is not None and landed == folder:
            continue

        canonical = canonicalize_series(tag, series_aliases)
        # lookup_ci matches franchise_aliases the same way resolve_franchise does
        # (exact first, then without Latin accents) -- so this finds the alias
        # that would intercept the tag.
        existing_key, existing_val = lookup_ci(
            (layout or {}).get("franchise_aliases") or {}, canonical
        )
        if existing_key is not None:
            shown = existing_val if existing_val is not None else "null"
            skipped.append((tag, f"already aliased to {shown}"))
            continue

        layout.setdefault("franchise_aliases", {})[canonical] = folder
        aliases_added.append((canonical, folder))

    return {
        "created": created,
        "folder": folder,
        "aliases_added": aliases_added,
        "skipped": skipped,
        "changed": created or bool(aliases_added),
    }


def preview_series_promotion(layout: dict, code: str, full_name: str,
                             into_folder: str, tags: list,
                             series_aliases: Optional[dict]) -> dict:
    """Dry-run of _apply_series_promotion on a DEEP COPY of `layout`, returning
    the same report without touching the caller's layout or the disk. The review
    UI calls this to describe an operation ("a new folder will be created",
    "these spellings will file there", "these are left alone") before the user
    commits. A ValueError (bad folder name, non-flat target) propagates
    unchanged so the UI can render it as a message."""
    return _apply_series_promotion(
        copy.deepcopy(layout), code, full_name, into_folder, tags, series_aliases
    )


def promote_series(code: str, full_name: str, into_folder: str, tags: list,
                   layout: dict, series_aliases: Optional[dict],
                   path: Path = LAYOUT_PATH) -> dict:
    """Apply the series promotion to the REAL `layout`, persisting through ONE
    save_layout iff anything changed, and return the report from
    _apply_series_promotion. Argument order mirrors promote_character (layout
    near the end) rather than the core's (layout first), because this is the call
    site the review UI holds.

    No save when the report's `changed` is False -- every tag already routed to
    the folder and no new folder was needed -- so re-applying can't churn
    layout.json's mtime or reorder its hand-curated keys. A ValueError is raised
    BEFORE any mutation (the folder-existence/flatness and name-validity checks
    all run first), so a refused call leaves `layout` untouched, exactly as
    promote_character does."""
    report = _apply_series_promotion(layout, code, full_name, into_folder, tags, series_aliases)
    if report["changed"]:
        save_layout(layout, path)
    return report


def _resolve_franchise_in_layout(name: str, layout: dict):
    aliases = layout.get("franchise_aliases", {})
    franchises = layout.get("franchises", {})
    matched, folder = _lookup_ci_exact(aliases, name)
    if matched is not None:
        return folder, "aliased"
    matched, _ = _lookup_ci_exact(franchises, name)
    if matched is not None:
        return matched, "identity"
    matched, folder = _lookup_ci_folded(aliases, name)
    if matched is not None:
        return folder, "aliased"
    matched, _ = _lookup_ci_folded(franchises, name)
    if matched is not None:
        return matched, "identity"
    return None, "unmapped"


def franchise_lookup_name(tag_name: str, layout: dict, series_aliases: Optional[dict] = None) -> str:
    """The name routing looks up in layout.json for `tag_name`: the tag itself, or
    the canonical name a series alias gives it. An exact series alias comes first,
    then the tag as layout.json spells it, then a series alias without accents. A
    franchise alias only takes effect when it is saved under this name."""
    sa_key, sa_val = _lookup_ci_exact(series_aliases or {}, tag_name)
    if sa_key is not None:
        return sa_val
    for table in (layout.get("franchise_aliases", {}), layout.get("franchises", {})):
        if _lookup_ci_exact(table, tag_name)[0] is not None:
            return tag_name
    sa_key, sa_val = _lookup_ci_folded(series_aliases or {}, tag_name)
    return sa_val if sa_key is not None else tag_name


def resolve_franchise(tag_name: str, layout: dict, series_aliases: Optional[dict] = None):
    """Returns (folder_name_or_None, status) where status is one of
    "aliased", "identity", "unmapped". A None folder_name with status
    "aliased" means an explicit null alias (no folder exists yet).

    The tag is first canonicalized through the series-alias store (a recorded
    variant name resolves to its canonical series), then matched against
    layout.json case-insensitively -- so a casing difference in a tag can
    never flag an entry whose franchise is already configured."""
    if not tag_name:
        return None, "unmapped"
    return _resolve_franchise_in_layout(
        franchise_lookup_name(tag_name, layout, series_aliases), layout)


def _lookup_character(table, name: str):
    """lookup_ci for CHARACTER names: compares on normalize_name_key.

    lookup_ci uses the SERIES normalizer, which only casefolds and strips
    trailing punctuation (and, when nothing matches exactly, Latin accents) -- so "Hutao" never matched a "Hu Tao" folder and every
    spacing variant had to be recorded as its own alias. Character names are
    routinely typed both ways (family-name-only, no spaces, hyphenated), so they
    get the stricter key that drops all non-alphanumerics. Returns the
    CONFIGURED spelling, never the caller's casing, so the path built from it
    points at the real folder on disk.

    Works over a dict (returns (key, value)) or a list (returns (key, key)),
    matching lookup_ci's shape."""
    if not table or not name:
        return None, None
    target = normalize_name_key(name)
    if not target:
        return None, None
    items = table.items() if isinstance(table, dict) else ((item, item) for item in table)
    for key, value in items:
        if normalize_name_key(key) == target:
            return key, value
    return None, None


def resolve_character(folder_name: str, franchise_def: dict, character_name: str, layout: dict):
    """Returns the matching character SUBFOLDER name, or None. Matching is
    case-insensitive and ignores spacing/punctuation, and always returns the
    name as configured in layout.json -- never the tag's casing -- so the path
    built from it points at the real folder on disk.

    If the name doesn't resolve as given, a two-token name is retried in
    reversed token order (see reversed_name_variant) before giving up, so
    "Kuki Shinobu" finds a "Shinobu Kuki" folder and vice versa. The retry runs
    the full alias-then-roster path, since the alias table may be keyed on
    either order. Only the LOOKUP is reversed -- the tag stored in the manifest
    is never rewritten."""
    if not character_name:
        return None
    aliases = layout.get("character_aliases", {}).get(folder_name, {})
    characters = franchise_def.get("characters", [])

    for candidate_name in (character_name, reversed_name_variant(character_name)):
        if not candidate_name:
            continue
        _, aliased = _lookup_character(aliases, candidate_name)
        candidate = aliased if aliased is not None else candidate_name
        matched, _ = _lookup_character(characters, candidate)
        if matched:
            return matched
    return None


def franchise_folder_and_def(franchise_tag, layout: dict, series_aliases: Optional[dict] = None):
    """(folder_name_or_None, franchise_def_or_None) for a franchise TAG.

    resolve_franchise alone isn't enough: its "identity" path returns the tag's
    own casing, and an exact-case dict lookup on that yields an empty roster (or
    a KeyError on write). The lookup_ci re-key step is what guarantees the
    caller holds the real layout.json key."""
    folder_name, _ = resolve_franchise(franchise_tag, layout, series_aliases)
    if not folder_name:
        return None, None
    matched_folder, franchise_def = lookup_ci(layout.get("franchises", {}), folder_name)
    return matched_folder, franchise_def


# Sensible defaults used when layout.json has no "wallpaper_rules" block, or
# fills in only some of it. Aspect is width/height, so the PC band is >1 and
# the phone band <1 -- disjoint by construction, which is why "both" is
# effectively never auto-suggested (see imagemeta.suggest_wallpaper).
DEFAULT_WALLPAPER_RULES = {
    "pc": {"min_width": 1920, "min_height": 1080, "aspect_min": 1.30, "aspect_max": 2.40},
    "phone": {"min_width": 1080, "min_height": 1920, "aspect_min": 0.40, "aspect_max": 0.75},
}


def load_wallpaper_rules(layout: dict) -> dict:
    """Merge layout.json's optional "wallpaper_rules" over the defaults.

    Merged per-key rather than replaced wholesale so a layout can override
    just one threshold (e.g. only pc.min_width) without having to restate the
    whole block. Unknown targets are ignored -- only pc/phone are meaningful."""
    configured = (layout or {}).get("wallpaper_rules") or {}
    rules = {}
    for target, defaults in DEFAULT_WALLPAPER_RULES.items():
        rule = dict(defaults)
        override = configured.get(target)
        if isinstance(override, dict):
            rule.update(override)
        rules[target] = rule
    return rules


def reversed_name_variant(name: str) -> Optional[str]:
    """For an exactly-two-token name, return the token-swapped form ("Kuki
    Shinobu" -> "Shinobu Kuki"); None for anything else.

    Western/Japanese name order varies between how a post tags a character and
    how the folder on disk is named, so a match-time swap catches folders that
    the alias table would otherwise have to enumerate by hand. Deliberately
    capped at two tokens: with 3+ the permutations stop being a name-order
    question and start being guesses, and this must never invent a match.
    Match-time only -- callers use the result to LOOK UP a folder, never to
    rename a stored tag."""
    if not name:
        return None
    tokens = name.split()
    if len(tokens) != 2:
        return None
    return f"{tokens[1]} {tokens[0]}"


def normalize_name_key(name: str) -> str:
    """Comparison key for a CHARACTER name: casefolded, with every separator
    and punctuation mark dropped, so "Hu Tao", "Hutao" and "hu-tao" collapse
    to one key.

    Deliberately more aggressive than _normalize_series_name, because the two
    answer different questions. Series names are compared to decide which
    FOLDER or shortname a tag means, where dropping spaces would let genuinely
    different series collide. Character names arrive from two independent
    sources for the same entry -- the subreddit map's canonical spelling and
    the title parser's -- which differ mostly in spacing, and a character must
    appear in the list exactly once.

    A key-only helper: callers use it to compare, never to store. The name
    written to the manifest is always a real spelling, never this."""
    return re.sub(r"[^0-9a-z]+", "", (name or "").casefold())


def dedupe_names(names) -> list:
    """Collapse names that differ only by spacing/punctuation/casing, keeping
    the FIRST spelling of each (callers order their canonical spelling first).
    A name that normalizes to nothing at all falls back to comparing itself,
    so it is neither dropped nor merged into another."""
    seen = set()
    result = []
    for name in names:
        key = normalize_name_key(name) or name
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result


# Lookups normalize every configured name on each call, so the results are kept.
_NORMALIZE_CACHE_SIZE = 4096


@lru_cache(maxsize=_NORMALIZE_CACHE_SIZE)
def strip_latin_accents(text: str) -> str:
    """Remove combining accents from Latin letters only, leaving Japanese and
    other scripts unchanged."""
    if not text:
        return ""
    out = []
    prev_latin = False
    for ch in text:
        if unicodedata.category(ch) == "Mn":
            if prev_latin:
                continue
            out.append(ch)
            continue
        if "LATIN" in unicodedata.name(ch, ""):
            prev_latin = True
            for part in unicodedata.normalize("NFD", ch):
                if unicodedata.category(part) != "Mn":
                    out.append(part)
        else:
            prev_latin = False
            out.append(ch)
    return "".join(out)


def _lookup_ci_exact(mapping, key: str):
    if not key or not mapping:
        return None, None
    if isinstance(mapping, dict):
        if key in mapping:
            return key, mapping[key]
        target = _normalize_series_name(key)
        for existing_key, value in mapping.items():
            if _normalize_series_name(existing_key) == target:
                return existing_key, value
        return None, None

    if key in mapping:
        return key, key
    target = _normalize_series_name(key)
    for existing_key in mapping:
        if _normalize_series_name(existing_key) == target:
            return existing_key, existing_key
    return None, None


def _lookup_ci_folded(mapping, key: str):
    if not key or not mapping:
        return None, None
    target = _normalize_series_name_folded(key)
    if isinstance(mapping, dict):
        for existing_key, value in mapping.items():
            if _normalize_series_name_folded(existing_key) == target:
                return existing_key, value
        return None, None

    for existing_key in mapping:
        if _normalize_series_name_folded(existing_key) == target:
            return existing_key, existing_key
    return None, None


def lookup_ci(mapping, key: str):
    """Case-insensitive lookup over a dict (or membership test over a list).
    Returns (matched_key, value) for a dict, or (matched_key, matched_key) for
    a list; (None, None) on no match. Always returns the CONFIGURED key, never
    the caller's casing, so folder names on disk are never renamed by a typo."""
    matched, value = _lookup_ci_exact(mapping, key)
    if matched is not None:
        return matched, value
    return _lookup_ci_folded(mapping, key)


def _parse_shortname_line(line: str) -> Optional[tuple]:
    """Parses ONE line into (code, full_name), or None for a blank/comment/
    non-mapping line. The single definition of the line format -- both the
    whole-file reader below and save_shortname_entry's index-preserving
    rewrite go through it, so neither can drift from the other."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    code, full_name = stripped.split("=", 1)
    return code.strip(), full_name.strip()


def _parse_shortname_lines(text: str):
    """Yields (code, full_name) for each real mapping line in a shortname
    file's text -- skips blank lines and comments. Shared by every
    reader/writer below so the line format is parsed exactly one way."""
    for line in text.splitlines():
        parsed = _parse_shortname_line(line)
        if parsed is not None:
            yield parsed


def load_shortname_map(layout: dict) -> list:
    """Returns [(code, full_name), ...] in file order. A list, not a dict,
    since match_shortname needs to check both the code and full_name columns
    (a dict keyed by lowercased full_name alone can't represent that)."""
    shortname_path = Path(layout["shortname_file"])
    if not shortname_path.exists():
        return []
    return list(_parse_shortname_lines(shortname_path.read_text(encoding="utf-8")))


@lru_cache(maxsize=_NORMALIZE_CACHE_SIZE)
def _normalize_series_name(name: str) -> str:
    """Casefold and strip trailing !/./whitespace so trivially-equivalent
    series names ("Bocchi the rock!" vs "Bocchi the Rock") compare equal.
    Used by shortname matching and collision detection so such names reuse
    one code instead of demanding a near-duplicate entry."""
    return re.sub(r"[!.\s]+$", "", (name or "").strip()).casefold()


@lru_cache(maxsize=_NORMALIZE_CACHE_SIZE)
def _normalize_series_name_folded(name: str) -> str:
    return strip_latin_accents(_normalize_series_name(name))


def same_series_name(a: str, b: str) -> bool:
    """True when two series names differ only in casing/trailing punctuation/Latin accents.
    The public form of the module's comparison rule, so callers never have to
    reach for _normalize_series_name or roll their own .lower()."""
    return _normalize_series_name_folded(a) == _normalize_series_name_folded(b)


def _match_shortname_pass(tag_name: str, shortname_entries: list, norm) -> Optional[str]:
    tag_norm = norm(tag_name)
    for code, full_name in shortname_entries:
        full_norm = norm(full_name)
        if tag_norm == norm(code) or tag_norm == full_norm:
            return code
        if tag_norm and full_norm.startswith(tag_norm) and (
            len(full_norm) == len(tag_norm) or not full_norm[len(tag_norm)].isalnum()
        ):
            return code
    return None


def match_shortname(tag_name: str, shortname_entries: list, aliases: Optional[dict] = None) -> Optional[str]:
    """Matches a franchise tag against the shortname file's code AND full_name
    columns, case-insensitively, including a tag that's a leading token of a
    longer full_name (e.g. "NIKKE" vs "NIKKE The Goddess of Victory"). Both
    columns are compared via _normalize_series_name first, then without Latin
    accents, so casing, trailing punctuation and Latin accents never decide a
    match ("bocchi the rock!" matches "Bocchi the Rock"). When `aliases` is given, the tag is canonicalized through the
    series-alias store first, so a recorded variant name resolves to its
    canonical series. Only reached in route_entry after layout.json resolution
    has already failed, so a false positive here can only affect shortname-
    fallback routing -- never a real layout.json mapping. Returns the matched
    code, or None."""
    if not tag_name:
        return None
    sa_key, sa_val = _lookup_ci_exact(aliases or {}, tag_name)
    if sa_key is not None:
        return (
            _match_shortname_pass(sa_val, shortname_entries, _normalize_series_name)
            or _match_shortname_pass(sa_val, shortname_entries, _normalize_series_name_folded)
        )
    exact = _match_shortname_pass(tag_name, shortname_entries, _normalize_series_name)
    if exact is not None:
        return exact
    sa_key, sa_val = _lookup_ci_folded(aliases or {}, tag_name)
    resolved = sa_val if sa_key is not None else tag_name
    return (
        _match_shortname_pass(resolved, shortname_entries, _normalize_series_name)
        or _match_shortname_pass(resolved, shortname_entries, _normalize_series_name_folded)
    )


def propose_shortname_code(tag_name: str, shortname_entries: list) -> str:
    words = [w for w in re.split(r"[^A-Za-z0-9]+", strip_latin_accents(tag_name or "")) if w]
    if not words:
        return ""
    base = "".join(w[0].upper() for w in words)

    # Normalized, so a proposal can't collide case-insensitively with an
    # existing code -- match_shortname would treat "mm" and "MM" as the same
    # code, so proposing the second one would create an undecodable pair.
    used_codes = {_normalize_series_name_folded(code) for code, _ in shortname_entries}
    if _normalize_series_name_folded(base) not in used_codes:
        return base
    n = 2
    while _normalize_series_name_folded(f"{base}{n}") in used_codes:
        n += 1
    return f"{base}{n}"


def _matching_shortname_indices(lines: list, full_name: str):
    """Returns (indices, exact_matched) for mapping lines matching `full_name`,
    preferring exact _normalize_series_name matches over accent-folded ones."""
    target = _normalize_series_name(full_name)
    if not target:
        return [], True
    exact = []
    for i, line in enumerate(lines):
        parsed = _parse_shortname_line(line)
        if parsed is not None and _normalize_series_name(parsed[1]) == target:
            exact.append(i)
    if exact:
        return exact, True
    folded = _normalize_series_name_folded(full_name)
    if not folded:
        return [], False
    matches = []
    for i, line in enumerate(lines):
        parsed = _parse_shortname_line(line)
        if parsed is not None and _normalize_series_name_folded(parsed[1]) == folded:
            matches.append(i)
    return matches, False


def find_shortname_collision(shortname_path: Path, code: str, full_name: str,
                             renaming: Optional[str] = None) -> Optional[str]:
    """Returns the existing full_name already using `code`, if any, when that
    full_name differs from the one being saved -- else None. Guards against
    two different series silently sharing one undecodable code.

    `renaming` is the exact full name of the entry that is about to become
    `full_name`, so its code counts as free."""
    if not shortname_path.exists():
        return None
    lines = shortname_path.read_text(encoding="utf-8").splitlines()
    own_indices = set(_matching_shortname_indices(lines, full_name)[0])
    target_code = _normalize_series_name_folded(code)
    for i, line in enumerate(lines):
        if i in own_indices:
            continue
        parsed = _parse_shortname_line(line)
        if parsed is None:
            continue
        existing_code, existing_full = parsed
        if renaming is not None and existing_full == renaming:
            continue
        if _normalize_series_name_folded(existing_code) == target_code:
            return existing_full
    return None


def verify_shortname_entry(shortname_path: Path, code: str, full_name: str) -> bool:
    """Re-reads the file after a save and confirms `code = full_name` is
    actually present on disk -- guards against a save that silently didn't
    persist (e.g. a stale path, a swallowed write error)."""
    if not shortname_path.exists():
        return False
    lines = shortname_path.read_text(encoding="utf-8").splitlines()
    indices, _exact = _matching_shortname_indices(lines, full_name)
    target_code = _normalize_series_name(code)
    target_code_folded = _normalize_series_name_folded(code)
    for i in indices:
        parsed = _parse_shortname_line(lines[i])
        if parsed is not None and (
            _normalize_series_name(parsed[0]) == target_code
            or _normalize_series_name_folded(parsed[0]) == target_code_folded
        ):
            return True
    return False


def save_shortname_entry(shortname_path: Path, code: str, full_name: str,
                         respell: Optional[str] = None) -> None:
    """Atomic, line-based write that preserves comments/blank lines/other
    entries -- does not round-trip through load_shortname_map's list, which
    discards exactly that formatting. Replaces an existing entry for the same
    full_name in place, else appends a new line. Name comparison goes through
    _normalize_series_name first, then without Latin accents -- the same rule
    the readers use -- so a name differing only in casing, trailing punctuation
    or Latin accents updates the existing row
    instead of appending a near-duplicate under a second code."""
    if not (code or "").strip():
        raise ValueError(f"The shortname code for {full_name!r} is blank.")
    problem = shortname_code_problem(code)
    if problem:
        raise ValueError(problem)
    lines = shortname_path.read_text(encoding="utf-8").splitlines() if shortname_path.exists() else []
    indices, exact = _matching_shortname_indices(lines, full_name)
    if respell is not None:
        # Settings only: the entry spelled exactly `respell` takes the new spelling.
        own = [i for i, line in enumerate(lines)
               if (_parse_shortname_line(line) or (None, None))[1] == respell]
        if own:
            indices, exact = own, True
    if indices:
        i = indices[0]
        if exact:
            stored_full = full_name.strip()
        else:
            stored_full = _parse_shortname_line(lines[i])[1]
        lines[i] = f"{code.strip()} = {stored_full}"
    else:
        lines.append(f"{code.strip()} = {full_name.strip()}")

    tmp_path = shortname_path.with_suffix(shortname_path.suffix + ".tmp")
    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    fsutil.replace(tmp_path, shortname_path)


def remove_shortname_entry(shortname_path: Path, full_name: str) -> None:
    """Deletes the shortname-file line(s) for `full_name`. The counterpart to
    save_shortname_entry, for retracting a code proposed and confirmed for the
    wrong series -- the code is what gets suffixed onto every filename filed
    under Others/Known Series, so a wrong one is not cosmetic.

    Line-based like save_shortname_entry, and for the same reason: comments,
    blank lines and every other entry survive byte for byte. Round-tripping
    through load_shortname_map's (code, full_name) list would discard exactly
    that formatting -- the file is hand-maintained.

    Matched on _normalize_series_name(full_name) first, then without Latin
    accents, the same rule
    save_shortname_entry uses to decide it is UPDATING a row rather than
    appending one, so anything that would have been overwritten in place can be
    removed. Removes every matching line, not just the first, since a
    hand-edited file can hold two spellings of one series under two codes.

    A `full_name` that isn't there (or a file that doesn't exist) is a clean
    no-op: the file is not rewritten at all, so its mtime and byte layout are
    untouched. Atomic tmp+os.replace, same as the writer."""
    if not _normalize_series_name(full_name) or not shortname_path.exists():
        return
    lines = shortname_path.read_text(encoding="utf-8").splitlines()
    doomed = set(_matching_shortname_indices(lines, full_name)[0])
    if not doomed:
        return
    survivors = [line for i, line in enumerate(lines) if i not in doomed]

    tmp_path = shortname_path.with_suffix(shortname_path.suffix + ".tmp")
    tmp_path.write_text("\n".join(survivors) + "\n", encoding="utf-8", newline="")
    fsutil.replace(tmp_path, shortname_path)


def shortname_code_problem(code: str) -> Optional[str]:
    """Why `code` can't be used, or None. It is one line of the shortname file and
    ends up in filenames (`_CODE`)."""
    code = (code or "").strip()
    if not code:
        return "Type a code first."
    if code.startswith("#") or "=" in code or any(
            ch in _INVALID_FOLDER_CHARS or ord(ch) < 32 for ch in code):
        return f"A code can't start with # or contain = or any of {_INVALID_FOLDER_CHARS}."
    return None


def shortname_line(shortname_path: Path, full_name: str) -> Optional[str]:
    """The line save_shortname_entry would replace for `full_name`, or None."""
    if not shortname_path.exists():
        return None
    lines = shortname_path.read_text(encoding="utf-8").splitlines()
    indices, _exact = _matching_shortname_indices(lines, full_name)
    return lines[indices[0]] if indices else None


def revert_shortname_entry(shortname_path: Path, code: str, full_name: str,
                           prior_line: Optional[str], existed_before: bool) -> bool:
    """Take back one save_shortname_entry and nothing else: put `prior_line` back,
    or drop the line it added. False, with the file untouched, when the line is
    no longer the one that was saved."""
    saved = (code.strip(), full_name.strip())
    lines = shortname_path.read_text(encoding="utf-8").splitlines() if shortname_path.exists() else []
    at = next((i for i, line in enumerate(lines) if _parse_shortname_line(line) == saved), None)
    if at is None and prior_line is not None:
        prior_parsed = _parse_shortname_line(prior_line)
        if prior_parsed is not None and same_series_name(prior_parsed[1], full_name):
            alt = (code.strip(), prior_parsed[1])
            at = next((i for i, line in enumerate(lines) if _parse_shortname_line(line) == alt), None)
    if at is None:
        return False
    lines[at:at + 1] = [] if prior_line is None else [prior_line]
    if not lines and not existed_before:
        shortname_path.unlink()
        return True
    tmp_path = shortname_path.with_suffix(shortname_path.suffix + ".tmp")
    tmp_path.write_text("".join(line + "\n" for line in lines), encoding="utf-8", newline="")
    fsutil.replace(tmp_path, shortname_path)
    return True


class ArchiveUnavailable(Exception):
    """A folder couldn't be made in the archive; the text says why."""


def make_archive_folder(archive_dir: Optional[Path], rel: str) -> list:
    """Create `rel` under the archive and return the folders that had to be made,
    outermost first. Never creates the archive root itself: a missing root means
    the drive isn't mounted, and a folder made there would be a fake archive."""
    if archive_dir is None:
        raise ArchiveUnavailable("ARCHIVE_DIR isn't set")
    try:
        reachable = archive_dir.is_dir()
    except OSError:
        reachable = False
    if not reachable:
        raise ArchiveUnavailable(f"the archive folder isn't reachable ({archive_dir})")
    parts = str(rel).replace("\\", "/").split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        raise ArchiveUnavailable(f"{rel!r} isn't a folder inside the archive")
    made, here = [], archive_dir
    try:
        for part in parts:
            here = here / part
            if not here.is_dir():
                here.mkdir()
                made.append(here)
    except OSError as exc:
        remove_empty_folders(made)
        raise ArchiveUnavailable(str(exc)) from exc
    return made


def remove_empty_folders(folders) -> None:
    """Remove folders make_archive_folder made, innermost first. One that holds
    anything stays."""
    for folder in reversed(list(folders)):
        try:
            Path(folder).rmdir()
        except OSError:
            pass


def undo_shortname_write(path: Path, existed_before: bool, snapshot: Optional[str]) -> None:
    """Reverts a save_shortname_entry call: restores the pre-save file text if
    it existed, else deletes the file that save_shortname_entry created.

    `newline=""` so an undo restores the snapshot's own bytes rather than
    re-translating its "\\n"s into the platform's line ending -- otherwise an
    undo on Windows would reintroduce the CRLF the writer just stopped
    producing."""
    if existed_before:
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(snapshot, encoding="utf-8", newline="")
        fsutil.replace(tmp_path, path)
    elif path.exists():
        path.unlink()
