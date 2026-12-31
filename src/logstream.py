"""The stream app.py puts in place of stdout/stderr when there is no console: a
text file that hides secrets before anything reaches the disk. redact() is also
what the job log uses. Stdlib only, so the log is ready before any heavy import.

A secret can arrive split over two writes, so text is held until its line ends.
flush() writes an unfinished line too (a crash message must not be lost), except
for an ending that could be the start of a known secret. What was flushed is
remembered until the line ends, so the rest of the line is hidden in context.
"""
import io
import re
import threading

_REDACTED = "[redacted]"
_FEED_RE = re.compile(r"(feed=)[^&\s]+")
_SESSION_RE = re.compile(r"(reddit_session=)[^&\s]+")
_TOKEN_RE = re.compile(r"(token_v2=)[^&\s]+")
_COOKIE_RE = re.compile(r"(Cookie:).*", re.IGNORECASE)

_LINE_END_RE = re.compile(r"[\r\n]")
_MIN_MASKED = 4  # a held ending shorter than this is too short to be worth hiding


def redact(line, secrets=()):
    """Mask the per-account feed token, the two session secrets, any Cookie:
    header value, and every literal `secrets` value that appears anywhere in the
    line. Ordinary lines come back byte-identical."""
    line = _FEED_RE.sub(r"\1" + _REDACTED, line)
    line = _SESSION_RE.sub(r"\1" + _REDACTED, line)
    line = _TOKEN_RE.sub(r"\1" + _REDACTED, line)
    line = _COOKIE_RE.sub(r"\1 " + _REDACTED, line)
    for secret in secrets:
        line = line.replace(secret, _REDACTED)
    return line


class _Line:
    """One thread's unfinished line: its raw text, and how much of the hidden
    version is already in the file."""
    __slots__ = ("raw", "shown")

    def __init__(self):
        self.raw = ""
        self.shown = ""


class RedactingStream(io.TextIOBase):
    """`secrets()` gives the current list of secret values and
    is asked again on every write, so a cookie saved meanwhile is covered. Values
    seen once stay hidden."""

    def __init__(self, stream, secrets):
        self._stream = stream
        self._get_secrets = secrets
        self._known = set()
        self._ordered = []
        self._lines = {}  # thread id -> _Line, so two threads' lines never mix
        self._lock = threading.RLock()
        self._refreshing = False

    # -- the file underneath ------------------------------------------------- #
    @property
    def encoding(self):
        return self._stream.encoding

    @property
    def errors(self):
        return self._stream.errors

    @property
    def name(self):
        return self._stream.name

    def fileno(self):
        return self._stream.fileno()

    def isatty(self):
        return self._stream.isatty()

    def writable(self):
        return True

    def reconfigure(self, **kwargs):
        with self._lock:
            self._stream.reconfigure(**kwargs)

    # -- hiding -------------------------------------------------------------- #
    def _refresh(self):
        if self._refreshing:  # the lookup itself printed something
            return
        self._refreshing = True
        try:
            new = set(self._get_secrets()) - self._known
        except Exception:
            new = ()  # keep the ones already known
        finally:
            self._refreshing = False
        if new:
            self._known |= new
            self._ordered = sorted(self._known, key=len, reverse=True)

    def _held(self, text):
        """How many characters at the end of `text` could begin a secret."""
        longest = 0
        for secret in self._ordered:
            for n in range(min(len(secret) - 1, len(text)), longest, -1):
                if text.endswith(secret[:n]):
                    longest = n
                    break
        return longest

    def _show(self, line, safe):
        """Write what `safe` adds to the part of this line already in the file."""
        if safe.startswith(line.shown):
            self._stream.write(safe[len(line.shown):])
        else:  # a secret became known halfway through the line
            self._stream.write("\n" + safe)
        line.shown = safe

    def _finish(self, line):
        held = self._held(line.raw)
        if held >= _MIN_MASKED:
            line.raw = line.raw[:-held]
            self._show(line, redact(line.raw, self._ordered) + _REDACTED)
        else:
            self._show(line, redact(line.raw, self._ordered))

    # -- TextIO -------------------------------------------------------------- #
    def write(self, text):
        if not isinstance(text, str):
            raise TypeError(f"write() argument must be str, not {type(text).__name__}")
        with self._lock:
            if self.closed:
                raise ValueError("I/O operation on closed file.")
            self._refresh()
            key = threading.get_ident()
            line = self._lines.pop(key, None) or _Line()
            rest = text
            while (end := _LINE_END_RE.search(rest)) is not None:
                line.raw += rest[:end.start()]
                self._show(line, redact(line.raw, self._ordered))
                self._stream.write(end.group())
                rest = rest[end.end():]
                line = _Line()
            line.raw += rest
            if line.raw:
                self._lines[key] = line
        return len(text)

    def flush(self):
        with self._lock:
            if self.closed:
                return
            self._refresh()
            for line in self._lines.values():
                held = self._held(line.raw)
                ready = line.raw[:len(line.raw) - held]
                self._show(line, redact(ready, self._ordered))
            self._stream.flush()

    def finish(self):
        """Write everything still held. For the end of the process."""
        with self._lock:
            if self.closed:
                return
            self._refresh()
            for line in self._lines.values():
                self._finish(line)
            self._lines.clear()
            self._stream.flush()

    def close(self):
        with self._lock:
            if self.closed:
                return
            try:
                self.finish()
            finally:
                try:
                    super().close()  # flushes, so the file has to be open still
                finally:
                    self._stream.close()
