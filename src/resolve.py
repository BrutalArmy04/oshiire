"""Slice 3b pass 2: flag-resolution UI. Presents each flagged (approved but
unroutable) manifest entry one at a time and offers the resolution scoped to
why archive.py flagged it -- mapping/creating a franchise folder, mapping/
creating a character subfolder, or proposing a shortname. Writes go only to
layout.json, the shortname file, or a per-image manifest field; this never
moves files or touches staging -- applying the now-resolved routing is still
`python src/archive.py --apply`. Does not modify review.py.

The flagged queue is rebuilt from a fresh plan_moves() call after every
resolution (not by filtering the manifest for a stale archive_flag field),
since plan_moves is pure/cheap and is correct whether or not --apply has ever
run. This also means resolving one root cause (e.g. a franchise alias) clears
every other flagged entry that shared it, automatically, on the next render.
"""
import copy
import os
import threading
import warnings
from pathlib import Path

import notelemetry  # noqa: F401  (before gradio)
import gradio as gr
from dotenv import load_dotenv
from starlette.exceptions import StarletteDeprecationWarning

import config
import fsutil
import jobs
import webguard
from archive import get_archive_dir, plan_moves, route_entry
from manifest import MANIFEST_PATH, load_manifest, save_manifest
from mdsafe import md_code, md_text, permalink_md
from shortname import (
    LAYOUT_PATH,
    SERIES_ALIASES_PATH,
    ArchiveUnavailable,
    canonicalize_series,
    find_character_alias_match,
    find_character_folder_match,
    folder_name_problem,
    franchise_folder_and_def,
    franchise_lookup_name,
    load_layout,
    lookup_ci,
    make_archive_folder,
    remove_empty_folders,
    remove_franchise_alias,
    save_character_alias,
    save_franchise_alias,
    save_layout,
    load_shortname_map,
    load_series_aliases,
    save_series_alias,
    match_shortname,
    same_series_name,
    propose_shortname_code,
    save_shortname_entry,
    find_shortname_collision,
    shortname_code_problem,
    shortname_line,
    verify_shortname_entry,
)
from undolog import FileBackup, layout_edit, undo_edits

warnings.filterwarnings("ignore", category=StarletteDeprecationWarning)

CUSTOM_CSS = """
#resolve-image img {
    max-height: 60vh;
    width: auto;
    object-fit: contain;
    margin: 0 auto;
}
/* Also in review.py; repeated for `python src/resolve.py` on its own. */
.page-hidden { display: none !important; }
/* The learn-alias prompt asks a question that permanently teaches (or
   doesn't teach) an alternate name, so it must not render as muted body text
   the way it did before. Same accented treatment as review.py's
   subreddit-map confirm panel -- a decision panel should look alike in both
   UIs. Static here, unlike review.py's, since this panel has only one tier. */
.confirm-panel {
    border: 2px solid var(--warn, #d97706);
    background: color-mix(in srgb, var(--warn, #d97706) 14%, transparent);
    color: var(--ink, #1e2a44);
    border-radius: 8px;
    padding: 12px;
}
"""

FLAG_CATEGORY_ORDER = {
    "unresolved_franchise": 0,
    "no_folder_alias": 0,
    "known_series_override_unresolved": 0,
    "needs_folder": 1,
    "needs_shortname": 2,
    "missing_directory": 3,
    "outside_archive": 3,
}

# ARCHIVE_DIR is read SOFTLY at import (like review.py does) rather than through
# archive.get_archive_dir(), which sys.exit()s when it's unset or missing. review.py
# now imports this module to build the Resolve page inside its own process, and an
# import must only load state -- never terminate the host. Standalone `python
# resolve.py` re-resolves it strictly in __main__ below, so a misconfigured archive
# still fails fast there.
load_dotenv()
_archive_dir_value = os.environ.get("ARCHIVE_DIR")
archive_dir = Path(_archive_dir_value) if _archive_dir_value else None

# Review works on these same four objects (review.py binds its names to them), so
# neither page can save an old copy over the other's work. They are refreshed in
# place, never rebound. ui_lock is held for the whole of every action on either
# page, and while a job starts, so none of them can begin halfway through another.
ui_lock = threading.RLock()
layout = {}
shortname_entries = []
series_aliases = {}
manifest = {}
_seen = {}  # path -> signature of the version in memory
_loads = 0  # how many times load_shared has run; its new entry objects outdate `rows`


def _shared_files():
    paths = [MANIFEST_PATH, LAYOUT_PATH, SERIES_ALIASES_PATH]
    if layout.get("shortname_file"):
        paths.append(Path(layout["shortname_file"]))
    return paths


def load_shared():
    """Re-read the four objects above from disk. Everything is read before
    anything is replaced, so a file that can't be read changes nothing."""
    global _loads
    before = {path: fsutil.signature(path) for path in (MANIFEST_PATH, LAYOUT_PATH, SERIES_ALIASES_PATH)}
    new_layout = load_layout()
    shortname_path = Path(new_layout["shortname_file"])
    before[shortname_path] = fsutil.signature(shortname_path)
    new_shortnames = load_shortname_map(new_layout)
    new_aliases = load_series_aliases()
    new_manifest = load_manifest()
    layout.clear()
    layout.update(new_layout)
    shortname_entries[:] = new_shortnames
    series_aliases.clear()
    series_aliases.update(new_aliases)
    manifest.clear()
    manifest.update(new_manifest)
    _seen.clear()
    _seen.update(before)
    _loads += 1


