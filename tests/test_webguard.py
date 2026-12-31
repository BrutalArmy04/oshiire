"""webguard.py on a real (small) Gradio server on 127.0.0.1: other Hosts and
Origins get a 403, archive files that could run as pages are downloads, and
everything the app itself uses still works.

    python -m unittest tests.test_webguard
"""
import http.client
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import notelemetry  # noqa: E402,F401  (before gradio)
import gradio as gr  # noqa: E402

import webguard  # noqa: E402

ROUTES = ("/gradio_api/file=", "/gradio_api/file/")
PAGES = {"page.html": "<script>1</script>", "page.xhtml": "<a/>", "noext": "<html>", "other.js": "// js",
         "art.svg": '<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'}
MEDIA = ("a.png", "a.jpg", "a.gif", "a.webp", "a.avif", "a.bmp", "a.mp4", "a.mp3", "a.woff2", "a.ttf")
UPLOAD = b'--b\r\nContent-Disposition: form-data; name="files"; filename="a.txt"\r\n\r\nhi\r\n--b--\r\n'


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        for name, text in {**PAGES, "tool.user.js": "// script", "blocked.txt": "x"}.items():
            (cls.root / name).write_text(text, encoding="utf-8")
        for name in MEDIA:
            (cls.root / name).write_bytes(b"0" * 10)
        with gr.Blocks(analytics_enabled=False) as demo:
            gr.Markdown("hello")
        cls.addClassCleanup(demo.close)
        demo.launch(
            prevent_thread_lock=True, quiet=True, inbrowser=False,
            allowed_paths=[str(cls.root)], blocked_paths=[str(cls.root / "blocked.txt")],
            app_kwargs=webguard.app_kwargs(inline_paths=[cls.root / "tool.user.js"]))
        cls.port = demo.server_port

    def ask(self, path="/", method="GET", hosts=None, body=None, **headers):
        """One request with exactly these Host headers (default: the real one)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.putrequest(method, path, skip_host=True)
            for host in [f"127.0.0.1:{self.port}"] if hosts is None else hosts:
                conn.putheader("Host", host)
            for name, value in headers.items():
                conn.putheader(name.replace("_", "-"), value)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            resp = conn.getresponse()
            resp.data = resp.read()
            return resp
        finally:
            conn.close()

    def file(self, name, route=ROUTES[0]):
        return self.ask(route + (self.root / name).as_posix())

    def upload(self, **headers):
        return self.ask("/gradio_api/upload", "POST", body=UPLOAD,
                        Content_Type="multipart/form-data; boundary=b", **headers).status

    def test_good_hosts(self):
        for host in ("127.0.0.1", "localhost", f"localhost:{self.port}", "LOCALHOST", "127.0.0.1:9"):
            with self.subTest(host=host):
                self.assertEqual(self.ask(hosts=[host]).status, 200)

    def test_bad_hosts(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1.evil.example",
                     "localhost.evil.example", "127.0.0.2", "0.0.0.0", "[::1]", "127.0.0.1:"):
            for path in ("/", ROUTES[0] + (self.root / "a.png").as_posix()):
                with self.subTest(host=host, path=path):
                    self.assertEqual(self.ask(path, hosts=[host]).status, 403)

    def test_a_missing_empty_or_repeated_host(self):
        # The web server itself may answer 400 before the middleware sees it.
        for hosts in ([], [""], ["127.0.0.1", "evil.example"]):
            with self.subTest(hosts=hosts):
                self.assertIn(self.ask(hosts=hosts).status, (400, 403))

    def test_upload_origins(self):
        own = f"127.0.0.1:{self.port}"
        self.assertEqual(self.upload(), 200)  # none: not sent by a web page
        self.assertEqual(self.upload(Origin=f"http://{own}"), 200)
        for origin in ("https://evil.example", "null", "", f"https://{own}", "http://127.0.0.1:1",
                       f"http://localhost:{self.port}", f"http://{own}.evil.example"):
            with self.subTest(origin=origin):
                self.assertEqual(self.upload(Origin=origin), 403)

    def test_reading_is_not_limited_by_origin_but_gives_no_cors_access(self):
        resp = self.ask(Origin="https://evil.example")
        self.assertEqual(resp.status, 200)
        self.assertNotIn(resp.headers.get("access-control-allow-origin"), ("*", "https://evil.example"))

    def test_files_that_could_run_are_downloads(self):
        for route in ROUTES:
            for name in PAGES:
                with self.subTest(name=name, route=route):
                    resp = self.file(name, route)
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(resp.headers["content-disposition"].startswith("attachment"))
                    self.assertEqual(resp.headers.get_all("x-content-type-options"), ["nosniff"])

    def test_images_media_and_fonts_are_shown(self):
        for route in ROUTES:
            for name in MEDIA:
                with self.subTest(name=name, route=route):
                    resp = self.file(name, route)
                    self.assertEqual(resp.status, 200)
                    self.assertNotIn("attachment", resp.headers.get("content-disposition") or "")

    def test_the_userscript_opens_as_before(self):
        resp = self.file("tool.user.js")
        self.assertEqual((resp.status, resp.data), (200, b"// script"))
        self.assertNotIn("attachment", resp.headers.get("content-disposition") or "")

    def test_a_blocked_file_stays_blocked(self):
        for route in ROUTES:
            self.assertEqual(self.file("blocked.txt", route).status, 403)


class LaunchCallsTest(unittest.TestCase):
    def test_every_launch_is_guarded(self):
        for name in ("review.py", "history.py", "resolve.py"):
            with self.subTest(name=name):
                text = (REPO / "src" / name).read_text(encoding="utf-8")
                launch = text[text.rindex("demo.launch("):]
                self.assertIn("app_kwargs=webguard.app_kwargs(", launch)
                self.assertIn("blocked_paths=", launch)
                self.assertIn("analytics_enabled=False", text)
                self.assertLess(text.index("import notelemetry"), text.index("import gradio"))


if __name__ == "__main__":
    unittest.main()
