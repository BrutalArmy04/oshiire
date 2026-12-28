"""Review's undo history, the rejected-files folder, and reversing one change to a
settings file.

Undo history (data/undo.json): the steps Undo can take back, oldest first, kept
across restarts. Only Accept and Reject count towards DECISION_LIMIT; Skips sit
in order between them and never push one out. Each step has an id that is never
reused, which is how a page can tell whether the undo it shows is still the
latest one.

Rejected files (data/rejected/): Reject moves the staging file here instead of
deleting it, named after the manifest key, so Undo can put it back. The entry's
local_path keeps pointing into staging/, so every other tool sees the file as
gone. tidy_rejected(), run at app start only, finishes a reject or an undo that
was cut off halfway and deletes files rejected more than KEEP_DAYS ago.

Reversing a change: each *_edit records what one action changed, as plain JSON,
and undo_edits() takes back exactly that. Anything changed again since is left
as it is and reported, never overwritten.

No gradio, no network.
"""
import copy
import errno
import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fsutil
from shortname import (
    load_series_aliases,
    revert_shortname_entry,
    save_layout,
    save_series_aliases,
)
from tagger import normalize_subreddit, read_subreddit_map, remove_subreddit_map_entry

UNDO_PATH = Path("data/undo.json")
REJECTED_DIR = Path("data/rejected")
DECISION_LIMIT = 20
KEEP_DAYS = 7
DECISIONS = ("accept", "reject")


def _write_bytes(path, data):
    """Atomic write, through a temp file of its own."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        fsutil.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- #
# The history
# --------------------------------------------------------------------------- #
class UndoHistory:
    def __init__(self, path=UNDO_PATH):
        self.path = Path(path)
        self.steps = []
        self.next_id = 1
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            steps, next_id = data["steps"], int(data["next_id"])
            if all(s["type"] in DECISIONS + ("skip",) and s["key"] and s["id"] < next_id
                   for s in steps):
                self.steps, self.next_id = steps, next_id
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"  warning: {self.path} couldn't be read, starting with no undo steps: {exc}")

    def last(self):
        return self.steps[-1] if self.steps else None

    def last_id(self):
        return self.steps[-1]["id"] if self.steps else 0

    def push(self, step):
        """Add a step. False when it couldn't be written to disk; it still works
        until the app closes."""
        self.steps.append({**step, "id": self.next_id})
        self.next_id += 1
        decisions = [i for i, s in enumerate(self.steps) if s["type"] in DECISIONS]
        if len(decisions) > DECISION_LIMIT:
            # Steps are undone in order, so what came before the dropped one goes too.
            del self.steps[:decisions[-DECISION_LIMIT - 1] + 1]
        return self._save()

    def drop_last(self):
        if self.steps:
            self.steps.pop()
        return self._save()

    def clear(self):
        self.steps = []
        return self._save()

    def _save(self):
        try:
            _write_bytes(self.path, json.dumps(
                {"next_id": self.next_id, "steps": self.steps}, ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            print(f"  warning: the undo history couldn't be saved: {exc}")
            return False
        return True


# --------------------------------------------------------------------------- #
# Rejected files
# --------------------------------------------------------------------------- #
def rejected_path(key, local_path):
    """Where Reject keeps the file of manifest entry `key`."""
    return REJECTED_DIR / f"{key}{Path(local_path).suffix}"


def move_file(src, dst):
    """Move one file. A failure leaves it where it was. staging/ may be a link to
    another drive, where a rename can't work: copy, then delete."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        fsutil.replace(src, dst)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        shutil.copy2(src, tmp)
        fsutil.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        src.unlink()
    except OSError:
        dst.unlink(missing_ok=True)
        raise