def refresh_if_changed():
    """load_shared() if something outside the app changed one of the files. The
    app's own saves come from these same objects, so they never count. Returns
    whether it re-read."""
    for path in _shared_files():
        now = fsutil.signature(path)
        if now == _seen.get(path, ()):
            continue
        if now is not None and now == fsutil.last_written(path):
            _seen[path] = now
            continue
        load_shared()
        return True
    return False


load_shared()

rows = []
_rows_from = None  # what `rows` was worked out from; see _rows_state
_action_id = 0  # the id of the newest entry in last_action
current_index = 0
last_action = None  # None, or a dict describing the most recent resolution/undo state
# Set while the "save this variant as an alternate name?" panel is open, so the
# panel's two buttons know which variant/canonical pair they're deciding on.
pending_alias = None


def _sort_key(row):
    return (
        FLAG_CATEGORY_ORDER.get(row["flag_reason"], 99),
        row["entry"].get("fetched_at", ""),
    )


def _archive_reachable():
    try:
        return archive_dir is not None and archive_dir.is_dir()
    except OSError:
        return False


def _rows_state():
    """Changes whenever `rows` may be out of date: the objects were re-read, or
    either page (or Settings) saved one of the files."""
    return (_loads, tuple(fsutil.signature(path) for path in _shared_files()))


def _recompute():
    global rows, _rows_from
    _rows_from = _rows_state()
    all_rows, _ = plan_moves(manifest, layout, shortname_entries, archive_dir, series_aliases)
    candidates = [r for r in all_rows if r["outcome"] == "flag"]
    if not _archive_reachable():
        # With the drive gone EVERY destination looks missing. That says nothing
        # about the folders, so only the other flags are shown.
        candidates = [r for r in candidates if r["flag_reason"] != "missing_directory"]
    rows = sorted(candidates, key=_sort_key)


def reload_state():
    """Re-read everything Resolve derives from disk, IN PLACE, then recompute the
    flagged queue and reset the cursor.

    Resolve owns these objects and review.py uses the same ones. They are
    re-read in place each time Resolve opens, dropping any half-finished state."""
    global current_index, last_action, pending_alias
    load_shared()
    last_action = None
    pending_alias = None
    current_index = 0
    _recompute()


def _current_row():
    if current_index < len(rows):
        return rows[current_index]
    return None


def page_token():
    """What the page is showing, as one string: the image and its flag, the open
    question and the undo step. The page carries it in the browser and sends it
    with every click; one that no longer matches is refused (see _on_page)."""
    row = _current_row()
    shown = f"{row['post_id']}|{row['flag_detail']}" if row is not None else ""
    question = pending_alias["id"] if pending_alias is not None else 0
    undo = last_action["id"] if last_action is not None else 0
    return f"{shown}|{question}|{undo}"


STALE_PAGE = "That page was out of date, so nothing was changed. This is the current image."
ANSWER_FIRST = "Answer the alternate-name question first, or press Cancel. Nothing was changed."


def _refusal(page, answers_question):
    """Why this click can't go ahead, or None. Brings everything up to date first."""
    global current_index, pending_alias
    try:
        refresh_if_changed()
    except (OSError, ValueError, SystemExit) as exc:
        return f"A file couldn't be read, so nothing was changed: {md_text(exc)}"
    if _rows_from != _rows_state():
        shown = _current_row()
        _recompute()
        current_index = next((i for i, r in enumerate(rows)
                              if shown is not None and r["post_id"] == shown["post_id"]), 0)
    row = _current_row()
    if pending_alias is not None and (row is None or row["post_id"] != pending_alias["post_id"]):
        pending_alias = None
    if page != page_token():
        return STALE_PAGE
    if pending_alias is not None and not answers_question:
        return ANSWER_FIRST
    return None


def _on_page(answers_question=False):
    """Decorator for every handler that changes something. Adds a last argument,
    the page's own token, and runs the handler only if the page is current, no job
    is running and no question is waiting for a different button."""
    def wrap(fn):
        def handler(*args):
            *values, page = args
            with ui_lock:
                busy = jobs.page_refusal()
                if busy:
                    return (busy,) + (gr.skip(),) * (OUTPUT_COUNT - 1)
                refused = _refusal(page, answers_question)
                return _render_current(refused) if refused else fn(*values)
        handler.__name__, handler.__doc__ = fn.__name__, fn.__doc__
        return handler
    return wrap


