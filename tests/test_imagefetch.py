"""imagefetch.py: which addresses are contacted, what is sent, what is kept.

Nothing leaves this computer: names are looked up in a table, and every
connection the code is allowed to make is led to a small server on 127.0.0.1.

    python -m unittest tests.test_imagefetch
"""
import contextlib
import io
import os
import socket
import ssl
import struct
import sys
import tempfile
import threading
import unittest
import warnings
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.request import getproxies_environment

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import requests  # noqa: E402
from PIL import Image, ImageFile  # noqa: E402

import imagefetch  # noqa: E402
import posturls  # noqa: E402

PUBLIC, PUBLIC_2, PRIVATE = "93.184.216.34", "8.8.8.8", "192.168.1.1"
VPN = "198.18.0.7"  # the kind of made-up address some VPNs give every site
PILLOW_DEFAULT = 1024 * 1024 * 1024 // 4 // 3
NOT_PUBLIC = "not on the public internet"


def image(size=(4, 4), fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", size).save(out, fmt)
    return out.getvalue()


def png_header(width, height):
    """A tiny PNG that says it is width x height."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Through a proxy the request line holds the whole address.
        path = self.path if self.path.startswith("/") else "/" + self.path.split("/", 3)[3]
        self.server.seen.append((self.path, self.headers["Host"], self.headers["User-Agent"]))
        status, headers, body = self.server.answers[path]
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            if value is not None:
                self.send_header(name, value)
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class FetchCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen, self.server.answers = [], {}
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "a.jpg"
        self.dns, self.dead, self.connected = {}, set(), []
        real_lookup, real_connect = socket.getaddrinfo, socket.create_connection

        def lookup(host, port, *args, **kwargs):
            if host in self.dns:
                return [info for ip in self.dns[host] for info in real_lookup(ip, port, *args, **kwargs)]
            if ":" in host or host.replace(".", "").isdigit():
                return real_lookup(host, port, *args, **kwargs)
            raise socket.gaierror(socket.EAI_NONAME, "unknown name")

        def connect(address, *args, **kwargs):
            self.connected.append(address[0])
            if address[0] in self.dead:
                raise ConnectionRefusedError("refused")
            return real_connect(self.server.server_address)

        clean = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        for patch in (
            mock.patch.object(imagefetch.socket, "getaddrinfo", lookup),
            mock.patch.object(imagefetch, "allowed_gai_family", lambda: socket.AF_UNSPEC),
            mock.patch("urllib3.util.connection.create_connection", connect),
            mock.patch.dict(os.environ, {**clean, "REDDIT_USERNAME": "SomeUser"}, clear=True),
            mock.patch("requests.utils.getproxies", getproxies_environment),  # never the system's proxy
            # _configure_pillow changes both for the whole process.
            mock.patch.object(Image, "MAX_IMAGE_PIXELS", PILLOW_DEFAULT),
            mock.patch.object(ImageFile, "LOAD_TRUNCATED_IMAGES", False),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def answer(self, path, body=b"", status=200, **headers):
        self.server.answers[path] = (status, {k.replace("_", "-"): v for k, v in headers.items()}, body)

    def get(self, url):
        imagefetch.download_image(url, self.dest, timeout=5)

    def files(self):
        return sorted(p.name for p in self.dest.parent.iterdir())

    def fails(self, url, error=requests.RequestException):
        """It raises `error`, and leaves neither the image nor a temporary file."""
        with self.assertRaises(error) as caught:
            self.get(url)
        self.assertEqual(self.files(), [])
        return caught.exception

    def refused(self, url, text="", permanent=False):
        exc = self.fails(url, imagefetch.DownloadRefused)
        self.assertIn(text, str(exc))
        self.assertEqual(exc.permanent, permanent)


class AddressTest(FetchCase):
    def test_which_addresses_are_public(self):
        for ip in (PUBLIC, PUBLIC_2, "2606:4700::1111", "::ffff:8.8.8.8"):
            self.assertTrue(imagefetch.is_public(ip), ip)
        for ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", PRIVATE, "169.254.169.254", "0.0.0.0", VPN,
                   "100.64.0.1", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fc00::1",
                   "ff02::1", "::ffff:127.0.0.1", "2002:7f00:1::", "64:ff9b::7f00:1", "junk"):
            self.assertFalse(imagefetch.is_public(ip), ip)

    def test_only_http_and_https(self):
        for url in ("file:///etc/passwd", "ftp://a.example/x.png", "data:image/png,x", "//a.example/x",
                    "/r/x", "", "http://", "http://a.example:bad/x", "http://[oops"):
            with self.subTest(url=url):
                self.refused(url)
        self.assertEqual(self.connected, [])

    def test_a_private_address_is_never_contacted(self):
        self.dns = {"lan.example": [PRIVATE], "loop.example": ["127.0.0.1", "::1"]}
        for url in ("http://lan.example/x.png", "https://loop.example/x.png", "http://127.0.0.1/x",
                    "http://169.254.169.254/latest", "http://[::1]/x", "https://10.0.0.1/x"):
            with self.subTest(url=url):
                self.refused(url, NOT_PUBLIC)
        self.assertEqual((self.connected, self.server.seen), ([], []))

    def test_a_public_host_is_reached_by_the_address_that_was_checked(self):
        self.dns = {"a.example": [PUBLIC]}
        self.answer("/x.png", image())
        self.get("http://a.example/x.png")
        self.assertEqual(self.connected, [PUBLIC])
        self.assertEqual(self.server.seen[0][1], "a.example")
        self.assertEqual((self.files(), self.dest.read_bytes()), (["a.jpg"], image()))

    def test_several_addresses_with_the_first_one_failing(self):
        self.dns = {"a.example": [PRIVATE, PUBLIC, PUBLIC_2]}
        self.dead = {PUBLIC}
        self.answer("/x.png", image())
        self.get("http://a.example/x.png")
        self.assertEqual(self.connected, [PUBLIC, PUBLIC_2])  # the private one is never tried

    def test_no_address_answers_or_none_exists(self):
        self.dns, self.dead = {"a.example": [PUBLIC, PUBLIC_2]}, {PUBLIC, PUBLIC_2}
        self.fails("http://a.example/x.png", requests.ConnectionError)
        self.fails("http://unknown.example/x.png", requests.ConnectionError)

    def test_a_redirect_to_a_private_address(self):
        self.dns = {"a.example": [PUBLIC], "lan.example": [PRIVATE]}
        for target in ("http://lan.example/x", "http://127.0.0.1/x", "file:///x", "http://[oops"):
            with self.subTest(target=target):
                self.answer("/go", status=302, Location=target)
                self.connected.clear()
                self.refused("http://a.example/go")
                self.assertEqual(self.connected, [PUBLIC])

    def test_other_redirects_are_followed_up_to_a_limit(self):
        self.dns = {"a.example": [PUBLIC], "b.example": [PUBLIC_2]}
        self.answer("/go", status=302, Location="http://b.example/x.png")
        self.answer("/loop", status=302, Location="/loop")
        self.answer("/x.png", image())
        self.fails("http://a.example/loop", requests.TooManyRedirects)
        self.connected.clear()
        self.get("http://a.example/go")
        self.assertEqual(self.connected, [PUBLIC, PUBLIC_2])


class HttpsTest(FetchCase):
    """These stop at the TLS handshake: what counts is the name it is checked with."""

    def handshake(self, url):
        seen = {}

        def wrap(sock, **kwargs):
            seen.update(kwargs)
            sock.close()
            raise ssl.SSLError("stop here")

        with mock.patch("urllib3.connection._ssl_wrap_socket_and_match_hostname", wrap):
            self.fails(url)
        return seen

    def test_the_certificate_is_checked_against_the_name_not_the_address(self):
        self.dns = {"a.example": [PRIVATE, PUBLIC]}
        seen = self.handshake("https://a.example/x.png")
        self.assertEqual(self.connected, [PUBLIC])
        self.assertEqual(seen["server_hostname"], "a.example")
        self.assertEqual(ssl.CERT_REQUIRED, imagefetch_cert(seen["cert_reqs"]))
        self.assertIn(seen["assert_hostname"], (None, "a.example"))
        self.assertIsNone(seen["assert_fingerprint"])

    def test_reddits_image_hosts_work_on_a_vpn_address(self):
        for host in ("i.redd.it", "preview.redd.it", "b.thumbs.redditmedia.com", "www.redditstatic.com"):
            with self.subTest(host=host):
                self.dns = {host: [VPN]}
                self.connected.clear()
                self.assertEqual(self.handshake(f"https://{host}/x.png")["server_hostname"], host)
                self.assertEqual(self.connected, [host])

    def test_only_those_hosts_and_only_over_https(self):
        for url in ("http://i.redd.it/x.png", "https://i.redd.it.evil.example/x.png",
                    "https://notredd.it/x.png", "https://www.reddit.com/x.png"):
            with self.subTest(url=url):
                self.dns = {url.split("/")[2]: [VPN]}
                self.refused(url, NOT_PUBLIC)

    def test_a_reddit_host_cannot_redirect_to_a_private_address(self):
        self.dns = {"lan.example": [PRIVATE]}
        redirect = requests.Response()
        redirect.status_code, redirect.url, redirect.raw = 302, "https://i.redd.it/x.png", io.BytesIO()
        redirect.headers["Location"] = "https://lan.example/x.png"
        real = requests.Session.get
        with mock.patch.object(requests.Session, "get", autospec=True, side_effect=lambda session, url, **kw: (
                redirect if "redd.it" in url else real(session, url, **kw))):
            self.refused("https://i.redd.it/x.png", "lan.example")
        self.assertEqual(self.connected, [])


def imagefetch_cert(value):
    return {"CERT_REQUIRED": ssl.CERT_REQUIRED}.get(value, value)


class ProxyTest(FetchCase):
    def setUp(self):
        super().setUp()
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.answer("/x.png", image())

    def test_a_name_only_the_proxy_can_look_up(self):
        self.get("http://proxy-only.example/x.png")
        self.assertEqual(self.server.seen[0][0], "http://proxy-only.example/x.png")

    def test_a_public_name(self):
        self.dns = {"a.example": [PUBLIC]}
        self.get("http://a.example/x.png")
        self.assertEqual(self.server.seen[0][0], "http://a.example/x.png")

    def test_a_private_address_or_name_never_reaches_the_proxy(self):
        self.dns = {"lan.example": [PRIVATE], "mixed.example": [PUBLIC, PRIVATE]}
        for host in ("127.0.0.1", "10.0.0.1", "[::1]", "lan.example", "mixed.example"):
            with self.subTest(host=host):
                self.refused(f"http://{host}/x.png", NOT_PUBLIC)
        self.assertEqual(self.server.seen, [])


class UsernameTest(FetchCase):
    def test_only_reddit_gets_it(self):
        hosts = ("a.example", "i.redd.it", "www.reddit.com", "reddit.com", "reddit.com.evil.example", "notreddit.com")
        self.dns = {host: [PUBLIC] for host in hosts}
        self.answer("/x.png", image())
        for host in hosts:
            self.get(f"http://{host}/x.png")
        agents = {host: agent for _, host, agent in self.server.seen}
        self.assertEqual({h for h, agent in agents.items() if "SomeUser" in agent},
                         {"i.redd.it", "www.reddit.com", "reddit.com"})
        self.assertTrue(agents["a.example"].startswith(imagefetch.DEFAULT_PRODUCT + ":"))


class FileTest(FetchCase):
    URL = "http://a.example/x.jpg"

    def setUp(self):
        super().setUp()
        self.dns = {"a.example": [PUBLIC]}

    def test_a_web_page_named_jpg(self):
        self.answer("/x.jpg", b"<html>gone</html>", Content_Type="text/html; charset=utf-8")
        self.refused(self.URL, "returned a web page, not an image", permanent=True)
        self.answer("/x.jpg", b"<html>gone</html>", Content_Type="image/jpeg")  # even if it lies
        self.refused(self.URL, "not an image", permanent=True)
        self.answer("/x.jpg", b"")
        self.refused(self.URL, permanent=True)

    def test_a_server_error_is_not_counted_as_a_bad_link(self):
        self.answer("/x.jpg", b"no", status=503)
        self.assertFalse(getattr(self.fails(self.URL, requests.HTTPError), "permanent", False))

    def test_a_cut_off_download(self):
        whole = image((300, 300), "BMP")
        self.answer("/x.jpg", whole[:5000], Content_Length=str(len(whole)))
        self.assertFalse(getattr(self.fails(self.URL), "permanent", False))  # worth another try

    def test_the_size_limit_with_and_without_a_length(self):
        with mock.patch.object(imagefetch, "MAX_BYTES", 1000):
            for length in ({}, {"Content_Length": None}):
                with self.subTest(length=length):
                    self.answer("/x.jpg", image((64, 64), "BMP"), **length)
                    self.refused(self.URL, "larger than", permanent=True)
            self.answer("/x.jpg", image())
            self.get(self.URL)

    def test_a_failure_keeps_a_file_that_was_already_there(self):
        self.dest.write_bytes(b"old")
        self.answer("/x.jpg", b"nope")
        with self.assertRaises(imagefetch.DownloadRefused):
            self.get(self.URL)
        self.assertEqual((self.files(), self.dest.read_bytes()), (["a.jpg"], b"old"))

    def test_a_full_disk_leaves_nothing(self):
        self.answer("/x.jpg", image())
        with mock.patch.object(imagefetch.fsutil, "replace", side_effect=OSError("disk full")):
            self.fails(self.URL, OSError)

    def test_every_format_still_works(self):
        for fmt in ("PNG", "JPEG", "GIF", "WEBP", "BMP", "TIFF", "AVIF", "ICO"):
            with self.subTest(fmt=fmt):
                self.answer("/x.jpg", image((16, 16), fmt), Content_Type="application/octet-stream")
                self.get(self.URL)
        self.answer("/x.jpg", image((200, 200), "JPEG")[:-200])  # damaged at the source, but opens
        self.get(self.URL)

    def test_an_image_above_pillows_default_limit(self):
        big = png_header(20000, 15000)
        with self.assertRaises(Image.DecompressionBombError):
            Image.open(io.BytesIO(big))  # what Pillow does on its own
        self.answer("/x.jpg", big)
        self.get(self.URL)

    def test_a_size_warning_is_not_a_failure_but_the_projects_limit_is(self):
        self.answer("/x.jpg", png_header(30000, 20000))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            self.get(self.URL)
        self.dest.unlink()
        self.answer("/x.jpg", png_header(60000, 60000))
        self.refused(self.URL, "too large", permanent=True)


class PostUrlsTest(unittest.TestCase):
    def test_extensions(self):
        for url, ext in (("https://i.redd.it/a.PNG?x=.gif", ".png"), ("https://x.example/a.png#b.exe", ".png"),
                         ("https://x.example/a.jpg:large", ".jpg"), ("https://x.example/a.webp", ".webp"),
                         ("https://x.example/a.php", ".jpg"), ("https://x.example/a", ".jpg"),
                         ("https://x.example/a.png/b", ".jpg"), ("https://[oops", ".jpg")):
            with self.subTest(url=url):
                self.assertEqual(posturls.image_extension(url), ext)

    def test_ids(self):
        for good in ("t3_1abC", "abc", "0"):
            self.assertTrue(posturls.is_post_id(good))
        for bad in ("", "t3_", "../x", "a/b", "a b", "t1_a", "a\n", "é", None, 5):
            self.assertFalse(posturls.is_post_id(bad), bad)
        self.assertEqual((posturls.bare_post_id("t3_a"), posturls.bare_post_id("../a")), ("a", ""))


if __name__ == "__main__":
    unittest.main()