def _rejected_time(entry):
    try:
        when = datetime.fromisoformat(entry["rejected_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def has_expired(entry, now=None):
    when = _rejected_time(entry)
    return when is not None and (now or datetime.now(timezone.utc)) - when > timedelta(days=KEEP_DAYS)


def tidy_rejected(manifest, now=None):
    """App start only. (files put right, files deleted). The manifest on disk
    decides, and is never changed here. A file with no matching entry stays."""
    fixed = deleted = 0
    for key, entry in manifest.items():
        local, status = entry.get("local_path"), entry.get("status")
        if not local or status not in ("pending_review", "rejected"):
            continue
        if status == "rejected" and _rejected_time(entry) is None:
            continue
        kept, staged = rejected_path(key, local), Path(local)
        try:
            if status == "pending_review":
                if kept.exists() and not staged.exists():  # cut off before the save
                    move_file(kept, staged)
                    fixed += 1
                continue
            if staged.exists() and not kept.exists():  # an undo cut off before the save
                move_file(staged, kept)
                fixed += 1
            if has_expired(entry, now) and kept.exists():
                kept.unlink()
                deleted += 1
        except OSError as exc:
            print(f"  warning: couldn't tidy the rejected file {kept}: {exc}")
    return fixed, deleted


# --------------------------------------------------------------------------- #
# Rolling back a half-finished action
# --------------------------------------------------------------------------- #
class FileBackup:
    """The exact bytes of a few small files, to put back if an action fails partway."""

    def __init__(self, paths):
        self.files = {}
        for path in map(Path, paths):
            self.files[path] = path.read_bytes() if path.exists() else None

    def restore(self):
        """Best effort on every file; returns the ones that couldn't be put back."""
        failed = []
        for path, data in self.files.items():
            try:
                now = path.read_bytes() if path.exists() else None
                if now == data:
                    continue
                if data is None:
                    path.unlink()
                else:
                    _write_bytes(path, data)
            except OSError:
                failed.append(str(path))
        return failed


# --------------------------------------------------------------------------- #
# Recording a change, and taking back only that change
# --------------------------------------------------------------------------- #
def layout_edit(before, after):
    """What changed between two layouts, or None. A new franchise is one unit;
    every other table is compared entry by entry."""
    edits = []
    _diff(before, after, [], edits)
    return {"op": "layout", "edits": copy.deepcopy(edits)} if edits else None


def _diff(before, after, path, edits):
    for at, (name, old) in enumerate(before.items()):
        if name not in after:
            edits.append({"do": "removed", "path": path + [name], "old": old, "at": at})
    for name, new in after.items():
        here = path + [name]
        if name not in before:
            if new and isinstance(new, (dict, list)) and path != ["franchises"]:
                edits.append({"do": "made", "path": here})
                if isinstance(new, dict):
                    _diff({}, new, here, edits)
                else:
                    edits.append({"do": "listed", "path": here, "added": list(new), "removed": []})
            else:
                edits.append({"do": "added", "path": here, "new": new})
            continue
        old = before[name]
        if old == new:
            continue
        if isinstance(old, dict) and isinstance(new, dict):
            _diff(old, new, here, edits)
        elif isinstance(old, list) and isinstance(new, list):
            edits.append({"do": "listed", "path": here,
                          "added": [x for x in new if x not in old],
                          "removed": [[i, x] for i, x in enumerate(old) if x not in new]})
        else:
            edits.append({"do": "changed", "path": here, "old": old, "new": new})


def _insert_key(table, name, value, at):
    items = list(table.items())
    items.insert(at, (name, value))
    table.clear()
    table.update(items)


def _put_back(table, name, old, at):
    """Restore a removed key; merge if a new table has taken its place."""
    if name not in table:
        _insert_key(table, name, old, at)
        return True
    if isinstance(old, dict) and isinstance(table[name], dict):
        return all([_put_back(table[name], k, v, i) for i, (k, v) in enumerate(old.items())])
    return table[name] == old


def _undo_layout(edits, layout):
    clean = True
    for edit in reversed(copy.deepcopy(edits)):
        *parents, name = edit["path"]
        table = layout
        for part in parents:
            table = table.get(part) if isinstance(table, dict) else None
        if not isinstance(table, dict):
            clean = clean and edit["do"] == "made"
            continue
        do = edit["do"]
        if do == "removed":
            clean &= _put_back(table, name, edit["old"], edit["at"])
        elif do == "made":
            if name in table and not table[name]:
                del table[name]
        elif do == "added":
            if name in table and table[name] == edit["new"]:
                del table[name]
            else:
                clean = False
        elif do == "changed":
            if table.get(name) == edit["new"]:
                table[name] = edit["old"]
            else:
                clean = False
        elif do == "listed":
            items = table.get(name)
            if not isinstance(items, list):
                clean = False
                continue
            for item in edit["added"]:
                if item in items:
                    items.remove(item)
                else:
                    clean = False
            for at, item in edit["removed"]:
                if item not in items:
                    items.insert(at, item)
    return clean


def undo_edits(edits, layout):
    """Take back recorded settings changes, newest first. `layout` is changed in
    place and saved. Returns the names of files where something had been changed
    again since, and was left alone. OSError when a file can't be written."""
    left = []
    for edit in reversed(edits):
        op = edit["op"]
        if op == "layout":
            before = copy.deepcopy(layout)
            if not _undo_layout(edit["edits"], layout):
                left.append("layout.json")
            if layout != before:
                save_layout(layout)
        elif op == "shortname":
            if not revert_shortname_entry(Path(edit["path"]), edit["code"], edit["full"],
                                          edit["prior_line"], edit["existed"]):
                left.append(Path(edit["path"]).name)
        elif op == "series_alias":
            aliases = load_series_aliases()
            if aliases.get(edit["variant"]) != edit["canonical"]:
                left.append("series_aliases.json")
                continue
            if edit["prior"] is None:
                del aliases[edit["variant"]]
            else:
                aliases[edit["variant"]] = edit["prior"]
            save_series_aliases(aliases)
        elif op == "subreddit":
            if read_subreddit_map().get(normalize_subreddit(edit["subreddit"])) == edit["value"]:
                remove_subreddit_map_entry(edit["subreddit"])
            else:
                left.append("subreddit_map.json")
        else:
            raise ValueError(f"unknown undo step {op!r}")
    return left