def _apply(row, kind, change, folder=None, status="", **extra):
    """Do one resolution as a unit and record how to undo it.

    `folder` is created in the archive first (only that folder, never the archive
    itself), then `change(entry)` edits the entry and/or saves settings, returning
    any undo_edits records of its own; layout and entry changes are worked out
    here. If anything fails, all of it is put back and the image stays."""
    global last_action, _action_id
    entry = manifest[row["post_id"]]
    entry_before, layout_before = copy.deepcopy(entry), copy.deepcopy(layout)
    backup = FileBackup([LAYOUT_PATH, Path(layout["shortname_file"]), SERIES_ALIASES_PATH])
    made = []
    try:
        if folder:
            made = make_archive_folder(archive_dir, folder)
        edits = change(entry) or []
        if entry != entry_before:
            save_manifest(manifest)
    except (OSError, ValueError, ArchiveUnavailable) as exc:
        entry.clear()
        entry.update(entry_before)
        _roll_back(backup, layout_before)
        remove_empty_folders(made)
        return _render_current(f"Nothing was changed: {md_text(exc)}")

    layout_change = layout_edit(layout_before, layout)
    fields = {name: [name in entry_before, entry_before.get(name), name in entry, copy.deepcopy(entry.get(name))]
              for name in {**entry_before, **entry}
              if entry_before.get(name) != entry.get(name) or (name in entry_before) != (name in entry)}
    _action_id += 1
    last_action = {
        "id": _action_id, "kind": kind, "post_id": row["post_id"], "resolved_post_id": row["post_id"],
        "edits": ([layout_change] if layout_change else []) + edits,
        "entry_fields": fields, "entry_status": entry.get("status"),
        "folders": [str(path) for path in made], **extra,
    }
    return _finish_resolution(row)


def _roll_back(backup, layout_before):
    """Settings files and their copies in memory, back to before the action."""
    failed = backup.restore()
    layout.clear()
    layout.update(layout_before)
    shortname_entries[:] = load_shortname_map(layout)
    aliases = load_series_aliases()
    series_aliases.clear()
    series_aliases.update(aliases)
    if failed:
        print(f"  warning: couldn't put back {', '.join(failed)}")


def _drop_null_alias(*names):
    """Remove a "known, but no folder yet" franchise alias for these names. It is
    read before the shortname file, so while it stands no shortname can take effect."""
    for name in names:
        key, value = lookup_ci(layout.get("franchise_aliases") or {}, name)
        if key is not None and value is None:
            remove_franchise_alias(key, layout)


def _franchise_folder(entry):
    """(folder_name, franchise_def) for this entry's franchise, or (None, None).

    Goes through lookup_ci and returns the key exactly as layout.json spells
    it, mirroring archive.py's route_entry. resolve_franchise alone isn't
    enough: it can hand back the TAG's casing via the identity path, and an
    exact-case dict lookup on that yields an empty character roster (or a
    KeyError on write) for a franchise that is in fact configured fine.
    """
    tag = (entry.get("franchise") or [None])[0]
    if not tag:
        return None, None
    matched_folder, franchise_def = franchise_folder_and_def(tag, layout, series_aliases)
    if matched_folder is None:
        return None, None
    return matched_folder, franchise_def


def _character_tag(entry):
    char_list = entry.get("character_guess") or []
    return char_list[0] if char_list else None


OUTPUT_COUNT = 37  # what build_ui registers and _render_current returns
MAP_CHARACTER_LABEL = "Map alias to selected character"
FILE_UNDER_CHARACTER_LABEL = "File under selected character"


def _propose_shortname(tag_name):
    return propose_shortname_code(tag_name, shortname_entries)


SERIES_CHOICE_SEP = "  --  "


def _series_choices():
    """Dropdown labels for the shortname file, "CODE  --  Full Series Name".
    Gradio's own filtering over these gives the typeahead for free."""
    return [f"{code}{SERIES_CHOICE_SEP}{full}" for code, full in shortname_entries]


def _canonical_from_choice(selection):
    """Maps a dropdown selection back to (code, canonical_full_name). Accepts a
    label picked from the list, or a bare code typed in by hand (the dropdown
    allows custom values). Returns (None, None) if nothing matches."""
    selection = (selection or "").strip()
    if not selection:
        return None, None
    if SERIES_CHOICE_SEP in selection:
        code, full = selection.split(SERIES_CHOICE_SEP, 1)
        return code.strip(), full.strip()
    code = match_shortname(selection, shortname_entries, series_aliases)
    if not code:
        return None, None
    return next(((c, f) for c, f in shortname_entries if c == code), (None, None))


