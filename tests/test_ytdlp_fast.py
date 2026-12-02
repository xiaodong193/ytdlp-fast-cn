"""
Unit tests for ytdlp-fast.

These cover the pure logic (name sanitisation, quality mapping, URL parsing,
proxy detection helpers, container selection, locking, config parsing).
Network-dependent behaviour is mocked out so the suite runs in CI without
a proxy or network access.
"""

import importlib.util
import os
import tempfile
import threading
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
    """
    画质档位必须表达「画质上限 + 容器 + 编码」，而不是写死 itag。

    写死 137 的后果：60fps 视频没有 137 这个 format，
    直接报 "Requested format is not available"。
    """

    def test_tiers_are_selectors_not_itags(self):
        for tier, fmt in yf.QUALITY_MAP.items():
            self.assertNotEqual(fmt, "137+140", f"{tier} must not hardcode itags")
            self.assertIn("height<=", fmt, f"{tier} must express a height cap")

    def test_all_tiers_pair_with_audio(self):
        for tier, fmt in yf.QUALITY_MAP.items():
            self.assertIn("+ba", fmt, f"{tier} must include the audio stream")

    def test_height_cap_matches_tier(self):
        for tier, cap in (("1080", "1080"), ("720", "720"), ("480", "480"),
                          ("360", "360"), ("240", "240")):
            self.assertIn(f"height<={cap}", yf.QUALITY_MAP[tier])

    def test_prefers_h264_mp4_for_compatibility(self):
        for tier, fmt in yf.QUALITY_MAP.items():
            self.assertIn("ext=mp4", fmt, f"{tier} must prefer mp4")
            self.assertIn("vcodec^=avc1", fmt, f"{tier} must prefer H.264")

    def test_has_fallback_chain(self):
        for tier, fmt in yf.QUALITY_MAP.items():
            self.assertIn("/", fmt, f"{tier} must have a fallback chain")

    def test_unknown_tier_falls_back_to_best(self):
        """未知档位不抛异常 —— 调用方用 .get(tier, QUALITY_MAP['best']) 兜底。"""
        self.assertEqual(yf.QUALITY_MAP.get("nonsense", yf.QUALITY_MAP["best"]),
                         yf.QUALITY_MAP["best"])


class TestNormalizeProxy(unittest.TestCase):
    """aria2 只认 HTTP 代理 —— socks5:// 必须转换，否则 aria2 直接报错。"""

    def test_http_unchanged(self):
        self.assertEqual(yf.normalize_proxy("http://127.0.0.1:7897"),
                         "http://127.0.0.1:7897")

    def test_socks5_converted_to_http(self):
        self.assertEqual(yf.normalize_proxy("socks5://127.0.0.1:10808"),
                         "http://127.0.0.1:10808")

    def test_socks5h_converted_to_http(self):
        self.assertEqual(yf.normalize_proxy("socks5h://127.0.0.1:10808"),
                         "http://127.0.0.1:10808")

    def test_bare_port_gets_host(self):
        self.assertEqual(yf.normalize_proxy("7897"), "http://127.0.0.1:7897")

    def test_host_port_gets_scheme(self):
        self.assertEqual(yf.normalize_proxy("127.0.0.1:7897"),
                         "http://127.0.0.1:7897")

    def test_none_passthrough(self):
        self.assertIsNone(yf.normalize_proxy(None))


class TestDefaultOutputDir(unittest.TestCase):
    def test_env_var_wins(self):
        with mock.patch.dict(os.environ, {"YTDLP_FAST_DIR": "/tmp/xyz"}):
            self.assertEqual(yf.default_output_dir(), "/tmp/xyz")

    def test_falls_back_to_writable_path(self):
        # 优先级：环境变量 → /var/minis（nanoMuse/PRoot 等沙箱）→ ~/Downloads。
        # 断言只验证「返回存在的目录或家目录」，不能假设 /var/minis 不存在 ——
        # 本工具的实测环境之一就是 Android PRoot，那里 /var/minis 是真实路径。
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(yf.os.path, "isdir", return_value=False):
            path = yf.default_output_dir()
            self.assertTrue(path)
            self.assertTrue(path.startswith(os.path.expanduser("~")))

    def test_var_minis_sandbox_when_present(self):
        # 沙箱（PRoot/nanoMuse）场景：/var/minis 存在时应优先于 ~/Downloads
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch.object(yf.os.path, "isdir",
                               side_effect=lambda p: p == "/var/minis"):
            self.assertEqual(yf.default_output_dir(), "/var/minis/attachments")


