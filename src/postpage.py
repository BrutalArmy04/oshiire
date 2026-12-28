"""Reading the images out of one old.reddit post page. Pure: text in, no network.

Shared by `ingest.py`, `backfill.py` and `calibrate.py`, so the gallery markup is
described once. STDLIB ONLY: calibrate.py stays independent of the pipeline
modules (manifest/tag), and importing this must not change that.

old.reddit sends a gallery's tiles in one of two forms:
  * as ordinary markup in the page -- what GALLERY_TILE_RE matches directly;
  * collapsed, with the same markup HTML-escaped inside the `data-cachedhtml`
    attribute of the post's expando. The raw page then has no tile elements at
    all, only text that mentions "gallery-tile".
"""
import re
from html.parser import HTMLParser

# Scopes to a gallery-tile div (class order-agnostic via lookaheads, bounded
# to one tag), captures its data-media-id, then requires the SAME id to
# reappear in a nested <img src="https://preview.redd.it/<id>..."> within a
# bounded span -- a tile only counts if both halves agree, so markup drift
# makes this under-detect rather than mis-detect. See gallery_images.
GALLERY_TILE_RE = re.compile(
    r'<div\s+'
    r'(?=[^>]*\bclass="[^"]*\bgallery-tile\b[^"]*")'
    r'(?=[^>]*\bclass="[^"]*\bgallery-navigation\b[^"]*")'
    r'[^>]*?\bdata-media-id="([A-Za-z0-9]+)"[^>]*>'
    r'.{0,600}?'
    r'<img\b[^>]*\bsrc="https://preview\.redd\.it/\1(\.[A-Za-z0-9]+)(?:\?|")',
    re.DOTALL,
)

_TILE_POST_RE = re.compile(r'\bdata-id36="([^"]*)"')
_MEDIA_IDS_RE = re.compile(r'\bdata-media-ids="([^"]*)"')
# The media id is the last part of the file name: a preview link can carry the
# post's title in front of it (`some-title-v0-<id>.jpg`).
_IMAGE_LINK_RE = re.compile(
    r'https?://(?:preview|i)\.redd\.it/(?:[^/?#]*-)?([A-Za-z0-9]+)'
    r'(\.(?:jpe?g|png|gif|webp))(?:[?#].*)?',
    re.IGNORECASE,
)


class GalleryParseError(Exception):
    """Raised when the permalink fetched fine but gallery-tile markup looks
    present-but-broken -- distinct from a confirmed-empty (non-gallery) page,
    so the caller can keep this retryable instead of settling on it forever."""


class _PostParser(HTMLParser):
    """Collects, from ONE post's `thing` element only: every data-cachedhtml
    value (the parser unescapes attributes once) and the href of every link in
    its text body.

    The post ends at its own closing div, or at the comment area or the next
    `thing` if an unbalanced div hides that -- so a comment can never be read
    as part of the post."""

    def __init__(self, fullname):
        super().__init__(convert_charrefs=True)
        self.cached = []
        self.body_links = []
        self._fullname = fullname
        self._state = "before"
        self._depth = 0
        self._body_depth = None

    def handle_starttag(self, tag, attrs):
        if self._state == "after":
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if self._state == "before":
            if tag == "div" and attrs.get("data-fullname") == self._fullname:
                self._state = "inside"
                self._depth = 1
            return
        if "commentarea" in classes or "thing" in classes:
            self._state = "after"
            return
        if attrs.get("data-cachedhtml"):
            self.cached.append(attrs["data-cachedhtml"])
        if tag == "div":
            self._depth += 1
            if self._body_depth is None and "usertext-body" in classes:
                self._body_depth = self._depth
        elif tag == "a" and self._body_depth is not None:
            self.body_links.append(attrs.get("href") or "")

    def handle_endtag(self, tag):
        if self._state != "inside" or tag != "div":
            return
        if self._depth == self._body_depth:
            self._body_depth = None
        self._depth -= 1
        if self._depth == 0:
            self._state = "after"


def _parse_post(html, post_id):
    parser = _PostParser("t3_" + post_id)
    parser.feed(html)
    parser.close()
    return parser


def _collapsed_tiles(markup, post_id):
    """[(media_id, ext)] from unescaped data-cachedhtml, or GalleryParseError
    unless every tile is this post's and none is missing."""
    tiles = []
    for match in GALLERY_TILE_RE.finditer(markup):
        opening_tag = match.group(0).split(">", 1)[0]
        owner = _TILE_POST_RE.search(opening_tag)
        if owner is None or owner.group(1) != post_id:
            raise GalleryParseError("collapsed gallery has a tile from another post")
        tiles.append((match.group(1), match.group(2).lower()))

    listed = [media_id for ids in _MEDIA_IDS_RE.findall(markup)
              for media_id in ids.split(",")]
    if not tiles or [media_id for media_id, _ in tiles] != listed:
        raise GalleryParseError(
            f"collapsed gallery lists {len(listed)} image(s) but {len(tiles)} "
            f"tile(s) matched, or in a different order")
    return tiles


def gallery_images(html, post_id):
    """Ordered, de-duplicated (media_id, ext) pairs for the gallery on a post's
    page. `post_id` is the BARE id. Empty means the page has no gallery markup.

    Raises:
        GalleryParseError -- gallery markup is present but could not be read in
            full. Never returns part of a collapsed gallery.
    """
    tiles = [(m.group(1), m.group(2).lower()) for m in GALLERY_TILE_RE.finditer(html)]
    if not tiles and "gallery-tile" in html:
        cached = [c for c in _parse_post(html, post_id).cached if "gallery-tile" in c]
        if not cached:
            raise GalleryParseError("gallery-tile markup present but no tile matched")
        tiles = _collapsed_tiles("".join(cached), post_id)

    seen = {}
    for media_id, ext in tiles:
        seen.setdefault(media_id, ext)
    return list(seen.items())


def body_images(html, post_id):
    """Ordered (media_id, ext) pairs, one per media id, for every preview.redd.it
    or i.redd.it image linked in a text post's own body, whatever the link's
    visible text is. Comments are never read."""
    seen = {}
    for href in _parse_post(html, post_id).body_links:
        match = _IMAGE_LINK_RE.fullmatch(href.strip())
        if match:
            seen.setdefault(match.group(1), match.group(2).lower())
    return list(seen.items())


def image_url(media_id, ext):
    """The full-size original for a Reddit media id."""
    return f"https://i.redd.it/{media_id}{ext}"
