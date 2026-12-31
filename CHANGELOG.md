# Changelog

All notable changes to Oshiire are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- Text from Reddit (titles, subreddits, links and names taken from them) is now shown exactly as written in Review, Resolve and Manage. Before, a title could load images from other sites or cover the page, and a title like `<Sensei> <3` looked blank. Only links to reddit.com can be clicked.
- Other websites open in your browser can no longer send requests to Oshiire's local server, or read from it through a domain name that points to your computer.
- Files in your archive that could run as a web page, such as `.html` and `.svg`, are now downloaded instead of opened. Images, video, audio and fonts still open.
- Image downloads only go to public http and https addresses, checked again on every redirect. Your Reddit username is sent only to Reddit's own sites.
- Nothing is filed outside your archive folder. If a setting such as a franchise alias leads out of it, the image is flagged and Resolve names the setting. Settings and Character Folders also refuse folder names that can't be used.
- Your Reddit login is only ever sent to `https://old.reddit.com`, and it is now also hidden in `data/oshiire.log`, including when it is quoted or URL-encoded.
- AI tagging no longer contacts Hugging Face once the model is downloaded, and Gradio's and Hugging Face's usage reporting is off everywhere.

### Fixed
- A link that returns a web page or another file that isn't an image is now recorded as a failed download instead of appearing in Review. Checking your whole saved list tries such a link 5 times in total, then stops.
- Images are saved under a normal image extension, whatever the link ends with, and a post with an invalid id is skipped and reported instead of stopping the run.
- Opening Oshiire a second time while the first copy is still starting no longer opens two browser tabs.
- Settings: a shortname can be renamed to a different series and keep its code.
- AI tagging now shows live progress while it works, saves every 25 images and at the end (keeping finished work if interrupted or if the model fails, and saving nothing when there is nothing to tag), and skips unreadable image files with a log message instead of stopping the run.
- After an Ingest that finds nothing new, the "about 1,000 posts" hint and "Free up space" button now appear only when the walk read your whole saved list and it held 950 items or more (counting saved comments too, not promoted posts). Otherwise it says "Done. Nothing new to review." and hides that button.
- AI tagging no longer lists the same character twice when the model returns both a bare tag and a franchise-qualified tag, without using up group-character slots or losing the franchise. Review also drops duplicate lines in the character box when you accept older entries.
- Franchise names that differ only by Latin accents (such as "Pokémon" and "Pokemon") now match each other across routing, Sync, tagging, Review, Resolve, shortnames, and aliases, while leaving Japanese unchanged and letting separate configured spellings each keep their own settings.
- Opening Oshiire a second time during a slow start now keeps waiting instead of giving up after 30 seconds: after about 30 seconds it explains that startup can take a few minutes after a large download and offers "Stop it and start fresh", connects automatically when the first copy is ready, tells you to open Oshiire again if the first copy exited before ready, and never stops itself when stopping a starting copy.

## [1.2.0] - 2026-12-30

### Fixed
- If Ingest is interrupted partway (an error, a closed window, a crash), the next run now goes through your whole saved list. Before, it stopped at the first page it already had, and the saves further back were missed.
- A page of your saved list that holds only comments no longer ends Ingest early.
- Ingest and Backfill no longer mistake a post for Reddit's login page because its title contains "login" or its comments quote the login message.
- When Ingest reaches its page limit, it no longer tells you to run it again, which couldn't go further back. It points to Backfill instead.
- Galleries that Reddit sends collapsed are now read. Before, Ingest reported a gallery parse error for them on every run, and Backfill recorded them as having no images. Ingest picks up the ones it skipped on its next run.
- Backfill now finds images placed or linked in the body of a text post, with or without a caption.
- Backfill records a gallery it can't read in full as `gallery_parse_error`, imports none of it, and never treats it as safe to unsave.
- Review and Resolve no longer act on the wrong image when a page is out of date, for example with two tabs open or after a double click. Nothing is changed, the page shows the current image, and it says why. They also refuse to change anything while a job is running.
- Cancelling an accept now saves nothing, at any step. Before, "remember this subreddit" was saved as soon as you answered it.
- Ticking "File as Known Series" can no longer accept an image without applying it. Review stays on the image, keeps what you typed and says what to fix. If no code can be made from the name, for example a Japanese one, it asks you for one.
- "All reviewed" now appears only when nothing is waiting.
- If a file can't be moved or the manifest can't be saved, a reject or an undo is taken back completely, so the file and the manifest always agree.
- A normal Accept clears an older filing choice for that image, including "Unknown Sauce".
- Undo takes back only its own change to your settings files. Changes you made since are kept.
- Resolve: picking or saving a shortname for a series marked "no folder yet" now clears the flag. Before, the image came straight back.
- Resolve: while it asks whether to remember an alternate name, the other buttons are off, so the answer can't apply to a different image.
- The "Check my whole saved list" box no longer stays on screen when the Ingest button is gone, and can't be changed during a run.
- Sync's "Apply reconcile" now refuses while a job is running, re-reads files that changed since the scan (discarding the stale scan and asking you to scan again), and restores the in-memory manifest if saving fails.
- Progress counters from duplicate-index builds and image hashing now update in place in the job log instead of filling it (and only the last counter of each progress run is saved to `data/jobs.log`), so earlier output and warnings are never pushed out.

### Changed
- Reject moves the image to `data/rejected/` instead of deleting it. Images rejected more than 7 days ago are deleted when Oshiire starts.
- Undo in Review goes back through your last 20 accepts and rejects, and the skips between them, even after a restart.
- Skipped images come back after the ones you haven't seen yet, and the end of the queue offers "Review skipped images".
- Creating a series or character, or giving one its own folder, also creates the folder in your archive. If the archive can't be reached, Manage saves the setting and says the folder wasn't created; Resolve changes nothing.