class TestListeningPorts(unittest.TestCase):
    def test_returns_set_of_ints(self):
        ports = yf.listening_ports()
        self.assertIsInstance(ports, set)
        for p in ports:
            self.assertIsInstance(p, int)

    def test_handles_missing_proc(self):
        """/proc 不存在时应退化到 lsof，而不是抛异常。"""
        with mock.patch("builtins.open", side_effect=OSError):
            with mock.patch.object(yf.subprocess, "run") as run:
                run.return_value = mock.Mock(returncode=0, stdout="")
                self.assertIsInstance(yf.listening_ports(), set)


class TestDetectProxy(unittest.TestCase):
    def test_returns_http_scheme(self):
        """aria2 only accepts HTTP proxies — socks5:// would break the download."""
        fake_ok = mock.Mock(returncode=0, stdout="")
        with mock.patch.object(yf.subprocess, "run", return_value=fake_ok):
            proxy = yf.detect_proxy(ports=["10808"])
        self.assertIsNotNone(proxy)
        self.assertTrue(proxy.startswith("http://"))

    def test_returns_none_when_all_fail(self):
        fake_fail = mock.Mock(returncode=7, stdout="")
        with mock.patch.object(yf.subprocess, "run", return_value=fake_fail):
            self.assertIsNone(yf.detect_proxy(ports=["10808", "10809"]))

    def test_survives_subprocess_exception(self):
        with mock.patch.object(yf.subprocess, "run", side_effect=OSError("boom")):
            self.assertIsNone(yf.detect_proxy(ports=["10808"]))

    def test_proxy_cache_is_stable(self):
        fake_ok = mock.Mock(returncode=0, stdout="")
        with mock.patch.object(yf.subprocess, "run", return_value=fake_ok):
            first = yf.cached_proxy()
            second = yf.cached_proxy()
        self.assertEqual(first, second)

    def test_includes_clash_verge_port(self):
        """Clash Verge 的 mixed-port 是 7897，端口表里必须有它。"""
        self.assertIn("7897", yf.DEFAULT_PROXY_PORTS)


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

    def test_passes_custom_headers(self):
        """会员/年龄限制视频缺 Referer/Cookie 就会 403。"""
        captured = {}

        def _run(cmd, **kwargs):
            captured["cmd"] = cmd
            with open(os.path.join(cmd[cmd.index("-d") + 1], cmd[cmd.index("-o") + 1]),
                      "wb") as f:
                f.truncate(10)
            return mock.Mock(returncode=0, stderr="", stdout="")

        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "v.part")
            with mock.patch.object(yf.subprocess, "run", _run):
                ok, _ = yf.aria2_download("http://x", dest, None, 16, 10,
                                          {"Referer": "https://ex.com"})
            self.assertTrue(ok)
        self.assertIn("--header=Referer: https://ex.com", captured["cmd"])

    def test_captures_stdout_errors(self):
        """aria2 把错误写在 stdout，stderr 常为空 —— 必须都收。"""
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "v.part")
            fake = mock.Mock(returncode=1, stdout="total length mismatch", stderr="")
            with mock.patch.object(yf.subprocess, "run", return_value=fake):
                ok, err = yf.aria2_download("http://x", dest, None, 16, None)
            self.assertFalse(ok)
            self.assertIn("total length mismatch", err)


class TestPickContainer(unittest.TestCase):
    """输出容器必须与实际选中的流匹配。"""

    def test_mp4_video_m4a_audio_is_mp4(self):
        self.assertEqual(
            yf.pick_container({"ext": "mp4"}, {"ext": "m4a", "acodec": "mp4a.40.2"}),
            "mp4")

    def test_mp4_video_webm_audio_falls_back_to_mkv(self):
        """mp4 容器装不下 Opus 音频，必须换 mkv。"""
        self.assertEqual(
            yf.pick_container({"ext": "mp4"}, {"ext": "webm", "acodec": "opus"}),
            "mkv")

    def test_webm_video_webm_audio(self):
        self.assertEqual(
            yf.pick_container({"ext": "webm"}, {"ext": "webm", "acodec": "opus"}),
            "webm")

    def test_audio_only_m4a(self):
        self.assertEqual(
            yf.pick_container(None, {"ext": "m4a", "acodec": "mp4a.40.2"}), "m4a")

    def test_audio_only_webm(self):
        self.assertEqual(
            yf.pick_container(None, {"ext": "webm", "acodec": "opus"}), "webm")

    def test_video_only(self):
        self.assertEqual(yf.pick_container({"ext": "mp4"}, None), "mp4")


