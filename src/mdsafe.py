"""Text that came from outside, made safe to put inside a gr.Markdown string.

Reddit titles, subreddit names, permalinks and the names taken from them may hold
Markdown, HTML or LaTeX. gr.Markdown would render all three, so every such value
goes through one of these WHEN THE MESSAGE IS BUILT, next to the message's own
formatting. Never for a textbox, a stored value, or text for gr.HTML (that uses
html.escape).

    md_text(value)       plain text
    md_code(value)       the same, in a code span (instead of `backticks`)
    permalink_md(url)    a link when it is a reddit.com post, else plain text
"""
import re
from urllib.parse import quote, urlsplit

from manifest import display_permalink

_PUNCTUATION_RE = re.compile(r"[!-/:-@\[-`{-~]")


class _Safe(str):
    """Already escaped, so escaping it again changes nothing."""


def md_text(value) -> str:
    """`value` as literal text. Every ASCII punctuation mark becomes a numeric
    entity, which Markdown shows as the character and never reads as syntax; line
    breaks become spaces, so the text can't start a new block. None gives ""."""
    if isinstance(value, _Safe):
        return value
    text = "" if value is None else " ".join(str(value).split())
    return _Safe(_PUNCTUATION_RE.sub(lambda m: f"&#{ord(m[0])};", text))


def md_code(value) -> str:
    """`value` in a code span. A tag, because entities are not decoded between
    backticks and a name may itself contain a backtick."""
    if isinstance(value, _Safe) and value.startswith("<code>"):
        return value
    return _Safe(f"<code>{md_text(value)}</code>")


def _is_reddit_url(url) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        parts.port  # raises ValueError when it isn't a port number
    except ValueError:
        return False
    return (parts.scheme in ("http", "https")
            and (host == "reddit.com" or host.endswith(".reddit.com")))


def permalink_md(url) -> str:
    """A post's permalink: a Markdown link only for an http/https reddit.com
    address, otherwise literal text."""
    text = "" if url is None else str(url).strip()
    if not text:
        return "(no link)"
    if not _is_reddit_url(text):
        return md_text(text)
    shown = display_permalink(text)
    # Parentheses would end the link early, and "$$" would start a formula.
    target = quote(shown, safe="%/:?=&#+,;@!~").replace("&", "&amp;")
    return f"[{md_text(shown)}]({target})"
