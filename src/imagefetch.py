"""The one way an image is downloaded. A saved post can link to any address, so:

  * only http/https, and only public addresses. The address is checked by the
    connection that uses it, so DNS can't change in between, and every redirect
    is a new connection. TLS still checks the certificate against the host NAME.
  * https on Reddit's own image hosts skips the address check: the certificate
    proves who answered, and some VPNs give every site a private address.
  * the Reddit username is in the User-Agent for Reddit's hosts only.
  * the file is written beside its destination and moved there once it is known
    to be an image, within MAX_BYTES.

Every failure is a requests.RequestException, like a plain download's.
"""
import ipaddress
import os
import socket
import uuid
import warnings
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NameResolutionError, NewConnectionError
from urllib3.util.connection import allowed_gai_family

import fsutil
from hash_index import _configure_pillow
from useragent import DEFAULT_PRODUCT, build_user_agent

MAX_BYTES = 200 * 1024 * 1024
MAX_REDIRECTS = 30  # requests' own limit
TIMEOUT = 30
CHUNK = 64 * 1024

TRUSTED_IMAGE_HOSTS = ("redd.it", "redditmedia.com", "redditstatic.com")
USERNAME_HOSTS = ("reddit.com", "redd.it")

_GLOBAL_V6 = ipaddress.ip_network("2000::/3")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class DownloadRefused(requests.RequestException):
    """Oshiire would not download this. `permanent` when the link answered with
    something that isn't a usable image, so asking again gives the same."""

    def __init__(self, message, permanent=False):
        super().__init__(message)
        self.permanent = permanent


class _AddressRefused(Exception):
    """Raised inside a connection. Not an OSError: urllib3 would rewrap that."""


def _on_host(host, domains):
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def is_public(address) -> bool:
    """True for an address on the public internet, looking inside IPv6 forms that
    carry an IPv4 address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            ip = inner
        elif ip not in _GLOBAL_V6:
            return False
    return ip.is_global and not ip.is_multicast


def _resolve(host, port):
    """The host's addresses, in the system's order."""
    found = socket.getaddrinfo(host.strip("[]"), port, allowed_gai_family(), socket.SOCK_STREAM)
    return list(dict.fromkeys(item[4][0] for item in found))


class _CheckedConnection:
    """Connects to one of the host's public addresses, never by name."""

    def _new_conn(self):
        if self._trusted():
            return super()._new_conn()
        name = self._dns_host
        try:
            addresses = _resolve(name, self.port)
        except (socket.gaierror, UnicodeError) as exc:
            if isinstance(exc, UnicodeError):
                exc = socket.gaierror(str(exc))
            raise NameResolutionError(self.host, self, exc) from exc
        public = [a for a in addresses if is_public(a)]
        if not public:
            raise _AddressRefused(name)
        error = None
        for address in public:
            # Only for the connect: TLS reads `host` afterwards and needs the name.
            self._dns_host = address
            try:
                return super()._new_conn()
            except (NewConnectionError, ConnectTimeoutError) as exc:
                error = exc
            finally:
                self._dns_host = name
        raise error

    def _trusted(self):
        return False


class _CheckedHTTPConnection(_CheckedConnection, HTTPConnection):
    pass


class _CheckedHTTPSConnection(_CheckedConnection, HTTPSConnection):
    def _trusted(self):
        return _on_host(self.host, TRUSTED_IMAGE_HOSTS)


class _CheckedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _CheckedHTTPConnection


class _CheckedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _CheckedHTTPSConnection


class _CheckedAdapter(HTTPAdapter):
    """Direct connections only. Through a proxy requests uses its own pools, and
    _check_proxied does what can be done from here."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _CheckedHTTPPool, "https": _CheckedHTTPSPool}


def _refuse_address(host):
    raise DownloadRefused(f"refused: {host} is not on the public internet "
                          "(a local or private address)")


def _check_proxied(host, port):
    """The proxy looks the name up, so a name this computer can't resolve is left
    to it. An address, or a name that does resolve, must be public."""
    try:
        addresses = _resolve(host, port)
    except (OSError, UnicodeError):
        return
    if not all(is_public(a) for a in addresses):
        _refuse_address(host)


def _split(url):
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise DownloadRefused("refused: the image link isn't a valid address") from None
    if parts.scheme not in ("http", "https") or not host:
        raise DownloadRefused("refused: the image link isn't an http or https address")
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


def _open(session, url, product, timeout):
    """The final response for `url`, following redirects one checked hop at a time."""
    for _ in range(MAX_REDIRECTS + 1):
        scheme, host, port = _split(url)
        proxies = session.merge_environment_settings(url, {}, True, None, None)["proxies"]
        if select_proxy(url, proxies) and not (
                scheme == "https" and _on_host(host, TRUSTED_IMAGE_HOSTS)):
            _check_proxied(host, port)
        agent = build_user_agent(product, include_username=_on_host(host, USERNAME_HOSTS))
        try:
            resp = session.get(url, headers={"User-Agent": agent}, stream=True,
                               timeout=timeout, allow_redirects=False)
        except _AddressRefused:
            _refuse_address(host)
        except ValueError as exc:
            # requests reads a redirect's target itself, even when not following it.
            if isinstance(exc, requests.RequestException):
                raise
            raise DownloadRefused("refused: a redirect to an invalid address") from None
        target = session.get_redirect_target(resp)
        if target is None:
            return resp
        resp.close()
        try:
            url = urljoin(resp.url, target)
        except ValueError:
            raise DownloadRefused("refused: a redirect to an invalid address") from None
    raise requests.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")


def _save(resp, path):
    too_big = DownloadRefused(f"larger than {MAX_BYTES // (1024 * 1024)} MB", permanent=True)
    length = resp.headers.get("Content-Length", "")
    if length.isdigit() and int(length) > MAX_BYTES:
        raise too_big
    size = 0
    with path.open("xb") as f:
        for chunk in resp.iter_content(chunk_size=CHUNK):
            size += len(chunk)
            if size > MAX_BYTES:
                raise too_big
            f.write(chunk)


def _check_image(path, content_type):
    """Pillow must recognise the file. Only its header is read, so a slightly
    damaged image still passes, and the project's own pixel limit applies."""
    from PIL import Image

    _configure_pillow()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(path):
                return
    except Image.DecompressionBombError as exc:
        raise DownloadRefused(f"the image is too large to open: {exc}", permanent=True) from exc
    except Exception as exc:
        kind = " ".join(content_type.split(";", 1)[0].split())[:60].lower()
        what = "a web page" if kind == "text/html" else (kind or "an unknown type of file")
        raise DownloadRefused(f"the link returned {what}, not an image", permanent=True) from exc


def download_image(url, dest_path, product=DEFAULT_PRODUCT, timeout=TIMEOUT):
    """Download the image at `url` to `dest_path`, which is only ever a complete,
    recognised image. Raises requests.RequestException (DownloadRefused when it
    was Oshiire's decision)."""
    dest_path = Path(dest_path)
    part = dest_path.with_name(f"{dest_path.name}.{uuid.uuid4().hex}.part")
    try:
        with requests.Session() as session:
            adapter = _CheckedAdapter()
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            with _open(session, url, product, timeout) as resp:
                resp.raise_for_status()
                _save(resp, part)
                content_type = resp.headers.get("Content-Type", "")
        _check_image(part, content_type)
        fsutil.replace(part, dest_path)
    finally:
        try:
            os.unlink(part)
        except OSError:
            pass
