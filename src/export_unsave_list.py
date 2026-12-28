"""Build the safe-to-unsave whitelist for the browser bulk-unsave userscript.

Reddit's saved list has a ~1,000-item listing ceiling. Once it's full, new saves
are stored but never surface in the saved list, so Oshiire's ingest
front door is wedged shut. The fix is to bulk-*unsave* only the posts Oshiire has
PROVABLY captured, freeing headroom. This script builds that whitelist; the
companion `oshiire_unsave.user.js` clicks the unsave links in the owner's own
browser.

READ-ONLY. Touches only `manifest.json` (via manifest.py) and
`data/backfill/backfill_log.jsonl`. No network, no `.env`, no secrets. Its only
output is `data/unsave_list.json` -- a flat array of BARE base-36 post ids (`t3_abc123` ->
`abc123`), the form the userscript matches against old.reddit's `data-fullname`.

Safety model (an id is emitted only if the post is provably captured):
  * Manifest entries whose status is `archived` -- the image is in the local
    archive. Keyed on the `post_id` FIELD, deduped, since gallery posts
    contribute several entries sharing one parent id; a post_id is emitted only
    when EVERY entry sharing it is archived, so one un-archived image of a
    gallery holds the whole post back. Any other status (`pending_review`,
    `download_failed`, `skipped`/`auth_walled`, `rejected`) means the image is
    NOT in the archive: unsaving such a post removes the only remaining copy
    from Reddit and loses it permanently.
  * backfill log `owned` -- image already in the local archive (no manifest entry
    is created for these, so the log is the ONLY record).
  * backfill log `dead`/`removed`, only when that is the post's LATEST fetch
    result (`manifest_skip` is not a fetch) -- the post is gone; nothing to lose.
    no_image/gallery_no_images/gallery_parse_error do not count: the page loaded,
    so the post may still be live.
  * The manifest VETOES the log: a post with any entry that is not `archived`
    (including `rejected`) is never emitted, even if logged owned or removed.
  * NOT emitted: log `failed` and `dead`/`fetch_failed` are transient (the post may
    be live and uncaptured) -- they TAINT their post_id and are subtracted from the
    final list even if the post is otherwise in the manifest (a gallery may have one
    image captured and a sibling image that failed; unsaving would lose the retry).
  * log `new`/`uncertain` create manifest entries, so they are authorized via
    manifest membership only -- never from the log alone.
"""
import json
import sys
from pathlib import Path

import fsutil
from manifest import load_manifest

LOG_PATH = Path("data/backfill") / "backfill_log.jsonl"
OUTPUT_PATH = Path("data/unsave_list.json")

# One machine-readable line the Free-up-space job page reads its count from
# (jobs.parse_unsave_count), never by parsing the human summary above. Hidden
# from the displayed job log exactly like archive.py's OSHIIRE_SUMMARY line.
COUNT_PREFIX = "OSHIIRE_UNSAVE "


def count_line(total: int) -> str:
    """The structured safe-to-unsave count, e.g. `OSHIIRE_UNSAVE total=42`."""
    return f"{COUNT_PREFIX}total={int(total)}"

# `dead` reasons that mean the post is genuinely gone (safe to unsave). A `dead`
# with reason "fetch_failed" is NOT here: a failed HTTP fetch isn't proof of
# death (could be a transient 429/timeout on a live, uncaptured post).
SAFE_DEAD_REASONS = {"removed"}


def bare(post_id: str) -> str:
    """`t3_abc123` -> `abc123`. Leaves an already-bare id untouched."""
    return post_id[3:] if post_id.startswith("t3_") else post_id


# Statuses that prove the image reached the local archive. Widen to
# {"archived", "rejected"} if a deliberate reject should also count as settled.
CAPTURED_STATUSES = {"archived"}


def collect_manifest_ids(manifest: dict) -> set[str]:
    """Bare ids of manifest posts that are fully archived, deduped on the
    `post_id` FIELD (gallery entries share one parent id across their suffixed
    dict keys).

    A post_id qualifies only when EVERY entry carrying it is `archived`. The
    aggregation is the point: a gallery contributes one entry per image, and a
    post whose image 1 archived but whose image 2 is still `pending_review` is
    NOT captured -- unsaving it would drop image 2 off Reddit before it was
    ever downloaded. Entry existence marks that ingest STARTED; only the
    terminal status marks that it finished."""
    archived: set[str] = set()
    held_back: set[str] = set()
    for entry in manifest.values():
        post_id = entry.get("post_id")
        if not post_id:
            continue
        target = archived if entry.get("status") in CAPTURED_STATUSES else held_back
        target.add(bare(post_id))
    return archived - held_back


def collect_held_back_ids(manifest: dict) -> set[str]:
    """Bare ids of manifest posts with ANY entry that is not archived. These are
    a veto: whatever the backfill log says, they are never emitted."""
    every_id = {bare(entry["post_id"]) for entry in manifest.values()
                if entry.get("post_id")}
    return every_id - collect_manifest_ids(manifest)