def _render_current(status=""):
    row = _current_row()
    asking = pending_alias is not None
    undo_update = gr.update(
        value="Cancel" if asking else "Undo last action",
        interactive=asking or last_action is not None,
    )
    # The buttons with no other place in `outputs`: off while the question is open.
    other_buttons = (gr.update(interactive=not asking),) * 8

    if row is None:
        if not status and not _archive_reachable():
            status = "The archive folder isn't reachable, so missing folders can't be checked."
        return (
            status or "Nothing left to resolve.",
            "All flagged entries handled -- nothing left in the queue.",
            gr.update(visible=False),
            None, "", "",
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            "", "flat",
            gr.update(visible=True),
            gr.update(visible=False),
            "",
            gr.update(visible=False),
            "",
            "",
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            gr.update(visible=False),
            gr.update(visible=False),
            "",
            undo_update,
            gr.update(choices=[], value=None),
            gr.update(visible=False, elem_classes=[]),
            "",
            gr.update(visible=False),
            page_token(),
            gr.update(elem_classes=["page-hidden"]),
            "",
            *other_buttons,
        )

    entry = row["entry"]
    flag_reason = row["flag_reason"]
    tag = (entry.get("franchise") or [None])[0]

    header = f"Resolving {current_index + 1} of {len(rows)} ({flag_reason})"
    local_path = entry.get("local_path")
    image_path = str(Path(local_path).resolve()) if local_path else None
    title_md = f"### {md_text(entry.get('title'))}"
    # Display-only host normalization; the manifest keeps its own spelling
    # (see manifest.display_permalink).
    permalink = permalink_md(entry.get("permalink"))
    meta_md = (
        f"**Subreddit:** r/{md_text(entry.get('subreddit'))}  \n"
        f"**Link:** {permalink}  \n"
        f"**Franchise:** {md_text(', '.join(entry.get('franchise') or [])) or '-'} · "
        f"**Character(s):** {md_text(', '.join(entry.get('character_guess') or [])) or '-'}  \n"
        f"**Flag:** {md_text(row['flag_detail'])}"
    )

    # known_series_override_unresolved belongs here too: the entry is marked
    # "file as known series" but its franchise tag matched no shortname, and the
    # fixes on offer -- pick the existing shortname it's really a variant of, or
    # map/create a folder -- are exactly this group's controls. Without this it
    # rendered with every action group hidden.
    is_franchise_flag = flag_reason in (
        "unresolved_franchise", "no_folder_alias", "known_series_override_unresolved",
    )
    is_character_flag = flag_reason == "needs_folder"
    is_shortname_flag = flag_reason == "needs_shortname"
    is_directory_flag = flag_reason == "missing_directory"

    existing_folders = sorted(layout.get("franchises", {}).keys())
    series_choices = _series_choices()
    proposed_code = _propose_shortname(tag)

    char_tag = None
    folder_name = None
    franchise_characters = []
    if is_character_flag:
        folder_name, franchise_def = _franchise_folder(entry)
        franchise_characters = sorted((franchise_def or {}).get("characters", []))
        char_tag = _character_tag(entry)

    character_context = (
        f"**Character:** {md_text(char_tag or '(none tagged)')}  in franchise **{md_text(folder_name)}**"
        if is_character_flag else ""
    )

    return (
        status,
        header,
        gr.update(visible=True),
        image_path,
        title_md,
        meta_md,
        gr.update(visible=is_franchise_flag),
        gr.update(choices=existing_folders, value=None),
        "",
        "flat",
        gr.update(visible=True, interactive=not asking),
        gr.update(visible=False),
        proposed_code,
        gr.update(visible=is_character_flag),
        character_context,
        char_tag or "",
        gr.update(visible=is_character_flag and bool(char_tag), interactive=not asking),
        gr.update(choices=franchise_characters, value=None),
        gr.update(visible=is_character_flag, interactive=not asking,
                  value=MAP_CHARACTER_LABEL if char_tag else FILE_UNDER_CHARACTER_LABEL),
        gr.update(visible=is_shortname_flag),
        proposed_code,
        undo_update,
        gr.update(choices=series_choices, value=None),
        gr.update(
            visible=pending_alias is not None,
            elem_classes=["confirm-panel"] if pending_alias is not None else [],
        ),
        _learn_prompt_md(),
        gr.update(visible=True),
        page_token(),
        gr.update(elem_classes=[] if is_directory_flag else ["page-hidden"]),
        f"**This folder doesn't exist yet:** {md_code(archive_dir / row['dest_dir'])}" if is_directory_flag else "",
        *other_buttons,
    )


def _learn_prompt_md():
    if pending_alias is None:
        return ""
    return (
        f"Selected: **{md_text(pending_alias['code'])}  --  {md_text(pending_alias['canonical'])}**\n\n"
        f"Save **'{md_text(pending_alias['variant'])}'** as an alternate name for "
        f"**'{md_text(pending_alias['canonical'])}'**?\n\n"
        "Saving teaches it permanently -- every future image tagged "
        f"'{md_text(pending_alias['variant'])}' routes itself. "
        "Not saving retags just this one image and learns nothing."
    )


def _finish_resolution(row):
    global current_index
    resolved_post_id = row["post_id"]
    prior_total = len(rows)
    _recompute()
    still_flagged = next((r for r in rows if r["post_id"] == resolved_post_id), None)
    if still_flagged is not None:
        current_index = rows.index(still_flagged)
        status = f"Still flagged ({still_flagged['flag_reason']}) -- check your input and try again."
    else:
        current_index = 0
        cleared = prior_total - len(rows)
        status = f"Resolved. {cleared} flagged row(s) cleared."
    return _render_current(status)


def on_style_change(style):
    is_shortname = style == "shortname"
    return gr.update(visible=not is_shortname), gr.update(visible=is_shortname)


def _open_question(row, variant, canonical, code):
    global pending_alias, _action_id
    _action_id += 1
    pending_alias = {"id": _action_id, "variant": variant, "canonical": canonical, "code": code,
                     "post_id": row["post_id"]}
    return _render_current()


@_on_page()
def on_use_existing_shortname(selection):
    """Opens the learn-confirm panel for a flagged franchise that's really a
    variant name of a series already in the shortname file. Writes nothing --
    both outcomes are the panel's own buttons."""
    row = _current_row()
    if row is None:
        return _render_current()
    tag = (row["entry"].get("franchise") or [None])[0]
    if not tag:
        return _render_current("This entry has no franchise tag to resolve.")

    code, canonical = _canonical_from_choice(selection)
    if not code:
        return _render_current("Pick a series from the list (or type an existing shortname code).")

    if same_series_name(tag, canonical):
        # Already that series: only a "no folder yet" alias can be in the way.
        return _apply(row, "layout", lambda entry: _drop_null_alias(tag))
    return _open_question(row, tag, canonical, code)


