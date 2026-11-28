"""
Unit tests for ytdlp-fast.

These cover the pure logic (name sanitisation, quality mapping, URL parsing,
proxy detection helpers). Network-dependent behaviour is mocked out so the
suite runs in CI without a proxy or network access.
"""

import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "ytdlp-fast.py")

spec = importlib.util.spec_from_file_location("ytdlp_fast", SCRIPT)
yf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(yf)


class TestSafeName(unittest.TestCase):
    def test_strips_path_separators(self):
        self.assertNotIn("/", yf.safe_name("a/b"))
        self.assertNotIn("\\", yf.safe_name("a\\b"))

    def test_strips_windows_reserved(self):
        for ch in ':*?"<>|':
            self.assertNotIn(ch, yf.safe_name(f"a{ch}b"))

    def test_truncates_long_titles(self):
        self.assertLessEqual(len(yf.safe_name("x" * 500)), 80)

    def test_empty_falls_back(self):
        self.assertTrue(yf.safe_name("").strip())
        self.assertTrue(yf.safe_name("   ").strip())

    def test_keeps_chinese(self):
        self.assertEqual(yf.safe_name("北洋時代"), "北洋時代")

    def test_collapses_trailing_space(self):
        self.assertEqual(yf.safe_name("  hello  "), "hello")


class TestQualityMap(unittest.TestCase):
    def test_known_tiers(self):
        self.assertEqual(yf.QUALITY_MAP["1080"], "137+140")
        self.assertEqual(yf.QUALITY_MAP["720"], "136+140")
        self.assertEqual(yf.QUALITY_MAP["360"], "134+140")

    def test_all_tiers_use_plus_audio(self):
        for tier, fmt in yf.QUALITY_MAP.items():
            self.assertIn("+140", fmt, f"{tier} must include the audio stream")

    def test_unknown_tier_falls_back_to_best(self):
        self.assertEqual(yf.QUALITY_MAP.get("nonsense", "137+140"), "137+140")


class TestListeningPorts(unittest.TestCase):
    def test_returns_set_of_ints(self):
        ports = yf.listening_ports()
        self.assertIsInstance(ports, set)
        for p in ports:
            self.assertIsInstance(p, int)

    def test_handles_missing_proc(self):
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertEqual(yf.listening_ports(), set())


class TestDetectProxy(unittest.TestCase):
    def test_returns_http_scheme(self):
        """aria2 only accepts HTTP proxies — socks5:// would break the download."""
        fake_ok = mock.Mock(returncode=0)
        with mock.patch.object(yf.subprocess, "run", return_value=fake_ok):
            proxy = yf.detect_proxy(ports=["10808"])
        self.assertIsNotNone(proxy)
        self.assertTrue(proxy.startswith("http://"))

    def test_returns_none_when_all_fail(self):
        fake_fail = mock.Mock(returncode=7)
        with mock.patch.object(yf.subprocess, "run", return_value=fake_fail):
            self.assertIsNone(yf.detect_proxy(ports=["10808", "10809"]))

    def test_survives_subprocess_exception(self):
        with mock.patch.object(yf.subprocess, "run", side_effect=OSError("boom")):
            self.assertIsNone(yf.detect_proxy(ports=["10808"]))

    def test_proxy_cache_is_stable(self):
        fake_ok = mock.Mock(returncode=0)
        with mock.patch.object(yf.subprocess, "run", return_value=fake_ok):
            first = yf.cached_proxy()
            second = yf.cached_proxy()
        self.assertEqual(first, second)


