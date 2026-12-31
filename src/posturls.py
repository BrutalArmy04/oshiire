"""Checks on ids and image URLs that come from Reddit pages, the CSV or --ids,
before they become part of a file name or an address. Pure, no network."""
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from hash_index import IMAGE_EXTENSIONS as KNOWN_IMAGE_EXTENSIONS

_POST_ID_RE = re.compile(r"(t3_)?[A-Za-z0-9]+")


def is_post_id(value) -> bool:
    """True for a base-36 post id, with or without its t3_."""
    return isinstance(value, str) and _POST_ID_RE.fullmatch(value) is not None


def bare_post_id(value) -> str:
    """The id without t3_, or "" when it isn't a post id."""
    return value.removeprefix("t3_") if is_post_id(value) else ""


def url_extension(url) -> str:
    """The lowercase extension of the URL's path, without a query, a "#..." or a
    ":large" after it. "" when there is none."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return ""
    return PurePosixPath(path.rsplit("/", 1)[-1].split(":", 1)[0]).suffix.lower()


def image_extension(url) -> str:
    """The extension to save the image under: a known one, else ".jpg"."""
    ext = url_extension(url)
    return ext if ext in KNOWN_IMAGE_EXTENSIONS else ".jpg"


def url_host(url) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