@_on_page(answers_question=True)
def on_learn_save():
    """Records variant -> canonical, permanently. No archive_override is set:
    with the alternate known, the tag canonicalizes and archive.py's existing
    resolution routes it on its own -- to the canonical's real folder if it has
    one, else to Others/Known Series via the shortname fallback."""
    global pending_alias
    if pending_alias is None:
        return _render_current()
    row = _current_row()
    if row is None:
        pending_alias = None
        return _render_current()

    variant, canonical = pending_alias["variant"], pending_alias["canonical"]
    pending_alias = None

    def change(entry):
        existing_key, prior = lookup_ci(series_aliases, variant)
        stored_key = existing_key if existing_key is not None else variant.strip()
        saved = save_series_alias(variant, canonical)
        series_aliases.clear()
        series_aliases.update(saved)
        _drop_null_alias(variant, canonical)
        return [{"op": "series_alias", "variant": stored_key,
                 "canonical": saved[stored_key], "prior": prior}]

    return _apply(row, "series_aliases", change)


@_on_page(answers_question=True)
def on_learn_skip():
    """One-off: retags THIS entry's franchise to the canonical name so it
    routes normally, without teaching the variant. Undo restores the old tag."""
    global pending_alias
    if pending_alias is None:
        return _render_current()
    row = _current_row()
    if row is None:
        pending_alias = None
        return _render_current()

    canonical = pending_alias["canonical"]
    pending_alias = None

    def change(entry):
        entry["franchise"] = [canonical] + list(entry.get("franchise") or [])[1:]
        if route_entry(entry, layout, shortname_entries, series_aliases).flag_reason == "no_folder_alias":
            # The canonical name has no folder either; send just this image to its shortname.
            entry["archive_override"] = "known_series"

    return _apply(row, "manifest_field", change, field="franchise")


@_on_page()
def on_map_existing_folder(selected_folder):
    row = _current_row()
    if row is None or not selected_folder:
        return _render_current("Pick a folder first.")
    tag = (row["entry"].get("franchise") or [None])[0]
    if not tag:
        return _render_current("This entry has no franchise tag to alias.")

    def change(entry):
        save_franchise_alias(tag, selected_folder, layout)

    return _apply(row, "layout", change)


@_on_page()
def on_create_new_folder(new_name, style):
    row = _current_row()
    if row is None:
        return _render_current()
    new_name = (new_name or "").strip()
    if not new_name:
        return _render_current("Enter a folder name first.")
    problem = folder_name_problem(new_name)
    if problem:
        return _render_current(md_text(problem))
    if style == "shortname":
        return _render_current("Pick 'flat' or 'nested', or use the shortname box below instead.")
    existing_folder, _ = lookup_ci(layout.get("franchises", {}), new_name)
    if existing_folder is not None:
        return _render_current(f"'{md_text(existing_folder)}' already exists in layout.json -- use 'map to existing folder' instead.")

    tag = (row["entry"].get("franchise") or [None])[0]

    def change(entry):
        franchise_def = {"style": style}
        if style == "nested":
            franchise_def["characters"] = []
        layout.setdefault("franchises", {})[new_name] = franchise_def
        if tag and franchise_folder_and_def(tag, layout, series_aliases)[0] != new_name:
            # Something else, such as a "no folder yet" alias, is read before the new folder.
            save_franchise_alias(franchise_lookup_name(tag, layout, series_aliases), new_name, layout)
        else:
            save_layout(layout)

    return _apply(row, "layout", change, folder=new_name)


@_on_page()
def on_create_missing_folder():
    """The destination is decided and only its folder is missing: make it."""
    row = _current_row()
    if row is None or row["flag_reason"] != "missing_directory":
        return _render_current()
    return _apply(row, "folder", lambda entry: None, folder=row["dest_dir"])


@_on_page()
def on_route_unknown_sauce():
    row = _current_row()
    if row is None:
        return _render_current()
    return _apply(row, "manifest_field",
                  lambda entry: entry.update(archive_override="unknown_source"),
                  field="archive_override")


@_on_page()
def on_route_artist_original():
    row = _current_row()
    if row is None:
        return _render_current()
    return _apply(row, "manifest_field",
                  lambda entry: entry.update(archive_override="artist_original"),
                  field="archive_override")