def scan_backfill_log(path: Path) -> tuple[set[str], set[str], set[str], set[str]]:
    """Return (owned, dead_safe, tainted_failed, tainted_fetch_failed) as sets of
    BARE ids. `owned`/`dead_safe` are candidates to add; the two tainted sets are
    posts that must be kept saved (subtracted from the final list)."""
    owned: set[str] = set()
    latest_fetch: dict[str, tuple] = {}  # bare id -> (outcome, reason), last line wins
    tainted_failed: set[str] = set()
    tainted_fetch_failed: set[str] = set()

    if not path.exists():
        print(f"note: no backfill log at {path} -- using manifest only.",
              file=sys.stderr)
        return owned, set(), tainted_failed, tainted_fetch_failed

    with path.open("r", encoding="utf-8") as f:
        for lineno, raw in enumerate(f, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                print(f"warning: skipping unparseable log line {lineno}",
                      file=sys.stderr)
                continue
            pid = rec.get("post_id")
            if not pid:
                continue
            bid = bare(pid)
            outcome = rec.get("outcome")
            reason = rec.get("reason")

            # A manifest_skip line means "not fetched", so it says nothing about
            # the post. Any other outcome, even one unknown here, is newer
            # evidence than an earlier `removed`.
            if outcome != "manifest_skip":
                latest_fetch[bid] = (outcome, reason)

            if outcome == "failed":
                tainted_failed.add(bid)
            elif outcome == "dead" and reason == "fetch_failed":
                tainted_fetch_failed.add(bid)
            elif outcome == "owned":
                owned.add(bid)
            # new / uncertain / manifest_skip: authorized via the manifest, not here.

    dead_safe = {bid for bid, (outcome, reason) in latest_fetch.items()
                 if outcome == "dead" and reason in SAFE_DEAD_REASONS}
    return owned, dead_safe, tainted_failed, tainted_fetch_failed


def build_whitelist():
    manifest = load_manifest()
    manifest_ids = collect_manifest_ids(manifest)

    owned, dead_safe, tainted_failed, tainted_fetch_failed = scan_backfill_log(LOG_PATH)
    tainted = tainted_failed | tainted_fetch_failed
    held_back = collect_held_back_ids(manifest)
    blocked = tainted | held_back

    whitelist = (manifest_ids | owned | dead_safe) - blocked

    # Non-overlapping attribution so the "from_*" counts sum to the total.
    # Priority: manifest > backfill-owned > backfill-dead.
    from_manifest = manifest_ids - blocked
    from_backfill_owned = owned - manifest_ids - blocked
    from_backfill_dead = dead_safe - manifest_ids - owned - blocked

    return {
        "whitelist": whitelist,
        "from_manifest": from_manifest,
        "from_backfill_owned": from_backfill_owned,
        "from_backfill_dead": from_backfill_dead,
        "tainted_failed": tainted_failed,
        "tainted_fetch_failed": tainted_fetch_failed,
        "vetoed": (owned | dead_safe) & held_back,
    }


def load_previous_ids(path: Path) -> "set[str] | None":
    """The id set from a prior export, or None if there's no readable previous
    file. Read BEFORE overwriting so we can report how many ids are NEW this
    run -- that count is the number of posts to drain in the browser."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return set(data) if isinstance(data, list) else None


def print_summary(r: dict) -> None:
    total = len(r["whitelist"])
    n_manifest = len(r["from_manifest"])
    n_owned = len(r["from_backfill_owned"])
    n_dead = len(r["from_backfill_dead"])

    print("Oshiire unsave whitelist")
    print(f"  from manifest .............. {n_manifest:>7,}")
    print(f"  from backfill (owned) ...... {n_owned:>7,}")
    print(f"  from backfill (dead) ....... {n_dead:>7,}")
    print("  " + "-" * 37)
    print(f"  TOTAL safe to unsave ....... {total:>7,}")
    print(f"  excluded (failed) .......... {len(r['tainted_failed']):>7,}")
    print(f"  excluded (dead/fetch_failed) {len(r['tainted_fetch_failed']):>7,}"
          "   <- kept SAVED on purpose")
    print(f"  excluded (not all archived)  {len(r['vetoed']):>7,}"
          "   <- owned/dead in the log, but the manifest says otherwise")

    # Attribution must partition the whitelist exactly.
    assert n_manifest + n_owned + n_dead == total, (
        f"count mismatch: {n_manifest}+{n_owned}+{n_dead} != {total}")


def main() -> None:
    # Manifest titles/paths may contain non-Latin (e.g. Japanese) text; the
    # Windows console defaults to cp1252 and would crash printing them.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    r = build_whitelist()

    # Read the prior export BEFORE overwriting, so we can report how many ids
    # are newly safe-to-unsave since last time (the drain count).
    previous = load_previous_ids(OUTPUT_PATH)
    if previous is None:
        new_since_last, prev_note = len(r["whitelist"]), "(no previous export)"
    else:
        new_since_last = len(r["whitelist"] - previous)
        prev_note = f"(previous export had {len(previous):,})"

    ids = sorted(r["whitelist"])  # sorted -> stable diffs
    tmp = OUTPUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(ids, indent=0), encoding="utf-8")
    fsutil.replace(tmp, OUTPUT_PATH)

    print_summary(r)
    print(f"  NEW since last export ...... {new_since_last:>7,}   <- posts to drain")
    print(f"  {prev_note}")
    print(f"Wrote {OUTPUT_PATH} ({len(ids):,} ids)")
    print(count_line(len(ids)))


if __name__ == "__main__":
    main()