class TestSelectedFormats(unittest.TestCase):
    """从 -J 输出里取回 yt-dlp 实际选中的格式。"""

    def test_merge_case(self):
        info = {
            "requested_formats": [
                {"url": "http://v", "ext": "mp4", "vcodec": "avc1.640028",
                 "acodec": "none", "format_id": "137", "height": 1080, "fps": 30},
                {"url": "http://a", "ext": "m4a", "vcodec": "none",
                 "acodec": "mp4a.40.2", "format_id": "140"},
            ],
        }
        got = yf.selected_formats(info)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["format_id"], "137")
        self.assertEqual(got[1]["ext"], "m4a")

    def test_single_format_via_requested_downloads(self):
        info = {
            "requested_downloads": [
                {"format_id": "18", "ext": "mp4", "vcodec": "avc1.42001E",
                 "acodec": "mp4a.40.2", "height": 360},
            ],
            "formats": [
                {"format_id": "18", "url": "http://single"},
            ],
        }
        got = yf.selected_formats(info)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["url"], "http://single")

    def test_single_format_top_level_url(self):
        info = {"url": "http://top", "ext": "mp4", "vcodec": "avc1",
                "acodec": "none", "format_id": "137"}
        got = yf.selected_formats(info)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["url"], "http://top")

    def test_empty_when_nothing_selected(self):
        self.assertEqual(yf.selected_formats({}), [])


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

    def test_embeds_metadata_when_given(self):
        captured = {}

        def _run(cmd, **kwargs):
            captured["cmd"] = cmd
            return mock.Mock(returncode=0)

        with mock.patch.object(yf, "run", _run):
            yf.remux("v.mp4", "a.m4a", "out.mp4", metadata={"title": "T"})
        self.assertIn("-metadata", captured["cmd"])
        self.assertIn("title=T", captured["cmd"])

    def test_embeds_thumbnail_when_given(self):
        captured = {}

        def _run(cmd, **kwargs):
            captured["cmd"] = cmd
            return mock.Mock(returncode=0)

        with mock.patch.object(yf, "run", _run):
            yf.remux("v.mp4", "a.m4a", "out.mp4", thumbnail="t.jpg")
        self.assertIn("-i", captured["cmd"])
        self.assertIn("t.jpg", captured["cmd"])
        self.assertIn("attached_pic", captured["cmd"])


class TestTargetLock(unittest.TestCase):
    """并发/多实例写同一个目标时必须互斥。"""

    def test_acquire_and_release(self):
        with tempfile.TemporaryDirectory() as d:
            lock = yf.TargetLock(os.path.join(d, "x"))
            self.assertTrue(lock.acquire())
            lock.release()

    def test_second_lock_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "x")
            first = yf.TargetLock(target)
            self.assertTrue(first.acquire())
            second = yf.TargetLock(target)
            self.assertFalse(second.acquire())
            first.release()

    def test_lock_released_on_exit(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "x")
            with yf.TargetLock(target):
                pass
            again = yf.TargetLock(target)
            self.assertTrue(again.acquire())
            again.release()

    def test_lock_file_is_not_unlinked(self):
        """
        锁文件不能被删掉。

        删掉的话，仍持有旧 fd 的进程锁的是已被 unlink 的 inode，
        新进程锁一个新 inode —— 两者互不可见，互斥失效。
        """
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "x")
            lock = yf.TargetLock(target)
            self.assertTrue(lock.acquire())
            lock.release()
            self.assertTrue(os.path.exists(target + ".lock"),
                            "lock file must survive release")