@_on_page()
def on_create_character_folder(folder_name_text):
    row = _current_row()
    if row is None:
        return _render_current()
    entry = row["entry"]
    char_tag = _character_tag(entry)
    if not char_tag:
        return _render_current("This entry has no character to create a folder for.")

    folder_name, franchise_def = _franchise_folder(entry)
    if not folder_name:
        return _render_current("Franchise isn't resolved yet -- resolve its folder first.")

    final_name = (folder_name_text or "").strip() or (char_tag or "").strip()
    problem = folder_name_problem(final_name)
    if problem:
        return _render_current(md_text(problem))
    group = layout.get("group_subfolder", "Others_Group")
    if group and final_name.casefold() == group.casefold():
        return _render_current(
            f"'{md_text(group)}' is the group folder in {md_text(folder_name)} -- use 'Route to {md_text(group)}' instead."
        )
    alias_target = find_character_alias_match(folder_name, franchise_def, final_name, layout)
    if alias_target is not None:
        return _render_current(
            f"'{md_text(final_name)}' is already an alternate name for '{md_text(alias_target)}' in {md_text(folder_name)}. "
            f"Use 'map alias to selected character' instead of creating a second folder."
        )
    # A needs_folder flag already proves neither name order matched (archive.py's
    # resolve_character tries the swap), so reversal can't rescue the lookup --
    # but it CAN stop this click from creating "Kuki Shinobu/" next to an
    # existing "Shinobu Kuki/". Creating a folder is the one irreversible half
    # of this screen, so the near-duplicate gets refused, not merged.
    existing, is_reversed = find_character_folder_match(
        franchise_def.get("characters", []), final_name
    )
    if existing is not None:
        if is_reversed:
            return _render_current(
                f"'{md_text(existing)}' already exists in {md_text(folder_name)} -- same name, reversed order. "
                f"Use 'map alias to selected character' instead of creating a second folder."
            )
        return _render_current(
            f"'{md_text(existing)}' already exists in {md_text(folder_name)}. "
            f"Use 'map alias to selected character' instead of creating a second folder."
        )

    def change(entry):
        characters = franchise_def.setdefault("characters", [])
        if final_name not in characters:
            characters.append(final_name)
        if final_name != char_tag:
            layout.setdefault("character_aliases", {}).setdefault(folder_name, {})[char_tag] = final_name
        save_layout(layout)

    return _apply(row, "layout", change, folder=f"{folder_name}/{final_name}")


@_on_page()
def on_map_character_alias(selected_character):
    """Two meanings, one button, picked by whether the entry has a character tag.

    Tagged: record `tag -> selected_character` as a character alias in layout.json,
    so this name (and every future image tagged with it) files itself.

    Untagged (an empty character_guess, which is what "No subfolder for an untagged
    image" means): there is no name to alias, so the image is filed under the
    selected existing character instead -- THIS image's character_guess becomes
    [selected_character]. No alias is written; nothing in layout.json changes. It
    is a manifest-field action, so Undo restores the previous list exactly (an
    empty list stays an empty list; an absent key goes back to absent)."""
    row = _current_row()
    if row is None or not selected_character:
        return _render_current("Pick a character first.")
    entry = row["entry"]
    char_tag = _character_tag(entry)

    folder_name, _ = _franchise_folder(entry)
    if not folder_name:
        return _render_current("Franchise isn't resolved yet -- resolve its folder first.")

    if not char_tag:
        return _apply(row, "manifest_field",
                      lambda entry: entry.update(character_guess=[selected_character]),
                      field="character_guess")

    def change(entry):
        save_character_alias(folder_name, char_tag, selected_character, layout)

    return _apply(row, "layout", change)


@_on_page()
def on_route_group():
    """Files this image under <Franchise>/Others_Group/, for a character not
    worth a dedicated subfolder.

    Creates the group folder if it's missing, otherwise the image would come
    back as missing_directory. Creating on an explicit click is the same rule
    the create-subfolder button already follows."""
    row = _current_row()
    if row is None:
        return _render_current()
    entry = row["entry"]

    folder_name, _ = _franchise_folder(entry)
    if not folder_name:
        return _render_current("Franchise isn't resolved yet -- resolve its folder first.")
    return _apply(row, "manifest_field",
                  lambda entry: entry.update(same_series_group=True),
                  folder=f"{folder_name}/{layout['group_subfolder']}", field="same_series_group")


@_on_page()
def on_send_back_to_review():
    """Escape hatch for any flagged entry: return it to the review UI so tag
    errors (e.g. a franchise typo that caused the flag) can be fixed there.
    Sets status back to pending_review; the entry then drops out of plan_moves
    (approved-only) and clears from this queue. Undo restores 'approved'."""
    row = _current_row()
    if row is None:
        return _render_current()
    # Also clear any archive_flag* left by a previous `archive.py --apply`.
    # plan_moves ignores those fields, but review.py would otherwise show a
    # stale flag on an entry that's being re-reviewed precisely to fix it.
    fields = ("status", "archive_flag", "archive_flag_detail", "archive_flag_at")

    def change(entry):
        entry["status"] = "pending_review"
        for f in fields[1:]:
            entry.pop(f, None)

    return _apply(row, "manifest_fields", change)


@_on_page()
def on_save_shortname(code_text):
    row = _current_row()
    if row is None:
        return _render_current()
    entry = row["entry"]
    tag = (entry.get("franchise") or [None])[0]
    # The name every lookup goes by: a taught alternate resolves to its series first.
    tag = tag and canonicalize_series(tag, series_aliases)
    code = (code_text or "").strip()
    if not tag or not code:
        return _render_current("Enter a shortname code first.")
    problem = shortname_code_problem(code)
    if problem:
        return _render_current(md_text(problem))

    # Same/matching series may already have an entry under a stricter-looking
    # string (e.g. tag "NIKKE" vs file entry "NIKKE = NIKKE The Goddess of
    # Victory") -- reuse it instead of treating it as a code collision.
    already_matched_code = match_shortname(tag, shortname_entries, series_aliases)
    if already_matched_code:
        matched_full = next((f for c, f in shortname_entries if c == already_matched_code), None)
        # The tag reuses an existing entry under a different string -- the most
        # common place a variant name surfaces. Offer to learn it rather than
        # silently routing and meeting the same variant again next week.
        if matched_full and not same_series_name(tag, matched_full):
            return _open_question(row, tag, matched_full, already_matched_code)
        return _apply(row, "layout", lambda entry: _drop_null_alias(tag))

    shortname_path = Path(layout["shortname_file"])

    collision = find_shortname_collision(shortname_path, code, tag)
    if collision:
        return _render_current(f"Code '{md_text(code)}' is already used by '{md_text(collision)}'. Pick a different code.")

    def change(entry):
        edit = {"op": "shortname", "path": str(shortname_path), "code": code, "full": tag,
                "prior_line": shortname_line(shortname_path, tag), "existed": shortname_path.exists()}
        save_shortname_entry(shortname_path, code, tag)
        if not verify_shortname_entry(shortname_path, code, tag):
            raise OSError("the shortname save did not persist to disk -- please retry")
        shortname_entries[:] = load_shortname_map(layout)
        _drop_null_alias(tag)
        return [edit]

    return _apply(row, "shortname", change)


