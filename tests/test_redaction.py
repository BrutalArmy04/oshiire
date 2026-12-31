"""Secrets in data/oshiire.log and job output, and where the cookie may be sent.
Every cookie here is made up, and the real .env is never read.

    python -m unittest tests.test_redaction
"""
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import ingest  # noqa: E402
import redditclient  # noqa: E402
from config_sandbox import isolated_config  # noqa: E402
from logstream import RedactingStream, redact  # noqa: E402

SECRET = "abcdef123456789"


class ConfigCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        (self.root / "app").mkdir()
        sandbox = isolated_config(self.root, self.root / "app")
        sandbox.__enter__()
        self.addCleanup(sandbox.__exit__, None, None, None)

    def save_cookie(self, line):
        (self.root / "data" / "config.env").write_text(f"REDDIT_SESSION_COOKIE={line}\n", encoding="utf-8")


class CookieFormsTest(ConfigCase):
    def test_quoted_and_url_decoded_values(self):
        self.save_cookie("""'reddit_session="abc%2Cdefgh%3D%3D"; other=short'""")
        secrets = config.secret_values()
        for form in ('"abc%2Cdefgh%3D%3D"', "abc%2Cdefgh%3D%3D", '"abc,defgh=="', "abc,defgh=="):
            with self.subTest(form=form):
                self.assertIn(form, secrets)
                self.assertNotIn("defgh", redact(f"sent {form} to", secrets))
        self.assertNotIn("short", secrets)

    def test_a_cookie_changed_while_running(self):
        out = io.StringIO()
        stream = RedactingStream(out, config.secret_watcher())
        stream.write("nothing to hide yet\n")
        for n, value in enumerate(("firstcookie1", "secondcookie22")):
            self.save_cookie(f"reddit_session={value}")
            stream.write(f"{n} {value}\n")
        stream.write("old: firstcookie1\n")  # still hidden after it was replaced
        self.assertEqual(out.getvalue(),
                         "nothing to hide yet\n0 [redacted]\n1 [redacted]\nold: [redacted]\n")

    def test_the_files_are_read_again_only_after_a_change(self):
        self.save_cookie(f"reddit_session={SECRET}")
        current = config.secret_watcher()
        with mock.patch.object(config, "secret_values", wraps=config.secret_values) as read:
            for _ in range(5):
                self.assertIn(SECRET, current())
            self.assertEqual(read.call_count, 1)
            os.environ["REDDIT_SESSION_COOKIE"] = "reddit_session=fromtheenvironment"
            self.assertIn("fromtheenvironment", current())


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.stream = RedactingStream(self.out, lambda: [SECRET])

    def test_a_secret_split_over_two_writes(self):
        for cut in range(1, len(SECRET)):
            for flush in (False, True):
                with self.subTest(cut=cut, flush=flush):
                    before = len(self.out.getvalue())
                    self.stream.write("x " + SECRET[:cut])
                    if flush:
                        self.stream.flush()
                        self.assertEqual(self.out.getvalue()[before:], "x ")
                    self.stream.write(SECRET[cut:] + " y\n")
                    self.assertEqual(self.out.getvalue()[before:], "x [redacted] y\n")

    def test_flush_writes_an_unfinished_line_once(self):
        self.stream.write("Fatal: it cr")
        self.stream.flush()
        self.stream.flush()
        self.assertEqual(self.out.getvalue(), "Fatal: it cr")
        self.stream.write("ashed\n")
        self.assertEqual(self.out.getvalue(), "Fatal: it crashed\n")

    def test_finish_writes_what_was_held_back(self):
        self.stream.write("end " + SECRET[:9])
        self.stream.finish()
        self.assertEqual(self.out.getvalue(), "end [redacted]")
        self.stream.write("\nharmless ab")
        self.stream.finish()
        self.assertTrue(self.out.getvalue().endswith("\nharmless ab"))

    def test_a_failing_lookup_keeps_the_known_secrets(self):
        self.stream.write("a\n")
        self.stream._get_secrets = mock.Mock(side_effect=OSError)
        self.stream.write(SECRET + "\n")
        self.assertEqual(self.out.getvalue(), "a\n[redacted]\n")

    def test_several_threads(self):
        def work(n):
            for _ in range(200):
                self.stream.write(f"{n}{n}{n} {SECRET[:7]}")
                self.stream.write(f"{SECRET[7:]} {n}\n")
        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lines = self.out.getvalue().splitlines()
        self.assertEqual(len(lines), 1200)
        self.assertEqual(set(lines), {f"{n}{n}{n} [redacted] {n}" for n in range(6)})

    def test_it_is_a_normal_text_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.log"
            raw = open(path, "w", encoding="utf-8", errors="replace")
            stream = RedactingStream(raw, lambda: [SECRET])
            self.assertEqual((stream.encoding, stream.errors, stream.isatty(), stream.fileno()),
                             ("utf-8", "replace", False, raw.fileno()))
            self.assertEqual(stream.write("héllo"), 5)
            print("", SECRET, file=stream, flush=True)
            with self.assertRaises(TypeError):
                stream.write(b"x")
            stream.close()
            self.assertTrue(raw.closed)
            self.assertEqual(path.read_text(encoding="utf-8"), "héllo [redacted]\n")