class TestDownloadUsesProxy(unittest.TestCase):
    """
    回归测试：下载阶段必须走代理，即使元信息是直连拿到的。

    googlevideo 的域名同样被 DNS 污染 —— 元信息直连成功不代表媒体直链
    直连能拿到。之前这里的代理是 None，aria2 会一直挂到超时。
    """

    def _args(self, **kw):
        ap = yf.build_parser()
        args = ap.parse_args(["http://x", "-d", "/tmp"])
        args.headers = {}
        args.ytdlp_arg = []
        for k, v in kw.items():
            setattr(args, k, v)
        return args

    def test_download_phase_falls_back_to_detected_proxy(self):
        args = self._args(audio_only=False)
        info = {
            "title": "T",
            "duration": 10,
            "thumbnail": None,
            "requested_formats": [
                {"url": "http://v", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "format_id": "137"},
                {"url": "http://a", "ext": "m4a", "vcodec": "none",
                 "acodec": "mp4a.40.2", "format_id": "140"},
            ],
        }
        seen = {}

        def fake_get_info(url, proxy=None, fmt=None, extra=None):
            return info

        def fake_aria2(url, dest, proxy=None, connections=16,
                      expect_size=None, headers=None):
            seen.setdefault("proxies", []).append(proxy)
            return True, None

        def fake_remux(video, audio, out, metadata=None, thumbnail=None):
            with open(out, "wb") as f:
                f.write(b"x" * 100)
            return out

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(yf, "get_info", side_effect=fake_get_info), \
                mock.patch.object(yf, "aria2_download", side_effect=fake_aria2), \
                mock.patch.object(yf, "remote_size", return_value=100), \
                mock.patch.object(yf, "cached_proxy",
                                  return_value="http://127.0.0.1:7897"), \
                mock.patch.object(yf, "remux", side_effect=fake_remux), \
                mock.patch.object(yf, "probe_duration", return_value=10.0), \
                mock.patch.object(yf, "safe_name", return_value="out"):
            args.dir = d
            yf.download_media("http://x", args, None)

        self.assertTrue(seen.get("proxies"), "aria2 was never called")
        for p in seen["proxies"]:
            self.assertEqual(p, "http://127.0.0.1:7897",
                             "download must use the proxy, not None")

    def test_explicit_proxy_is_used(self):
        args = self._args()
        info = {
            "title": "T", "duration": 10, "thumbnail": None,
            "requested_formats": [
                {"url": "http://v", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "format_id": "137"},
            ],
        }
        seen = {}

        def fake_aria2(url, dest, proxy=None, connections=16,
                      expect_size=None, headers=None):
            seen["proxy"] = proxy
            return True, None

        def fake_remux_single(src, out, metadata=None, thumbnail=None):
            with open(out, "wb") as f:
                f.write(b"x" * 100)
            return out

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(yf, "get_info", return_value=info), \
                mock.patch.object(yf, "aria2_download", side_effect=fake_aria2), \
                mock.patch.object(yf, "remote_size", return_value=100), \
                mock.patch.object(yf, "remux_single", side_effect=fake_remux_single), \
                mock.patch.object(yf, "probe_duration", return_value=10.0), \
                mock.patch.object(yf, "safe_name", return_value="out"):
            args.dir = d
            yf.download_media("http://x", args, "http://127.0.0.1:10808")

        self.assertEqual(seen.get("proxy"), "http://127.0.0.1:10808")

    def test_egress_pinning_resolution_uses_download_proxy(self):
        """
        取直链的出口必须与下载的出口一致。

        googlevideo 直链里嵌了解析时的出口 IP（ip=...）。
        若直链用 A 出口解析、下载走 B 出口，IP 对不上就是 403。
        所以解析 get_info 也必须用 dl_proxy，不能用另一个代理。
        """
        args = self._args()
        info = {
            "title": "T", "duration": 10, "thumbnail": None,
            "requested_formats": [
                {"url": "http://v", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "format_id": "137"},
            ],
        }
        resolve_proxy = {}

        def fake_get_info(url, proxy=None, fmt=None, extra=None):
            resolve_proxy["value"] = proxy
            return info

        def fake_remux_single(src, out, metadata=None, thumbnail=None):
            with open(out, "wb") as f:
                f.write(b"x" * 100)
            return out

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(yf, "get_info", side_effect=fake_get_info), \
                mock.patch.object(yf, "aria2_download", return_value=(True, None)), \
                mock.patch.object(yf, "remote_size", return_value=100), \
                mock.patch.object(yf, "remux_single", side_effect=fake_remux_single), \
                mock.patch.object(yf, "probe_duration", return_value=10.0), \
                mock.patch.object(yf, "safe_name", return_value="out"), \
                mock.patch.object(yf, "cached_proxy",
                                  return_value="http://127.0.0.1:7897"):
            args.dir = d
            # 传入 proxy=None：元信息阶段是「直连优先」的结果
            yf.download_media("http://x", args, None)

        self.assertEqual(resolve_proxy.get("value"), "http://127.0.0.1:7897",
                         "format resolution must use the SAME proxy as the download")


