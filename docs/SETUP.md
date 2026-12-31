# Setup & usage

This is the hands-on guide: install it, configure it, and run it for the
first time. For the pitch, architecture, and screenshots, see the main
[README](../README.md).

There are two ways to run Oshiire:

- **A downloaded copy** (most people): the Windows `.zip` or Linux `.tar.gz`
  from the [README](../README.md#get-started). It carries its own Python and
  every package; nothing to install. See [Downloaded copy](#downloaded-copy).
- **From source** (contributors): a git checkout with your own Python 3.14
  virtualenv. See [From source](#from-source).

Everything after those two sections — the gallery cookie, `layout.json`, the
first run, daily usage — applies to both.

## Downloaded copy

Extract the archive and start `Oshiire.bat` (Windows) or `oshiire.sh` (Linux).
The first time, a **setup window** asks for three things:

- your **Reddit username**,
- your **Reddit login cookie** (with a "Test it" button and steps for copying
  it; see [Reddit login cookie](#reddit-login-cookie) for what it is and why it
  is a secret),
- your **archive folder** — where your sorted pictures go; it may be empty, or
  a cloud-synced folder.

**Save** writes them to `data/config.env` **inside your data folder** (below),
never to a `.env`, and never into the app folder. **Skip for now** writes
nothing but a note (in `data/settings.json`) that the window was answered, so
it doesn't open again. To change them later: **Manage →
Settings → App → Change setup...** (the change applies the next time Oshiire
starts).

The first-run window also offers a **Start menu** entry (Windows) or **app
menu** entry (Linux) and a one-time **download of the AI model** (about 450 MB;
otherwise it downloads the first time AI tagging runs).

### Where everything lives

| What | Where |
|---|---|
| The app (code + its own Python) | the `Oshiire` folder you extracted. Nothing in it is yours: replace it to update, delete it to uninstall. |
| **Your data** (the data folder) | Windows `%LOCALAPPDATA%\Oshiire`, Linux `~/.local/share/oshiire` (or `$XDG_DATA_HOME/oshiire`). **? → Open data folder** on the home menu opens it. Set `OSHIIRE_HOME` to use another folder. |
| In the data folder | `manifest.json` (every post Oshiire has seen), `staging/` (images waiting for review), `layout.json`, `subreddit_map.json`, `known_series_names.txt`, and `data/`: `config.env` (the setup window's settings), `settings.json` (window mode, appearance), `series_aliases.json`, the archive index `archive_index.db`, `thumbs/`, and the run log `oshiire.log`. |
| Your sorted archive | the archive folder you chose — only **File images** writes there. |
| The AI model | the Hugging Face cache in your home folder (`.cache/huggingface`). |
| Start-menu / app-menu entry | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Oshiire.lnk` / `~/.local/share/applications/oshiire.desktop` |

On first start Oshiire creates **empty** `manifest.json`, `layout.json`,
`subreddit_map.json` and `known_series_names.txt` in the data folder; they fill
up as you review (see [layout.json: a worked example](#layoutjson-a-worked-example)).

**Updating:** download the new version, extract it, and delete the old
`Oshiire` folder. Your data folder is not touched.

**Where a setting comes from.** Oshiire reads its settings from, highest first:
the process environment, a `.env` in the **data folder**, a `.env` in the
**app folder**, then `data/config.env`. A setting that comes from a `.env` or
the environment shows as "Set in .env" in the setup window and can only be
changed there. The setup window never writes a `.env`.

## Reddit login cookie

Reddit retired its private saved-posts RSS feed on 2026-11-13. Oshiire now reads
the same saved list you see in your browser, at
`old.reddit.com/user/<your username>/saved/`, and Reddit only shows that to a
logged-in session. So **Ingest needs two things**: your Reddit **username** and
a login **cookie** copied from your browser, `REDDIT_SESSION_COOKIE`. The same
cookie is what lets the **gallery** fetch, the **Backfill** sweep and
`calibrate.py` read `old.reddit.com` pages (all of it goes out over
`curl_cffi`'s Chrome-impersonated transport, which you don't configure).

**Where to put it.** In the setup window (it opens by itself on a first run;
later, **Manage → Settings → App → Change setup...**). Paste the cookie into the
masked box and press **Test it**: it makes one request and tells you "Logged in.
Your saved list loads.", "cookie has expired or is wrong", or "this login is for
a different account than <username>". **Save** writes it to `data/config.env`
inside your data folder. A cookie you have put in a `.env` (or the environment)
instead is shown there as read-only "Set in .env" and the window never touches
it.

**To get the value:**

1. Open old.reddit.com in your browser while logged in.
2. Press F12 to open devtools, go to the **Network** tab and reload the page.
3. Click the first request (type *document*), then **Headers** →
   **Request Headers**, and copy the entire `Cookie:` value. (A leading
   `Cookie:` and surrounding quotes are fine; Oshiire strips them. It must
   contain `reddit_session=`.)
4. Paste it into the setup window.

If you prefer a file, put one line in a `.env` in the data folder (a downloaded
copy: **?** → **Open data folder**; from source: the repo folder), with your
username next to it:

```
REDDIT_USERNAME=<your username>
REDDIT_SESSION_COOKIE=reddit_session=<value>; token_v2=<value>; ...
```

Oshiire reads these fresh for every job; no restart needed.

**It expires — this will happen.** A password change or a logout invalidates
the cookie, and it expires on its own besides. When it does, **Ingest stops
with "Your Reddit login cookie has expired or is wrong"** (Reddit answers the
saved list with HTTP 403, *not* a login page). Copy a fresh cookie the same way
and paste it in **Manage → Settings → App → Change setup...**; nothing is lost,
and everything fetched before the stop is already saved. If the message instead
says **"This login is for a different account than <username>"**, the cookie
belongs to another Reddit account than the username you entered: copy it while
logged in as the right one, or correct the username.

**Treat it like a password — more than one:** whoever holds it is logged in as
you. Never paste it into an issue, a chat, or a screenshot. (In a git checkout
`.env` is gitignored, and so is `data/config.env`.)

The old `REDDIT_SAVED_FEED_URL` is no longer used. A leftover line in an old
`.env` is harmless; delete it whenever you like.

## From source

For contributors: a git checkout run with your own Python. Here the data
folder is the repo folder itself (unless `OSHIIRE_HOME` is set), so
`manifest.json`, `staging/`, `layout.json` and `data/` sit next to the code,
all gitignored.

0. **Python version — use 3.14.**

   That is what this project is developed and run on, and it is the only
   interpreter the AI tagger, the perceptual-hash tooling and the review UI have
   ever been exercised against. Older versions are **untested and unsupported**.

   To be clear about what that does and doesn't mean: nothing in the *syntax*
   requires 3.14 — the highest requirement anywhere in the codebase is
   `int.bit_count()`, which is 3.10+. So an older Python will very likely import
   and run. It is the dependency stack that is unverified there: `dghs-imgutils`,
   `onnxruntime`, `Pillow`, `imagehash` and `gradio` have not been installed or
   run below 3.14 in this project. If you try it and it works, good — but you are
   the first, and a failure is a bug report about your setup, not about the code.

   Windows users: `Oshiire.bat` invokes `.venv-win\Scripts\pythonw.exe` **by
   name** (and the pipeline steps use the sibling `python.exe`), so build your
   virtualenv at that exact path or edit `Oshiire.bat`.

1. Clone the repo, then run the installer. It builds the virtualenv at the path
   the launcher expects, installs dependencies, **and upgrades numpy** (step 2
   — the one step people miss) in one go:

   - **Windows:** double-click **`install.bat`** (or run it from a terminal). It
     creates `.venv-win` — the exact path `Oshiire.bat` invokes by name.
   - **Linux/macOS:** run **`./install.sh`**. It creates `.venv`, the path
     `oshiire.sh` uses. (Override the interpreter with `PYTHON=python3.14
     ./install.sh` if `python3` isn't 3.14.)

   The installer prints the final numpy version so you can confirm it's 2.x.

   **Manual alternative** (if you'd rather do it by hand — this is exactly what
   the installer runs). Windows, to match `Oshiire.bat`:
   ```
   python -m venv .venv-win
   .venv-win\Scripts\activate
   pip install -r requirements.txt
   pip install --upgrade numpy      <- step 2 below; do NOT skip it
   ```
   Linux/macOS (`oshiire.sh` expects `.venv`):
   ```
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   pip install --upgrade numpy      <- step 2 below; do NOT skip it
   ```
   `requirements.txt` + the numpy upgrade is all you need to run Oshiire.
   **Contributors** who want to run the opt-in end-to-end test or rebuild the
   bundled fonts also install `requirements-dev.txt` (Playwright + fonttools) —
   not needed for normal use.

   One of those dependencies is worth knowing about before it surprises you:
   `curl_cffi` is pinned (`curl_cffi==0.16.2`) and is the transport Oshiire
   uses for `old.reddit.com` HTML pages. old.reddit login-walls anything whose
   TLS/HTTP2 fingerprint isn't a real browser's, so plain `requests` gets the
   login page even carrying a valid session cookie and full browser headers;
   `curl_cffi` impersonates Chrome's fingerprint and gets real pages back. The
   pin is deliberate — the impersonation targets are tied to the bundled
   libcurl build, so an unreviewed upgrade can change what "chrome" means on
   the wire. Nothing else in the project imports it; it lives behind
   `redditclient.py`.

2. **Numpy gotcha — the installer already does this; do it yourself only if you
   installed manually.** This step is not optional, and it is the single most
   common way a setup breaks:

   `dghs-imgutils` pins `numpy<2`, but numpy 1.x has no prebuilt wheel for
   Python **3.13+** — pip falls back to the experimental MinGW build, which
   crashes on import. `onnxruntime`/`opencv`/`imgutils` all work fine with numpy
   2.x despite the stale pin, so override it:
   ```
   pip install --upgrade numpy
   ```
   (tested working: numpy 2.5.1 on 3.14.6).

   If you ever re-run `pip install -r requirements.txt` later, it silently
   downgrades numpy again — re-run the upgrade afterwards. Oshiire now
   **checks numpy at startup** and, if it's too old or the broken MinGW build,
   refuses to launch with a visible window telling you to run
   `.venv-win\Scripts\pip install --upgrade numpy` (the full log is in
   `data\oshiire.log`) — so a silent black window is no longer how you find
   out.

   The 3.13+ scoping is why this step exists rather than being a `requirements.txt`
   pin: on 3.12 and earlier the constraint resolves to a real wheel and this
   override would be unnecessary. Since the supported version is 3.14, in
   practice you always need it — but if you are experimenting on an older
   interpreter, that is the line that tells you whether to bother.

3. Get your Reddit login cookie: see [Reddit login cookie](#reddit-login-cookie)
   above for how to copy it from your browser. It is a secret — whoever holds
   it is logged in as you — and it expires, so you will repeat this now and then.
   (Reddit retired the saved-posts RSS feed on 2026-11-13, so the old feed URL
   no longer works and is not used.)

4. Give Oshiire its settings — either way works:
   - **The setup window.** Just start Oshiire (step 2 of "Your first run"):
     with no username, login cookie or archive folder configured, the same
     setup window a downloaded copy shows opens and writes them to
     `data/config.env` (see [Downloaded copy](#downloaded-copy)).
   - **A `.env`.** Copy `examples/.env.example` to `.env` and fill in:
     - `ARCHIVE_DIR` — the folder your sorted archive should live in. **This
       does not need to exist as a real archive already** — see "Your first
       run" below. It can be a cloud-synced folder like Google Drive; this
       project only ever moves files into it, the sync client handles the
       upload.
     - `REDDIT_USERNAME` — **required.** The account whose saved list Ingest
       reads (it is also in the request User-Agent per Reddit's API etiquette
       guidelines).
     - `REDDIT_SESSION_COOKIE` — **required, and a secret.** The login from
       step 3; it expires. See [Reddit login cookie](#reddit-login-cookie).

     A value in `.env` wins over `data/config.env`, and the setup window shows
     it as read-only.

5. *(Optional.)* On first start Oshiire creates **empty** `manifest.json`,
   `layout.json`, `subreddit_map.json`, `known_series_names.txt` and
   `data/series_aliases.json` for you. Copy the example config files instead
   only if you want to start from the demo content to see the format — they
   carry invented franchises that would end up in a real archive. Every
   template ships as `<name>.example.<ext>`; the copy is yours, stays local,
   and the template stays committed as documentation of the format:

   ```
   copy examples\layout.example.json             layout.json
   copy examples\known_series_names.example.txt  known_series_names.txt
   copy examples\subreddit_map.example.json      subreddit_map.json
   copy data\series_aliases.example.json data\series_aliases.json
   ```

   (`examples/.env.example` → `.env` is step 4's, if you chose a `.env`.)

   You don't need to fill these in completely before your first run — see
   below.

### Every template in the repo

| Template | Copy it to | What it is |
|---|---|---|
| `examples/.env.example` | `.env` | Username, session cookie, and archive path. **Holds a secret** (the cookie) — see step 3. |
| `examples/layout.example.json` | `layout.json` | Your archive's filing rules: per-franchise style, aliases, special folders, wallpaper thresholds. |
| `examples/known_series_names.example.txt` | `known_series_names.txt` | `SHORTNAME = Full Series Name`, for series filed into `Others/Known Series/` rather than a folder of their own. |
| `examples/subreddit_map.example.json` | `subreddit_map.json` | subreddit → franchise (+ character). Grows as you review; you don't need to pre-fill it. |
| `data/series_aliases.example.json` | `data/series_aliases.json` | Alternate series names → the canonical one. Normally written for you by `resolve.py`. |
| `data/saved_posts.example.csv` | `data/saved_posts.csv` | Shape of Reddit's data export. Copy it only to dry-run the backfill sweep before your real export arrives — then replace it. See [BACKFILL.md](BACKFILL.md). |
| `examples/manifest.example.json` | *(do not copy)* | Reference only: a real-shaped `manifest.json` with one entry per status and per routing case. The real one is created for you by the first ingest run. Field-by-field prose lives in [CLAUDE.md](../CLAUDE.md) — see "Manifest schema"; this file is the worked example of it. |
| `data/unsave_list.example.json` | *(do not copy)* | Reference only: the whitelist shape the bulk-unsave userscript consumes. Generated by `export_unsave_list.py`. |
| `data/backfill/state.example.json` | *(do not copy)* | Reference only: the backfill cursor format, for diagnosing a stalled sweep. Copying it would fast-forward the cursor past unprocessed rows. |
| `data/backfill/backfill_log.example.jsonl` | *(do not copy)* | Reference only: the run-log format. Copying it would authorise unsaving posts that were never captured. |

`data/tombstones.json` is **not** a template — it is committed, real, shared
reference data (perceptual hashes of image-host "removed" placeholder cards,
which are identical for everyone). Use it as-is.

### Where the manifest schema is written down

`manifest.json` is the single source of truth every stage reads and writes, so
it is worth knowing before you change anything:

- **The schema itself** — every field, which stage writes it, and the rules that
  look like typos but aren't (`character_guess` is `[]` and never `"Unknown"`;
  `skip_reason` and `reason` are not interchangeable; gallery entries key as
  `t3_..._1` while `post_id` stays the parent) — is in
  [CLAUDE.md](../CLAUDE.md), under **Manifest schema**. That is the definition.
- **A worked example of it** is `examples/manifest.example.json`: sixteen entries covering
  all six statuses and every routing case, each with an inline `_note`
  explaining what it demonstrates. It is a valid manifest, not a commented
  one — no invented fields, no invented statuses — so it loads through
  `manifest.py` and routes through `archive.py` exactly as a real one does.
  `tests/test_example_configs.py` asserts that it still does.

## layout.json: a worked example

`layout.json` tells the archiver how to file each franchise: as one flat
folder, as a folder with per-character subfolders, or as a shared
"lightly-collected series" bucket. Here's a concrete one, using two real
franchises, so the format maps onto an actual collection instead of an
abstract placeholder:

```json
{
  "franchise_aliases": {},
  "character_aliases": {
    "Genshin Impact": {
      "Raiden Shogun": "Raiden"
    }
  },
  "franchises": {
    "Genshin Impact": {
      "style": "nested",
      "characters": ["Ayaka", "Raiden"],
      "fallback": "root"
    },
    "Blue Archive": {
      "style": "flat"
    }
  }
}
```

That, plus a shortname entry `BtR = Bocchi the Rock` in
`known_series_names.txt`, produces this folder tree on disk:

```
ArchiveDir/
  Genshin Impact/
    Ayaka/
    Raiden/
  Blue Archive/          <- flat: everything here
  Others/Known Series/   <- shortname: art_BtR.jpg
```

What each style means:

- **`flat`** — every image for that franchise goes straight into
  `ARCHIVE_DIR/<Franchise>/`, no character subfolders. Use this for a
  franchise you don't care to split by character (`Blue Archive` above).
- **`nested`** — `ARCHIVE_DIR/<Franchise>/<Character>/`. A character with no
  matching subfolder gets flagged for review, unless the franchise sets
  `"fallback": "root"` (as `Genshin Impact` does above), in which case it
  routes to the franchise's top-level folder instead of flagging — handy
  while you're still adding character subfolders one at a time.
- **`shortname`** — for a series you've only saved a handful of images from
  and don't want a folder for at all: files go into `Others/Known Series/`
  with a `_SHORTNAME` suffix on the filename, decoded by
  `known_series_names.txt`. No entry needed in `franchises` — this is what
  happens by default for a recognized-but-unmapped series.
- **`character_aliases`** maps the name the tagger produces to the folder
  name on disk, when they differ — above, art tagged `"Raiden Shogun"` files
  into the `Raiden` subfolder. Keyed per franchise, because two franchises can
  have different characters sharing one short name.

  You mostly don't have to write these by hand. Spacing, casing, punctuation
  and two-token name order are already tolerated (`Hutao`, `hu-tao` and
  `Hu Tao` all find the `Hu Tao` folder; `Kuki Shinobu` finds `Shinobu Kuki`),
  so only genuinely different names need an entry. When you type one of those
  in the review UI and Accept, it offers to remember it — pick the folder it
  belongs to and it is saved here for you. Nothing is written unless you
  confirm, and Undo removes it again.
- **`franchise_aliases`** does the same thing one level up (franchise name →
  folder name), e.g. `"Azure Lane": "Azur Lane"`. Leave it empty (as above)
  when your tag names already match your folder names.

Sometimes the answer to "which folder does this name belong in?" is *neither* —
so that prompt has two more buttons, and both write to `layout.json` too:

- **`character_group_route`** — "Always file to Others_Group". A per-franchise
  list of names that skip the roster entirely and file into the group
  subfolder, for a tag that is really a pairing or a crowd rather than one
  character. It beats a same-named subfolder, so it is a decision, not a
  fallback.
- **`character_alias_dismissed`** — "Stop asking about this name". Silences
  the prompt for that name and does nothing else. The image is **not** routed
  by this: an unmatched name still gets flagged at archive time unless the
  franchise sets `"fallback": "root"`. Use it for a cameo or a mistagged
  string you don't want a folder for and don't want to be asked about again.

Both keys are optional — omit them entirely and nothing changes. Both are
matched by the same lenient name rule as `character_aliases`, so an answer
given for `Hu Tao` still holds when the next post tags it `hutao`, and Undo
reverts the write along with the accept that made it.

## Your first run

**The key thing to know going in: `ARCHIVE_DIR` does not need to be an
existing, already-organized archive.** Point it at any empty folder — the
first `--apply` run creates the franchise/character subfolders it needs as
it files images. You are not modeling a collection that already exists; you
are describing where new folders should go as they're needed.

Likewise, `layout.json` does not need to describe your whole collection on
day one. Start with one or two franchises you actually save art of — copy
the worked example above and swap in your own. Anything not yet in
`layout.json` either falls back to `Others/Known Series/` (if you give it a
shortname) or gets flagged in the dry-run table for you to resolve, so
nothing is lost — you just add franchises to the config as you encounter
them. `subreddit_map.json` works the same way: it starts seeded with a
handful of example subs, and grows as you go — every time review hits a
subreddit it doesn't recognize, it asks you right there (the subreddit-mapping
confirm screenshot in the README) whether and how to remember it. You don't
need to pre-populate a full subreddit map before starting.

With that in mind, the first end-to-end run looks like this:

1. **Build the archive index** — once, before anything else. From source:
   ```
   .venv-win\Scripts\python.exe src\hash_index.py build
   ```
   Always run these from the Oshiire folder, not from `src/`: the scripts
   read and write `manifest.json`, `layout.json` and `data/` relative to the
   folder you run them from.
   (A downloaded copy has no terminal step for this: Oshiire builds and
   refreshes the index itself at the end of every **File images** and
   **Backfill** run.)

   This walks `ARCHIVE_DIR` and computes a perceptual hash of every image it
   finds, into a local SQLite index under `data/`. It is strictly read-only
   over your archive — it never moves, renames, writes or deletes anything
   there.

   **Do it first**, because it is what lets review tell you an image is one you
   already have. If your `ARCHIVE_DIR` is an empty folder this finishes
   instantly and does nothing useful yet, which is fine — re-run it once you
   have art in there. If you're pointing Oshiire at an archive you have already
   built up by hand, this is the step that makes all of it visible to duplicate
   detection, and it's worth the wait (roughly 0.2s per image, so a large
   archive is a coffee break; it's resumable and incremental afterwards).

   It is also a hard prerequisite for the back-catalogue sweep — see
   [BACKFILL.md](BACKFILL.md).
2. **Double-click `Oshiire.bat`** (Windows) or **`oshiire.sh`** (Linux/macOS).
   The first time, the setup window asks for your username, login cookie and
   archive folder (see [Downloaded copy](#downloaded-copy)); then Oshiire opens in your web
   browser. Everything below is a door on the home
   menu — no terminal.
3. **Ingest** (Coming in) — walks your saved list and downloads new images
   into `staging/` (in your data folder). AI tagging runs automatically when
   the fetch finishes. Nothing is reviewed or filed yet; check `staging/` and
   you'll see the images.
4. **Review** (the big door) — go through a few images: Accept the ones tagged
   correctly, fix the character/franchise fields and then Accept the ones that
   aren't, Skip anything you're unsure about (it comes back after the rest).
   Rejected images move to `data/rejected/`; your archive isn't touched yet.
5. **Preview filing** (Putting away) — shows a table of where each accepted
   image *would* go, without moving anything. **Read this table.** If a
   franchise or character isn't in `layout.json` yet, it shows up flagged
   instead of guessed — open **Resolve** to map it to an existing folder, create
   a new one, or file it under Others.
6. **File images** (Putting away) — re-runs the same routing, this time actually
   moving files into `ARCHIVE_DIR` and creating any subfolders it needs.
7. Look in `ARCHIVE_DIR`. Your accepted images are now filed into it, in the
   shape you described in `layout.json`.

**Nothing writes to `ARCHIVE_DIR` until step 6.** Step 1 only reads it, and
steps 3–5 are entirely read/stage-only, so it's safe to stop after Preview
filing, adjust `layout.json` based on what got flagged, and re-run Preview
filing as many times as you want before ever filing.

Once you're comfortable with the loop, see Usage below for the full daily
workflow, including Backfill and the flag-resolution screen.

If **Ingest** finds nothing new even though you've saved things, nothing is
broken — you've hit Reddit's saved-listing ceiling. See
[BACKFILL.md](BACKFILL.md), which is the whole story and the fix.

If instead a run stops with **`Your Reddit login cookie has expired or is
wrong`** (ingest), **`Reddit returned its login wall`** (backfill), or ingest
warns that a gallery fetch hit the wall, your `REDDIT_SESSION_COOKIE` has
expired — a password change or a logout invalidates it, and they expire on their
own besides. Re-copy it from the browser (see
[Reddit login cookie](#reddit-login-cookie)) and re-run. Nothing is lost:
ingest keeps every page it finished, backfill rewinds its cursor to the row it
was on, and a walled gallery is recorded as a retryable `skipped` entry that the
next ingest picks up.

## Usage

The daily loop is: **double-click Oshiire, then work through the home menu.**

**One job at a time.** The pipeline scripts (Ingest, Backfill, File images,
hashing, AI tagging) each rewrite the whole manifest, so only one may run at once:
a second one stops at once with "<Job> is already running (started 20:01, process
1234)", and the home menu greys the door out with the same sentence. The same
rule keeps a **command-line** run (`python src/ingest.py` ...) from starting
while Oshiire is open: it says "Oshiire is open. Close it, or run this from the
app." (A job started from the app's own menu is always allowed.) The lock is
released by the operating system if a run crashes or is killed. Each job's log is
also appended, with start and end times and exit codes, to `data/jobs.log`
(secrets redacted); it rotates to `data/jobs.prev.log` at about 2 MB.

**Opening and closing.** `Oshiire.bat` (Windows) / `oshiire.sh` (Linux/macOS)
opens it in your **web browser** by default. Prefer its own **window**, or set
**Light / Dark / Match system**, under **Manage → Settings → App** — both are
stored in `data/settings.json` and take effect next launch (appearance also
applies to the open tab at once). In browser mode, **Quit Oshiire** in the header
stops the server (then you can close the tab); in window mode, closing the window
quits. **Closing the browser tab is fine** — you needn't Quit first: the server
keeps running in the background but **stops itself after 10 idle minutes** (never
while a job is running). A **second double-click** while it's running never
starts a second copy — in browser mode it opens another tab at the running one
(or none, if that one is still starting and about to open its own),
and otherwise (or in window mode) it shows a small window offering **Open it**
(reopen the running Oshiire) or **Stop it and start fresh** (stop the background
instance — it warns first if a job might be running — and start over).

If the **archive folder isn't reachable** (e.g. a Google Drive folder and Drive
isn't running), the home board warns and the Putting-away doors wait — start
Drive, then click **Check again**. Review, Ingest, Backfill, History and
Settings keep working meanwhile.

The menu, in workflow order:

- **Ingest** (Coming in) — walks your saved list, downloads new images into
  `staging/`, runs metadata tagging, then **AI tagging runs automatically** (the
  local WD14 tagger fills whatever metadata left unidentified) — all recorded in
  `manifest.json`. Saved posts with no importable image (text, links, video, an
  unparseable gallery) are recorded as `skipped` and never reach review. To
  inspect those from a terminal (from source):
  `.venv-win\Scripts\python.exe src\ingest.py --list-skipped` (with
  `--retry-skipped KEY` to force a re-fetch, `--reject-skipped KEY` to close one
  out for good). A link that returns something other than an image, such as a web
  page, is recorded as `download_failed`. Only a check of your whole saved list
  tries failed downloads again, and it gives up on such a link after 5 tries.
- **Backfill** (Coming in) — works through older saves from your Reddit data
  export, a batch at a time: set the batch size, and **Stop** halts at the next
  checkpoint (every finished batch is kept). It then exports the unsave
  whitelist, runs a fresh ingest, hashes the new images and rebuilds the archive
  index — the whole post-cap maintenance cycle. Read [BACKFILL.md](BACKFILL.md)
  before the first run: it needs `data/saved_posts.csv` from a Reddit data
  export, and the thresholds are worth calibrating to your own archive. The
  listing-drain step (loading the refreshed whitelist into the browser
  userscript) is documented there too.
- **Review** — one image at a time, chronological: Accept / Reject / Skip, with
  character / franchise / crossover editable before accepting. Two things show
  automatically: a **duplicate warning** when the image perceptually matches
  something already archived or still in staging (red = near-certain, amber =
  possibly related), and the image's **pixel dimensions** next to the Wallpaper
  control, with a ★ marking any wallpaper target its size suits (never
  auto-selected — you always pick). **Undo** goes back through your last 20
  accepts and rejects, and the skips between them, even after a restart. A
  rejected image is kept in `data/rejected/` for 7 days, then deleted the next
  time Oshiire starts.
- **Preview filing** (Putting away) — prints the planned moves for every
  `approved` entry without touching files. **Always read it** before File
  images; routing conflicts get flagged here.
- **Resolve** (Putting away) — only if Preview filing flagged anything (an
  unmapped franchise/character, etc.). Walk through each flagged entry and
  resolve it (map to an existing folder, create a new one, propose a shortname).
  An image whose folder is set up but doesn't exist yet gets a **Create folder**
  button.
- **File images** (Putting away) — re-runs the same routing, this time moving
  files into `ARCHIVE_DIR` and updating the manifest. Afterwards it refreshes
  the duplicate index and the unsave list.
- **History** (header) — a read-only browser of processed entries, newest
  first, filterable by status, showing where each archived image was filed. No
  edit controls and it never writes anything. (To revert a recent decision, use
  **Undo** in Review instead.)
- **Manage** (header) — **Character Folders** (promote a Known-Series series to
  its own folder, or create a new one), **Sync** (reconcile the archive against
  the manifest), and **Settings** (the five config editors plus the **App** tab
  for window/appearance).

**Where things live.** Everything below is in the data folder (a downloaded
copy: `%LOCALAPPDATA%\Oshiire` or `~/.local/share/oshiire`; from source: the
repo folder — see [Where everything lives](#where-everything-lives)). App
preferences in `data/settings.json` (window mode and appearance — never a
secret). The setup window's settings in `data/config.env`. Oshiire never writes
a `.env`. History thumbnails cache under `data/thumbs/`. The run log (useful if
something goes wrong in window mode, where there's no console) is
`data/oshiire.log`, rotated to `data/oshiire.prev.log`; your login cookie is
hidden in it. In a git checkout all
of `data/` is gitignored.

### Duplicate detection needs the archive index

The duplicate warning in step 3 compares against two things: images still in
`staging/` (hashed automatically) and everything already filed in your archive.
The archive half needs the perceptual-hash index built once — this is step 1 of
"Your first run" above:

```
.venv-win\Scripts\python.exe src\hash_index.py build
```

(In a downloaded copy, the first **File images** run builds it.)

Without it, review still works and still catches staging-vs-staging duplicates
— it just can't tell you that an image is already filed in your archive. The
index is read-only over `ARCHIVE_DIR` and lives in `data/`, which is
gitignored.

**Keep it fresh — a stale index silently stops catching duplicates.** The index
is a snapshot: art filed after it was built isn't in it, and an image that
isn't in it is compared against nothing. Two things keep it current:

- **File images** records every file it files (and every wallpaper copy) in the
  index as it goes, reusing the hash review already computed — free, and it means
  art you archive is comparable immediately.
- **Backfill**'s final step re-runs `hash_index.py build`, which is what catches
  images you added to the archive **by hand**, outside the pipeline.

Run `build` yourself after a large manual import if you don't want to wait for
the next maintenance cycle. It's resumable and only hashes files that are new
or changed, but it does stat every file under `ARCHIVE_DIR`, so allow a few
minutes on a cloud-synced folder. If review reports that some archived entries
aren't in the index yet, it falls back to their cached hashes — correct, but
narrower than a real refresh, since it can't cover files the pipeline never
handled.