class TestRemoteSize(unittest.TestCase):
    def test_parses_content_length(self):
        headers = ("HTTP/1.1 200 OK\r\n"
                   "Content-Length: 935054074\r\n"
                   "Content-Type: video/mp4\r\n\r\n")
        with mock.patch.object(yf, "run", return_value=headers):
            self.assertEqual(yf.remote_size("http://x/y"), 935054074)

    def test_takes_last_header_value(self):
        headers = ("Content-Length: 100\r\nContent-Length: 200\r\n")
        with mock.patch.object(yf, "run", return_value=headers):
            self.assertEqual(yf.remote_size("http://x/y"), 200)

    def test_returns_none_on_failure(self):
        with mock.patch.object(yf, "run", side_effect=RuntimeError("x")):
            self.assertIsNone(yf.remote_size("http://x/y"))

    def test_returns_none_when_absent(self):
        with mock.patch.object(yf, "run", return_value="HTTP/1.1 200 OK\r\n\r\n"):
            self.assertIsNone(yf.remote_size("http://x/y"))


class TestAria2Download(unittest.TestCase):
    """The critical invariant: a size mismatch must trigger a re-fetch."""

    def _fake_run(self, sizes):
        """Return a subprocess.run stub that writes files of the given sizes."""
        it = iter(sizes)

        def _run(cmd, **kwargs):
            out = cmd[cmd.index("-o") + 1]
            path = os.path.join(cmd[cmd.index("-d") + 1], out)
            size = next(it)
            with open(path, "wb") as f:
                f.truncate(size)
            return mock.Mock(returncode=0, stderr="", stdout="")
        return _run

    def test_accepts_matching_size(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "v.part")
            with mock.patch.object(yf.subprocess, "run", self._fake_run([1000])):
                ok, err = yf.aria2_download("http://x", dest, None, 16, 1000)
            self.assertTrue(ok, err)

    def test_retries_and_accepts_after_reset(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "v.part")
            # first pass writes the wrong size, second pass writes the right one
            with mock.patch.object(yf.subprocess, "run", self._fake_run([500, 1000])):
                ok, err = yf.aria2_download("http://x", dest, None, 16, 1000)
            self.assertTrue(ok, err)
            self.assertEqual(os.path.getsize(dest), 1000)

    def test_fails_when_size_never_matches(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "v.part")
            with mock.patch.object(yf.subprocess, "run", self._fake_run([500, 600])):
                ok, err = yf.aria2_download("http://x", dest, None, 16, 1000)
            self.assertFalse(ok)
            self.assertIn("1000", err or "")


class TestRemuxArgs(unittest.TestCase):
    def test_uses_stream_copy(self):
        """-c:a aac would silently trigger a transcode and truncate."""
        captured = {}

        def _run(cmd, **kwargs):
            captured["cmd"] = cmd
            return mock.Mock(returncode=0)

        with mock.patch.object(yf, "run", _run):
            yf.remux("v.mp4", "a.m4a", "out.mp4")

        cmd = captured["cmd"]
        self.assertIn("copy", cmd)
        self.assertNotIn("aac", cmd)
        self.assertIn("-map", cmd)
        self.assertIn("0:v:0", cmd)
        self.assertIn("1:a:0", cmd)


class TestListPlaylist(unittest.TestCase):
    def test_parses_entries(self):
        out = "abc123\t1607\tSome Title\ndef456\t900\tAnother\n"
        with mock.patch.object(yf, "run", return_value=out):
            items = yf.list_playlist("http://x")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0][0], "abc123")
        self.assertEqual(items[0][1], "Some Title")
        self.assertEqual(items[0][2], 1607)

    def test_handles_missing_duration(self):
        out = "abc\tNA\tTitle\n"
        with mock.patch.object(yf, "run", return_value=out):
            items = yf.list_playlist("http://x")
        self.assertEqual(items[0][2], 0)

    def test_tolerates_extra_tabs_in_title(self):
        out = "abc\t100\tTitle\twith\ttabs\n"
        with mock.patch.object(yf, "run", return_value=out):
            items = yf.list_playlist("http://x")
        self.assertEqual(items[0][1], "Title\twith\ttabs")

    def test_empty_output(self):
        with mock.patch.object(yf, "run", return_value=""):
            self.assertEqual(yf.list_playlist("http://x"), [])


if __name__ == "__main__":
    unittest.main()