class TestArchive(unittest.TestCase):
    """下载归档：格式与 yt-dlp 的 --download-archive 一致，可共用同一文件。"""

    def test_load_archive_reads_ids(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("youtube Vh4O04Bpovw\n")
            f.write("# a comment\n")
            f.write("youtube 5TIp7oVKHq8\n")
            path = f.name
        try:
            ids = yf.load_archive(path)
        finally:
            os.unlink(path)
        self.assertIn("Vh4O04Bpovw", ids)
        self.assertIn("5TIp7oVKHq8", ids)
        self.assertEqual(len(ids), 2)

    def test_load_archive_missing_file(self):
        self.assertEqual(yf.load_archive("/nonexistent/a.txt"), set())

    def test_append_archive_creates_and_appends(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "archive.txt")
            yf.append_archive(path, "youtube", "AAA")
            yf.append_archive(path, "youtube", "BBB")
            with open(path, encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
        self.assertEqual(lines, ["youtube AAA", "youtube BBB"])

    def test_append_archive_none_is_noop(self):
        yf.append_archive(None, "youtube", "AAA")   # 不应抛异常


class TestPlayerClient(unittest.TestCase):
    """--player-client 是 --extractor-args 的便捷写法。"""

    def test_player_client_becomes_extractor_args(self):
        ap = yf.build_parser()
        args = ap.parse_args(["http://x", "--player-client", "visionos"])
        self.assertEqual(args.player_client, "visionos")

    def test_default_is_none(self):
        ap = yf.build_parser()
        args = ap.parse_args(["http://x"])
        self.assertIsNone(args.player_client)


class TestConfigArgs(unittest.TestCase):
    def test_reads_options_and_skips_comments(self):
        with tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False) as f:
            f.write("# a comment\n")
            f.write("--quality 720\n")
            f.write("--proxy http://127.0.0.1:7897\n")
            path = f.name
        try:
            argv = yf.load_config_args(path)
        finally:
            os.unlink(path)
        self.assertEqual(argv, ["--quality", "720",
                                "--proxy", "http://127.0.0.1:7897"])

    def test_missing_file_is_not_fatal(self):
        self.assertEqual(yf.load_config_args("/nonexistent/x.conf"), [])

    def test_scan_config_path(self):
        self.assertEqual(yf.scan_config_path(["--config", "/tmp/a.conf"]), "/tmp/a.conf")
        self.assertEqual(yf.scan_config_path(["--config=/tmp/b.conf"]), "/tmp/b.conf")
        self.assertIsNone(yf.scan_config_path(["--quality", "720"]))


class TestParseHeaders(unittest.TestCase):
    def test_parses_name_value(self):
        self.assertEqual(yf.parse_headers(["Referer: https://ex.com"]),
                         {"Referer": "https://ex.com"})

    def test_ignores_malformed(self):
        self.assertEqual(yf.parse_headers(["nocolon"]), {})

    def test_multiple_headers(self):
        got = yf.parse_headers(["A: 1", "B: 2"])
        self.assertEqual(got, {"A": "1", "B": "2"})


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


class TestBotCheckDetection(unittest.TestCase):
    def test_matches_straight_apostrophe(self):
        self.assertTrue(yf.is_bot_check(
            "ERROR: [youtube] abc: Sign in to confirm you're not a bot"))

    def test_matches_curly_apostrophe(self):
        # yt-dlp 实际输出的是弯引号（U+2019）
        self.assertTrue(yf.is_bot_check(
            "命令失败 (1): ERROR: [youtube] abc: "
            "Sign in to confirm you\u2019re not a bot"))

    def test_matches_generic_sign_in(self):
        self.assertTrue(yf.is_bot_check("Sign in to confirm"))

    def test_rejects_other_errors(self):
        self.assertFalse(yf.is_bot_check("ERROR: Requested format is not available"))
        self.assertFalse(yf.is_bot_check(""))
        self.assertFalse(yf.is_bot_check(None))


class TestRunWithBotcheckRetry(unittest.TestCase):
    BOT_MSG = ("命令失败 (1): ERROR: [youtube] abc: "
               "Sign in to confirm you\u2019re not a bot")

    def test_non_bot_error_passes_through(self):
        err = RuntimeError("ERROR: Requested format is not available")
        with mock.patch.object(yf, "run", side_effect=err), \
             mock.patch.object(yf.time, "sleep") as sleeper:
            with self.assertRaises(RuntimeError) as cm:
                yf.run_with_botcheck_retry(["cmd"], 60)
            self.assertNotIsInstance(cm.exception, yf.BotCheckError)
            sleeper.assert_not_called()

    def test_bot_check_exhausted_raises_bot_check_error(self):
        with mock.patch.object(yf, "run",
                               side_effect=RuntimeError(self.BOT_MSG)), \
             mock.patch.object(yf.time, "sleep") as sleeper:
            with self.assertRaises(yf.BotCheckError):
                yf.run_with_botcheck_retry(["cmd"], 60)
            # 30 + 60 + 120 = 3 次退避
            self.assertEqual(sleeper.call_count, len(yf.BOT_CHECK_BACKOFF))

    def test_bot_check_recovers_within_retries(self):
        effects = [RuntimeError(self.BOT_MSG), RuntimeError(self.BOT_MSG), "ok"]
        with mock.patch.object(yf, "run", side_effect=effects), \
             mock.patch.object(yf.time, "sleep") as sleeper:
            out = yf.run_with_botcheck_retry(["cmd"], 60)
            self.assertEqual(out, "ok")
            self.assertEqual(sleeper.call_count, 2)
            # 指数退避：第一次 30s，第二次 60s
            sleeper.assert_any_call(30)
            sleeper.assert_any_call(60)

    def test_error_message_truncated(self):
        with mock.patch.object(yf, "run",
                               side_effect=RuntimeError(self.BOT_MSG * 10)), \
             mock.patch.object(yf.time, "sleep"):
            with self.assertRaises(yf.BotCheckError) as cm:
                yf.run_with_botcheck_retry(["cmd"], 60, retries=0)
            self.assertLess(len(str(cm.exception)), 220)


class TestRateGuard(unittest.TestCase):
    def test_hit_sets_cooldown_and_escalates(self):
        g = yf.RateGuard()
        g.hit()
        self.assertEqual(g.penalty, 30)
        self.assertGreater(g.cooldown_until, yf.time.time())
        g.hit()
        self.assertEqual(g.penalty, 60)
        g.hit()
        self.assertEqual(g.penalty, 120)

    def test_penalty_capped_at_600(self):
        g = yf.RateGuard()
        for _ in range(10):
            g.hit()
        self.assertEqual(g.penalty, 600)

    def test_relax_decays_penalty(self):
        g = yf.RateGuard()
        for _ in range(3):
            g.hit()          # 30 → 60 → 120
        g.relax()
        self.assertEqual(g.penalty, 30)   # 120 // 4
        g.relax()
        self.assertEqual(g.penalty, 7)    # 30 // 4
        g.relax()
        self.assertEqual(g.penalty, 1)
        g.relax()
        self.assertEqual(g.penalty, 0)

    def test_wait_sleeps_only_during_cooldown(self):
        g = yf.RateGuard()
        with mock.patch.object(yf.time, "sleep") as sleeper:
            g.wait()
            sleeper.assert_not_called()          # 无冷却 → 不等待
            g.cooldown_until = yf.time.time() + 42
            g.wait()
            sleeper.assert_called_once()
            waited = sleeper.call_args[0][0]
            self.assertGreater(waited, 30)
            self.assertLessEqual(waited, 42)

    def test_concurrent_hits_are_thread_safe(self):
        g = yf.RateGuard()
        threads = [threading.Thread(target=g.hit) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # 5 次连续 hit：30→60→120→240→480，无丢失
        self.assertEqual(g.penalty, 480)


class TestReturnCodes(unittest.TestCase):
    def test_codes_are_stable(self):
        # 返回码是对外契约：0 成功 / 1 失败 / 2 风控 / 99 跳过
        self.assertEqual(yf.RC_OK, 0)
        self.assertEqual(yf.RC_FAIL, 1)
        self.assertEqual(yf.RC_BLOCKED, 2)
        self.assertEqual(yf.RC_SKIP, 99)

    def test_bot_check_error_is_net_error(self):
        # BotCheckError 必须被现有 except NET_ERRORS 捕获
        self.assertTrue(issubclass(yf.BotCheckError, yf.NET_ERRORS))


if __name__ == "__main__":
    unittest.main()