def on_load():
    """Open function the host chains on the Resolve menu click (and standalone
    demo.load). Re-reads disk every time -- see reload_state."""
    with ui_lock:
        reload_state()
        return _render_current()


@_on_page(answers_question=True)
def on_undo():
    """Take back the last resolution, and only what it changed. While the
    alternate-name question is open this is its Cancel button."""
    global last_action, current_index, pending_alias
    if pending_alias is not None:
        pending_alias = None
        return _render_current("Cancelled -- nothing was saved.")
    if last_action is None:
        return _render_current()

    action = last_action
    entry = manifest.get(action["post_id"], {})
    fields = action["entry_fields"]
    changed_since = bool(fields) and (
        entry.get("status") != action["entry_status"]
        or any((name in entry) != has or entry.get(name) != value
               for name, (_, _, has, value) in fields.items()))
    if changed_since:
        last_action = None
        return _render_current("That image has been changed or filed since, so Undo left it alone.")

    entry_before, layout_before = copy.deepcopy(entry), copy.deepcopy(layout)
    backup = FileBackup([LAYOUT_PATH, Path(layout["shortname_file"]), SERIES_ALIASES_PATH])
    try:
        left = undo_edits(action["edits"], layout)
        for name, (had, old, _, _) in fields.items():
            if had:
                entry[name] = old
            else:
                entry.pop(name, None)
        if fields:
            save_manifest(manifest)
    except (OSError, ValueError) as exc:
        entry.clear()
        entry.update(entry_before)
        _roll_back(backup, layout_before)
        return _render_current(f"Undo didn't work, and nothing was changed: {md_text(exc)}")
    last_action = None
    remove_empty_folders(action["folders"])
    shortname_entries[:] = load_shortname_map(layout)
    aliases = load_series_aliases()
    series_aliases.clear()
    series_aliases.update(aliases)

    _recompute()
    resolved_post_id = action["resolved_post_id"]
    target = next((r for r in rows if r["post_id"] == resolved_post_id), None)
    current_index = rows.index(target) if target is not None else 0
    if left:
        return _render_current(f"Undone, except for {', '.join(left)}: it has been changed since, "
                               "so it was left as it is.")
    return _render_current("Undone.")