class LogFileTest(unittest.TestCase):
    """app._setup_stdio in a process of its own, with no console."""

    def run_app_code(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import sys\nfrom pathlib import Path\n"
                f"sys.path.insert(0, {str(REPO / 'src')!r})\n"
                "import datahome\ndatahome.APP_DIR = Path.cwd()\n"  # so no real .env can be read
                "import app\nsys.stdout = sys.stderr = None\n"
                "app._setup_stdio(Path('data'))\n" + body)
            env = {k: v for k, v in os.environ.items() if k not in config.CONFIG_KEYS}
            env["REDDIT_SESSION_COOKIE"] = f"reddit_session={SECRET}"
            subprocess.run([sys.executable, "-c", code], cwd=tmp, env=env, timeout=60,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return (Path(tmp) / "data" / "oshiire.log").read_text(encoding="utf-8")

    def test_an_unfinished_last_line_at_exit(self):
        text = self.run_app_code(f"print({SECRET!r})\nsys.stdout.write('the last words')")
        self.assertEqual(text, "[redacted]\nthe last words")

    def test_a_crash(self):
        text = self.run_app_code(f"sys.stderr.write('before: ')\nraise RuntimeError('boom ' + {SECRET!r})")
        self.assertIn("before: ", text)
        self.assertIn("RuntimeError: boom [redacted]", text)
        self.assertNotIn(SECRET, text)


class CookieDestinationTest(unittest.TestCase):
    def test_get_refuses_every_other_address(self):
        with mock.patch.object(redditclient._cffi_requests, "get") as send:
            for url in ("http://old.reddit.com/x", "https://www.reddit.com/x", "https://reddit.com/x",
                        "https://old.reddit.com:8443/x", "https://old.reddit.com@evil.example/x",
                        "https://old.reddit.com.evil.example/x", "https://user@old.reddit.com/x",
                        "//old.reddit.com/x", "/x", "", None, "https://[oops"):
                with self.subTest(url=url), self.assertRaises(redditclient.RedditFetchError):
                    redditclient.get(url, headers={"Cookie": "x"})
            send.assert_not_called()
            redditclient.get("https://old.reddit.com/x", headers={})
            send.assert_called_once()

    def test_a_permalink_is_always_forced_to_https_old_reddit(self):
        force = ingest._force_old_reddit_host
        for given, expected in (
                ("http://www.reddit.com:8080/r/a/?b=1", "https://old.reddit.com/r/a/?b=1"),
                ("https://user@evil.example//r/a/", "https://old.reddit.com/r/a/"),
                ("/r/a/", "https://old.reddit.com/r/a/"), ("", ""), (None, ""), ("https://[oops", "")):
            with self.subTest(given=given):
                self.assertEqual(force(given), expected)


if __name__ == "__main__":
    unittest.main()