### Added
- Review's character-name panel now offers "Create folder in `<Franchise>`" (including for nested franchises with no character folders yet), creating the folder in your archive, adding the character to the franchise (and saving an alternate name if you change it), and reversing it on Undo — even after a restart — if the folder is still empty. Both Review and Resolve also refuse folder names Windows can't use (ending in a dot, or `CON`/`PRN`/`AUX`/`NUL`/`COM1`–`COM9`/`LPT1`–`LPT9`) and the franchise's group subfolder name.
- Resolve lists images whose folder doesn't exist yet, with a "Create folder" button.
- When Ingest finds nothing new, its result offers "Check my whole saved list".
- "Check my whole saved list" on the Ingest page (`python src/ingest.py --full`) goes through the whole list instead of stopping at posts you already have. If an interruption before this version may have left gaps, run it once.
- Whenever Ingest goes through the whole list, it also tries failed downloads again. Failed gallery images recorded before this version can't be retried and are named in the log.
- `python src/backfill.py --ids ID [ID ...]` fetches specific posts again. Use it for posts an earlier Backfill logged as `no_image` or `gallery_no_images`; `--retry-failed` doesn't cover those.

## [1.1.1] - 2026-12-28

**Action required:** The unsave list could include posts Oshiire had not saved. If you use Free up saved space, make a new list before you unsave anything else: open Manage → Free up saved space and press "Make the list". Then press Clear in the Oshiire panel on Reddit, so the old list is gone, and load the new `data/unsave_list.json`.

### Fixed
- The unsave list now leaves out posts where the page loaded but no image was found, posts that looked removed once but gave a different result later, and any post with an image that isn't in your archive yet or that you rejected.
- If filing stops partway, images already filed are now recorded as filed. Before, a failure could leave them in the archive but still waiting to be filed.
- A file that was only partly copied when filing failed is removed from the archive, and the original stays in staging. Files that were already there are never touched.
- The duplicate check no longer matches new images against files you have deleted from your archive. If a drive looks unavailable, or a lot of files are missing at once, it keeps everything and says why.
- Sync no longer mistakes a wallpaper copy for the main image when the main image is missing. It reports the image as not found and says where the copy is.

### Changed
- If an image is filed but its staging file can't be deleted, filing carries on, and the File images result shows how many were left behind.
- If filing stops early, the log says how many images were filed and lists any wallpaper copies you still need to make by hand.

### Added
- `python src/hash_index.py build --prune` clears missing files from the duplicate check even when there are a lot of them.

## [1.1.0] - 2026-11-23

**Action required:** Reddit ended RSS feeds on 13 November 2026, so Oshiire now reads your saved list while logged in. Enter your Reddit username and login cookie in Manage → Settings → App → Change setup. Your old feed link is no longer used. Oshiire opens the setup window once on its own if you are coming from an earlier version.

### Added
- Ingest reads your whole saved list (up to the ~1,000 newest saves Reddit shows), not just the last ~100 the feed gave.
- A login cookie field in the setup window, with a "Test it" button and a guide to copying the cookie.
- If a job has several steps and a later one fails, the message now says which steps finished first.
- `data/jobs.log` records each job's output (secrets redacted) with start and end times and exit codes, to help work out what ran when.
- Crossposts remember the subreddit they were originally posted in.

### Changed
- Ingest walks your saved list newest-first and stops where it reaches posts it already has, saving as it goes.
- The login cookie expires. When it does, Ingest stops and says so; copy a fresh one in Manage → Settings → App → Change setup.
- The cookie lives in the setup window instead of a hand-made `.env` file (a `.env` still works and takes priority).
- If you are upgrading from an earlier version, the setup window reopens once, with a note explaining the change, if your username or cookie is missing.
- Only one job runs at a time. A command-line run is refused while Oshiire is open.

### Fixed
- Two Ingest runs at the same time could crash with a "manifest.json.tmp" error and overwrite each other's results. Each save of the manifest now uses its own temporary file.
- The cookie guide now tells you to open old.reddit.com, and "Test it" no longer reads like a total ("Logged in. Your saved list loads.").
- In Resolve, an image with no character could not be filed under an existing character folder ("This entry has no character to alias"); the button now files it there.

Some things don't work yet; see Known issues in the README.

## [1.0.1] - 2026-10-17

### Changed
- Tidier download folder and GitHub page.
- If you added Oshiire to the Start menu with 1.0.0, open Manage > Settings > App > Change setup and tick it again.

## [1.0.0] - 2026-10-17

### Added
- Download-and-run copies for Windows and Linux: unzip, double-click, no Python to install.
- A first-run setup window that asks for your saved-posts feed link and your archive folder, with a "Test it" button and help finding the link.
- Change the feed link, archive folder or username later from Manage → Settings → App.
- Optional Start menu (Windows) or app menu (Linux) entry, offered on first run.
- Optional one-time download of the AI tagging model from the setup window, so the first tagging run doesn't stall.
- Your data lives in its own folder, kept separate from the app, so updating Oshiire never touches it; open it from the Home help panel.
- Ingest new saves from your Reddit feed, and work through your older saves from Reddit's data export in batches you can stop at any time.
- Review each image one at a time: accept, fix the character or series, or reject, with undo.
- Automatic character and series suggestions from the post, with a local AI tagger as a fallback.
- A warning when an image looks like one you already have, before you file it twice.
- Preview where every accepted image will go, then file them into your sorted archive in one step.
- Wallpaper suggestions for PC and phone, based on the image's size.
- Free up room in Reddit's capped saved list by un-saving only posts Oshiire has already captured.
- Opens in your web browser or in its own window, in light, dark or your system's theme.
