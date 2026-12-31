"""What stands between other websites and Oshiire's local server.

Binding 127.0.0.1 keeps other computers out, not other web pages: a page open in
the same browser can send requests here, and a name that resolves to 127.0.0.1
(DNS rebinding) makes them same-origin for it. LocalOnlyMiddleware refuses both,
and keeps files in the archive from running as pages on our origin.

Passed to every demo.launch() as `app_kwargs=webguard.app_kwargs(...)`. Gradio
adds its CORS middleware outside this one, so it answers a preflight OPTIONS
itself; the request that would follow still ends here. No gradio import.
"""
import os
import re
from urllib.parse import urlsplit

from starlette.middleware import Middleware

_HOST_RE = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?", re.IGNORECASE)
_FILE_ROUTE_RE = re.compile(r"(?:/gradio_api)?/file[=/](.*)", re.DOTALL)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Shown in place. image/svg+xml is missing on purpose: an SVG can hold scripts.
_INLINE_TYPES = frozenset({
    "image/jpeg", "image/pjpeg", "image/png", "image/apng", "image/x-png", "image/gif",
    "image/webp", "image/avif", "image/bmp", "image/x-ms-bmp", "image/tiff", "image/heic",
    "image/heif", "image/jxl", "image/x-icon", "image/vnd.microsoft.icon",
    "application/font-woff", "application/font-woff2", "application/x-font-woff",
    "application/x-font-ttf", "application/x-font-otf", "application/vnd.ms-fontobject",
})
_INLINE_FAMILIES = ("video/", "audio/", "font/")


def _header(scope, name):
    """The header's value, None when absent, "" when it was sent more than once."""
    values = [v for k, v in scope.get("headers") or () if k.lower() == name]
    if not values:
        return None
    return values[0].decode("latin-1").strip() if len(values) == 1 else ""


def host_allowed(host):
    return bool(host) and _HOST_RE.fullmatch(host) is not None


def origin_matches(origin, host):
    """True when `origin` is this server's own page. "null" never is."""
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme == "http" and parts.netloc.lower() == host.lower()


def may_show_inline(content_type):
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return kind in _INLINE_TYPES or kind.startswith(_INLINE_FAMILIES)


class LocalOnlyMiddleware:
    """`inline_paths`: absolute paths of our own files that stay as Gradio serves
    them whatever their type (the unsave userscript)."""

    def __init__(self, app, inline_paths=()):
        self.app = app
        self.inline_paths = frozenset(self._key(p) for p in inline_paths)

    @staticmethod
    def _key(path):
        return os.path.normcase(str(path))

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        host = _header(scope, b"host")
        origin = _header(scope, b"origin")
        checks_origin = scope["type"] == "websocket" or scope["method"] not in _SAFE_METHODS
        if not host_allowed(host) or (
                checks_origin and origin is not None and not origin_matches(origin, host)):
            await self._refuse(scope, send)
            return
        if scope["type"] == "http":
            route = _FILE_ROUTE_RE.fullmatch(scope["path"])
            if route and self._key(route.group(1)) not in self.inline_paths:
                send = self._as_download(send)
        await self.app(scope, receive, send)

    @staticmethod
    async def _refuse(scope, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"Forbidden"
        await send({"type": "http.response.start", "status": 403, "headers": [
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
        ]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _as_download(send):
        """Wrap `send` so a file that isn't an image, video, audio or font is
        saved by the browser instead of opened."""
        async def guarded(message):
            if message["type"] == "http.response.start" and message["status"] < 300:
                headers = list(message.get("headers") or ())
                found = {k.lower(): v.decode("latin-1") for k, v in headers}
                if not may_show_inline(found.get(b"content-type")):
                    old = found.get(b"content-disposition", "")
                    _, semicolon, params = old.partition(";")
                    headers = [(k, v) for k, v in headers if k.lower() not in (
                        b"content-disposition", b"x-content-type-options")]
                    headers += [
                        (b"content-disposition",
                         f"attachment{semicolon}{params}".encode("latin-1")),
                        (b"x-content-type-options", b"nosniff"),
                    ]
                    message = {**message, "headers": headers}
            await send(message)
        return guarded


def app_kwargs(inline_paths=()):
    """A fresh app_kwargs for one demo.launch()."""
    return {"middleware": [Middleware(LocalOnlyMiddleware, inline_paths=tuple(inline_paths))]}