def build_ui():
    """Build Resolve's components and event wiring into the CURRENT Blocks
    context (review.py calls this inside its own gr.Blocks; standalone __main__
    below calls it inside its own). Returns (outputs, open_fn): the host chains
    open_fn on the Resolve menu click, and standalone chains it via demo.load.
    No demo.load here -- the open trigger belongs to whoever owns the Blocks."""
    status_md = gr.Markdown()
    header_md = gr.Markdown()
    # What this page is showing (page_token), kept in the browser. Hidden by class:
    # a visible=False component isn't in the page at all.
    page_box = gr.Textbox(elem_classes=["page-hidden"], show_label=False, container=False)

    with gr.Group() as resolve_group:
        with gr.Row(equal_height=False):
            with gr.Column(scale=1):
                image = gr.Image(interactive=False, show_label=False, elem_id="resolve-image")
            with gr.Column(scale=1):
                title_md = gr.Markdown()
                meta_md = gr.Markdown()

                with gr.Group(visible=False) as franchise_group:
                    gr.Markdown("**Franchise has no folder/alias**")
                    existing_folder_dropdown = gr.Dropdown(label="Map to existing folder")
                    map_existing_btn = gr.Button("Map alias to selected folder")

                    gr.Markdown("--- or create a new folder ---")
                    new_folder_name_box = gr.Textbox(label="New folder name")
                    new_folder_style_radio = gr.Radio(
                        choices=["flat", "nested", "shortname"], value="flat", label="Style"
                    )
                    create_folder_btn = gr.Button("Create new franchise folder")
                    with gr.Group(visible=False) as franchise_shortname_subgroup:
                        franchise_shortname_code_box = gr.Textbox(label="Shortname code")
                        franchise_confirm_shortname_btn = gr.Button("Save shortname mapping")

                    gr.Markdown("--- or, if this is a series you already know under another name ---")
                    series_dropdown = gr.Dropdown(
                        label="Use existing shortname",
                        allow_custom_value=True,
                        filterable=True,
                        info="Type to filter by code or series name.",
                    )
                    use_shortname_btn = gr.Button("Use this shortname")

                with gr.Group(visible=False) as character_group:
                    character_context_md = gr.Markdown()
                    character_folder_name_box = gr.Textbox(label="Character folder name")
                    create_char_folder_btn = gr.Button("Create character subfolder")

                    gr.Markdown("--- or ---")
                    existing_character_dropdown = gr.Dropdown(label="Map to existing character")
                    map_character_btn = gr.Button(MAP_CHARACTER_LABEL)

                    gr.Markdown("--- or ---")
                    route_group_btn = gr.Button("Route to Others_Group (same-series group)")

                with gr.Group(visible=False) as shortname_group:
                    shortname_code_box = gr.Textbox(label="Shortname code")
                    confirm_shortname_btn = gr.Button("Save shortname mapping")

                with gr.Column(elem_classes=["page-hidden"]) as directory_group:
                    directory_md = gr.Markdown()
                    make_folder_btn = gr.Button("Create folder", variant="primary")

                # Per-image escape routes. These used to live inside
                # franchise_group, which made them unreachable for a
                # needs_folder entry -- exactly the case where "this character
                # isn't worth solving properly" is the honest answer. They set
                # an archive_override on this one image and touch no config, so
                # they're valid whatever the flag reason is.
                with gr.Group(visible=False) as override_group:
                    gr.Markdown("--- or route just this image elsewhere ---")
                    route_unknown_btn = gr.Button("Route just this image to Unknown Sauce")
                    route_artist_original_btn = gr.Button("Route just this image to Artist's Original")

        # Learn-confirm panel. Shared by both paths that discover a variant
        # name -- the "use existing shortname" control above and the reuse case
        # inside on_save_shortname -- so an alternate is never recorded without
        # the variant and the canonical both being spelled out first.
        with gr.Group(visible=False) as learn_group:
            learn_md = gr.Markdown()
            with gr.Row():
                learn_save_btn = gr.Button("Save alternate name", variant="primary")
                learn_skip_btn = gr.Button("Just route this image, don't save")

        gr.Markdown("--- or, if the tags themselves are wrong ---")
        send_back_btn = gr.Button("Send back to review")

    # Outside the group, so the last image resolved can still be undone.
    undo_btn = gr.Button("Undo last action")

    outputs = [
        status_md,
        header_md,
        resolve_group,
        image,
        title_md,
        meta_md,
        franchise_group,
        existing_folder_dropdown,
        new_folder_name_box,
        new_folder_style_radio,
        create_folder_btn,
        franchise_shortname_subgroup,
        franchise_shortname_code_box,
        character_group,
        character_context_md,
        character_folder_name_box,
        create_char_folder_btn,
        existing_character_dropdown,
        map_character_btn,
        shortname_group,
        shortname_code_box,
        undo_btn,
        series_dropdown,
        learn_group,
        learn_md,
        override_group,
        page_box,
        directory_group,
        directory_md,
        map_existing_btn,
        franchise_confirm_shortname_btn,
        use_shortname_btn,
        route_group_btn,
        confirm_shortname_btn,
        route_unknown_btn,
        route_artist_original_btn,
        send_back_btn,
    ]
    assert len(outputs) == OUTPUT_COUNT

    new_folder_style_radio.change(
        fn=on_style_change,
        inputs=[new_folder_style_radio],
        outputs=[create_folder_btn, franchise_shortname_subgroup],
    )

    map_existing_btn.click(fn=on_map_existing_folder, inputs=[existing_folder_dropdown, page_box], outputs=outputs)
    create_folder_btn.click(fn=on_create_new_folder, inputs=[new_folder_name_box, new_folder_style_radio, page_box], outputs=outputs)
    franchise_confirm_shortname_btn.click(fn=on_save_shortname, inputs=[franchise_shortname_code_box, page_box], outputs=outputs)
    use_shortname_btn.click(fn=on_use_existing_shortname, inputs=[series_dropdown, page_box], outputs=outputs)
    learn_save_btn.click(fn=on_learn_save, inputs=[page_box], outputs=outputs)
    learn_skip_btn.click(fn=on_learn_skip, inputs=[page_box], outputs=outputs)
    route_unknown_btn.click(fn=on_route_unknown_sauce, inputs=[page_box], outputs=outputs)
    route_artist_original_btn.click(fn=on_route_artist_original, inputs=[page_box], outputs=outputs)

    create_char_folder_btn.click(fn=on_create_character_folder, inputs=[character_folder_name_box, page_box], outputs=outputs)
    map_character_btn.click(fn=on_map_character_alias, inputs=[existing_character_dropdown, page_box], outputs=outputs)
    make_folder_btn.click(fn=on_create_missing_folder, inputs=[page_box], outputs=outputs)
    route_group_btn.click(fn=on_route_group, inputs=[page_box], outputs=outputs)

    confirm_shortname_btn.click(fn=on_save_shortname, inputs=[shortname_code_box, page_box], outputs=outputs)

    send_back_btn.click(fn=on_send_back_to_review, inputs=[page_box], outputs=outputs)

    undo_btn.click(fn=on_undo, inputs=[page_box], outputs=outputs)

    return outputs, on_load


if __name__ == "__main__":
    # Strict validation for the standalone process: a misconfigured archive
    # fails fast here with a clear message, unlike the soft import above.
    archive_dir = get_archive_dir()
    with gr.Blocks(title="Oshiire resolve flags", analytics_enabled=False) as demo:
        _outputs, _open = build_ui()
        demo.load(fn=_open, outputs=_outputs)
    demo.launch(css=CUSTOM_CSS, inbrowser=True,
                blocked_paths=config.blocked_paths(), app_kwargs=webguard.app_kwargs())
