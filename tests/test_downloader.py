from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import ROOT, SilentLog, make_config  # noqa: F401
from app import downloader
from app.downloader import Downloader, Outcome, _Job


def make_job(url: str = "https://example.com/video", platform: str = "other") -> _Job:
    return _Job(
        url=url,
        platform=platform,
        cancel=None,
        progress=lambda _event: None,
        status=lambda _text: None,
    )


class DownloaderTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="udl_dl_test_")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def make_dl(self, **overrides):
        cfg = make_config(self.tmp, **overrides)
        log = SilentLog()
        return Downloader(cfg, log), cfg, log


class BuildOptsTests(DownloaderTestBase):
    def test_default_options(self):
        dl, cfg, _log = self.make_dl(
            browser_for_cookies="firefox", speed_limit="1M", segments_concurrent=5
        )
        opts = dl._build_opts(make_job())

        self.assertEqual(opts["paths"]["home"], str(cfg.output_path))
        self.assertEqual(opts["outtmpl"], "%(title).90B [%(id)s].%(ext)s")
        self.assertTrue(opts["windowsfilenames"])
        self.assertEqual(opts["trim_file_name"], 160)
        self.assertTrue(opts["noplaylist"])
        self.assertEqual(opts["playlistend"], 25)
        self.assertTrue(opts["quiet"])
        self.assertFalse(opts["no_warnings"])
        self.assertTrue(opts["noprogress"])
        self.assertEqual(opts["retries"], cfg.retry_attempts)
        self.assertGreaterEqual(opts["fragment_retries"], 3)
        self.assertEqual(opts["concurrent_fragment_downloads"], 5)
        self.assertEqual(opts["socket_timeout"], 30)
        self.assertTrue(opts["continuedl"])
        self.assertTrue(opts["overwrites"])
        self.assertEqual(opts["merge_output_format"], "mp4/mkv")
        self.assertEqual(opts["format_sort"], ["res:720", "proto", "vcodec:h264", "acodec:aac"])
        self.assertEqual(opts["ratelimit"], 1024 * 1024)
        self.assertFalse(opts["ignoreerrors"])
        self.assertTrue(opts["geo_bypass"])
        self.assertTrue(opts["no_color"])
        self.assertFalse(opts["nocheckcertificate"])
        self.assertEqual(opts["cookiesfrombrowser"], ("firefox",))
        self.assertNotIn("cookiefile", opts)
        if dl.ffmpeg:
            self.assertEqual(opts["format"], "bv*+ba/b")
            self.assertEqual(opts["ffmpeg_location"], dl.ffmpeg)
        else:
            self.assertEqual(opts["format"], "b[height<=720]/b")
        if downloader.IMPERSONATE_AVAILABLE and downloader.ImpersonateTarget:
            self.assertIn("impersonate", opts)
        else:
            self.assertNotIn("impersonate", opts)

    def test_noplaylist_switches_with_allow_playlist(self):
        dl, _cfg, _log = self.make_dl()
        self.assertFalse(dl._build_opts(make_job(), allow_playlist=True)["noplaylist"])

    def test_cookies_file_wins_over_browser(self):
        cookie_file = self.tmp / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        dl, _cfg, _log = self.make_dl(
            browser_for_cookies="firefox", cookies_file=str(cookie_file)
        )
        opts = dl._build_opts(make_job())
        self.assertEqual(opts["cookiefile"], str(cookie_file))
        self.assertNotIn("cookiesfrombrowser", opts)

    def test_missing_cookies_file_falls_back_to_browser(self):
        dl, _cfg, _log = self.make_dl(
            browser_for_cookies="firefox",
            cookies_file=str(self.tmp / "does-not-exist.txt"),
        )
        opts = dl._build_opts(make_job())
        self.assertNotIn("cookiefile", opts)
        self.assertEqual(opts["cookiesfrombrowser"], ("firefox",))

    def test_cookies_file_only(self):
        cookie_file = self.tmp / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        dl, _cfg, _log = self.make_dl(cookies_file=str(cookie_file))
        opts = dl._build_opts(make_job())
        self.assertEqual(opts["cookiefile"], str(cookie_file))
        self.assertNotIn("cookiesfrombrowser", opts)
        self.assertNotIn("impersonate", opts)

    def test_use_cookies_false_disables_both(self):
        cookie_file = self.tmp / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        dl, _cfg, _log = self.make_dl(
            browser_for_cookies="firefox", cookies_file=str(cookie_file)
        )
        opts = dl._build_opts(make_job(), use_cookies=False, use_impersonate=False)
        self.assertNotIn("cookiefile", opts)
        self.assertNotIn("cookiesfrombrowser", opts)
        self.assertNotIn("impersonate", opts)

    def test_overrides_and_no_h264_preference(self):
        dl, _cfg, _log = self.make_dl(prefer_h264=False, default_quality=480)
        opts = dl._build_opts(
            make_job(),
            format_override="137+140",
            allow_playlist=True,
            extra_headers={"Referer": "https://example.com/"},
            extractor_args={"youtube": {"player_client": ["web_safari"]}},
            outtmpl="%(id)s.%(ext)s",
            use_impersonate=False,
        )
        self.assertEqual(opts["format"], "137+140")
        self.assertTrue(opts["noplaylist"] is False)
        self.assertEqual(opts["http_headers"], {"Referer": "https://example.com/"})
        self.assertEqual(
            opts["extractor_args"], {"youtube": {"player_client": ["web_safari"]}}
        )
        self.assertEqual(opts["outtmpl"], "%(id)s.%(ext)s")
        self.assertEqual(opts["format_sort"], ["res:480", "proto"])
        self.assertNotIn("impersonate", opts)

    def test_format_without_ffmpeg_caps_height(self):
        dl, cfg, _log = self.make_dl(default_quality=480)
        dl.ffmpeg = None
        self.assertEqual(dl._format(720), "b[height<=720]/b")
        self.assertEqual(dl._format(), "b[height<=480]/b")
        if cfg.output_path.exists():
            dl.ffmpeg = "ffmpeg"
            self.assertEqual(dl._format(720), "bv*+ba/b")


class SelectorTests(DownloaderTestBase):
    def test_prefers_capped_h264_and_m4a_audio(self):
        dl, _cfg, _log = self.make_dl()
        info = {
            "formats": [
                {"format_id": "v1080", "ext": "mp4", "vcodec": "avc1.640028",
                 "acodec": "none", "width": 1920, "height": 1080, "tbr": 4000},
                {"format_id": "v720", "ext": "mp4", "vcodec": "avc1.4d401f",
                 "acodec": "none", "width": 1280, "height": 720, "tbr": 2000},
                {"format_id": "v720vp9", "ext": "webm", "vcodec": "vp9",
                 "acodec": "none", "width": 1280, "height": 720, "tbr": 2500},
                {"format_id": "a_m4a", "ext": "m4a", "vcodec": "none",
                 "acodec": "mp4a.40.2", "abr": 128},
                {"format_id": "a_opus", "ext": "webm", "vcodec": "none",
                 "acodec": "opus", "abr": 160},
                {"format_id": "story", "ext": "mhtml", "vcodec": "none", "acodec": "none"},
                {"format_id": "board", "ext": "mhtml", "format_note": "storyboard",
                 "vcodec": "none", "acodec": "none"},
            ]
        }
        self.assertEqual(dl._selector_for(info, 720), ("v720+a_m4a", 720))
        self.assertEqual(dl._selector_for(info, 1080), ("v1080+a_m4a", 1080))

    def test_vertical_video_counts_by_short_side(self):
        dl, _cfg, _log = self.make_dl()
        info = {
            "formats": [
                {"format_id": "v360", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "width": 360, "height": 640, "tbr": 500},
                {"format_id": "v720v", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "width": 720, "height": 1280, "tbr": 1500},
                {"format_id": "v1080v", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "width": 1080, "height": 1920, "tbr": 3000},
                {"format_id": "a_opus", "ext": "webm", "vcodec": "none",
                 "acodec": "opus", "abr": 160},
                {"format_id": "a_m4a", "ext": "m4a", "vcodec": "none",
                 "acodec": "mp4a.40.2", "abr": 96},
            ]
        }
        self.assertEqual(dl._selector_for(info, 720), ("v720v+a_m4a", 720))
        self.assertEqual(dl._selector_for(info, 360), ("v360+a_m4a", 360))
        # Nothing at/below 240p: use the smallest stream, not the 1080p one.
        self.assertEqual(dl._selector_for(info, 240), ("v360+a_m4a", 360))

    def test_progressive_format_is_used_without_audio_merge(self):
        dl, _cfg, _log = self.make_dl()
        info = {
            "formats": [
                {"format_id": "p720", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "mp4a", "width": 1280, "height": 720, "tbr": 1000},
                {"format_id": "a_m4a", "ext": "m4a", "vcodec": "none",
                 "acodec": "mp4a.40.2", "abr": 128},
            ]
        }
        self.assertEqual(dl._selector_for(info, 720), ("p720", 720))

    def test_video_only_without_audio_formats(self):
        dl, _cfg, _log = self.make_dl()
        info = {
            "formats": [
                {"format_id": "v720", "ext": "mp4", "vcodec": "avc1",
                 "acodec": "none", "width": 1280, "height": 720}
            ]
        }
        self.assertEqual(dl._selector_for(info, 720), ("v720", 720))

    def test_no_video_returns_empty(self):
        dl, _cfg, _log = self.make_dl()
        audio_only = {
            "formats": [
                {"format_id": "a1", "ext": "m4a", "vcodec": "none", "acodec": "mp4a"}
            ]
        }
        self.assertEqual(dl._selector_for(audio_only, 720), ("", 0))
        self.assertEqual(dl._selector_for({}, 720), ("", 0))
        self.assertEqual(dl._selector_for({"formats": []}, 720), ("", 0))


class ErrorMessageTests(unittest.TestCase):
    def test_friendly_errors(self):
        cases = {
            "ERROR: Sign in to confirm your age": "age-restricted",
            "ERROR: Private video. Sign in if you've been granted access": "private",
            "ERROR: Video unavailable": "unavailable",
            "ERROR: Requested format is not available": "no stream at the selected quality",
            "ERROR: 'NoneType' object is not subscriptable": "embedded video player",
            "Sign in to confirm you're not a bot": "bot check",
            "ERROR: Failed to decrypt with DPAPI": "cookies could not be decrypted",
            "ERROR: Could not copy cookies from browser": "Could not read cookies",
            "ERROR: HTTP Error 403: Forbidden": "HTTP 403",
            "ERROR: HTTP Error 404: Not Found": "HTTP 404",
            "ERROR: Unsupported URL: https://hentaimama.io/episodes/x/": "video player could not be found",
            "Read timed out": "timed out",
            "Connection reset by peer": "Network error",
            "ERROR: ffmpeg not found": "ffmpeg is missing",
            "ERROR: [instagram:story] You need to log in to access this content": "logged-in session",
            "ERROR: Something strange": "Something strange",
            "": "Download failed",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertIn(expected, Downloader._friendly_error(raw))

    def test_fatal_errors(self):
        for message in (
            "ERROR: Video unavailable",
            "Private video",
            "This video is members-only",
            "Removed by the uploader",
            "HTTP Error 404: Not Found",
            "Sign in to confirm your age",
        ):
            with self.subTest(message=message):
                self.assertTrue(Downloader._is_fatal_error(message))
        for message in (
            "",
            "HTTP Error 403: Forbidden",
            "You need to log in to access this content",
            "Read timed out",
            "Requested format is not available",
        ):
            with self.subTest(message=message):
                self.assertFalse(Downloader._is_fatal_error(message))


class HelperTests(DownloaderTestBase):
    def test_tidy_name(self):
        dl, _cfg, _log = self.make_dl()
        same = self.tmp / "abc [abc].mp4"
        same.write_bytes(b"x")
        cleaned = dl._tidy_name(same)
        self.assertEqual(cleaned.name, "abc.mp4")
        self.assertTrue(cleaned.exists())
        self.assertFalse(same.exists())

        normal = self.tmp / "Title [id].mp4"
        normal.write_bytes(b"x")
        self.assertEqual(dl._tidy_name(normal), normal)
        self.assertTrue(normal.exists())

        original = self.tmp / "x [x].mp4"
        existing = self.tmp / "x.mp4"
        original.write_bytes(b"a")
        existing.write_bytes(b"b")
        self.assertEqual(dl._tidy_name(original), original)
        self.assertTrue(original.exists())

    def test_extract_media_definitions(self):
        html = (
            '<script>var flashvars = {"mediaDefinitions": ['
            '{"quality":"720","videoUrl":"https://cdn.example.com/a.mp4"},'
            '{"quality":1080,"videoUrl":"https://cdn.example.com/b.mp4"},'
            '{"foo":"bar"},'
            '{"quality":"480","videoUrl":""}'
            "]};</script>"
        )
        items = Downloader._extract_media_definitions(html)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["quality"], "720")
        self.assertEqual(Downloader._extract_media_definitions("<html></html>"), [])
        self.assertEqual(Downloader._extract_media_definitions("mediaDefinitions [broken"), [])

    def test_page_title(self):
        self.assertEqual(
            Downloader._page_title("<title>My Video - Pornhub.com</title>"), "My Video"
        )
        self.assertEqual(
            Downloader._page_title("<title>Site Name | Nice Clip</title>"), "Site Name"
        )
        self.assertEqual(Downloader._page_title("<html></html>"), "")

    def test_find_embed_urls(self):
        html = """
        <iframe src="https://ads.example.com/banner"></iframe>
        <iframe data-src="/embed/abc" src="about:blank"></iframe>
        <iframe src="https://player.example.com/e/1"></iframe>
        <a href="https://www.dailymotion.com/embed/video/x7abc">dm</a>
        """
        found = Downloader._find_embed_urls(html, "https://site.example/page")
        self.assertEqual(
            found,
            [
                "https://site.example/embed/abc",
                "https://player.example.com/e/1",
                "https://www.dailymotion.com/video/x7abc",
                "https://ads.example.com/banner",
            ],
        )

    def test_find_embed_urls_from_scripts(self):
        html = (
            '<script>var u = "https:\\/\\/cdn.example.com\\/live\\/master.m3u8'
            '?token=abc";</script>'
        )
        self.assertEqual(
            Downloader._find_embed_urls(html, "https://site.example/"),
            ["https://cdn.example.com/live/master.m3u8?token=abc"],
        )
        self.assertEqual(Downloader._find_embed_urls("<html></html>", "https://x/"), [])

    def test_parse_hanime_slug(self):
        self.assertEqual(
            Downloader._parse_hanime_slug("https://hanime.tv/videos/hentai/foo-bar?x=1"),
            "foo-bar",
        )
        self.assertEqual(
            Downloader._parse_hanime_slug("https://hanime.tv/hentai/abc/#top"), "abc"
        )
        self.assertIsNone(Downloader._parse_hanime_slug("https://hanime.tv/"))


class CollectFilesTests(DownloaderTestBase):
    def test_playlist_entries_and_fallbacks(self):
        dl, cfg, _log = self.make_dl()
        out = cfg.output_path
        one = out / "one.mp4"
        two = out / "two.mp4"
        globbed = out / "Something [vid3].mp4"
        for path in (one, two, globbed):
            path.write_bytes(b"x")

        class FakeYdl:
            def prepare_filename(self, entry):
                return ""

        job = make_job("https://www.instagram.com/stories/alice/", "instagram")
        info = {
            "_type": "playlist",
            "entries": [
                {
                    "id": "vid1",
                    "title": "First",
                    "thumbnail": "https://example.com/t.jpg",
                    "duration": 42,
                    "requested_downloads": [{"filepath": str(one)}],
                },
                {"id": "vid2", "_filename": str(two)},
                {"id": "vid3"},
                {"id": "vid4", "requested_downloads": [{"filepath": str(one)}]},
                "ignore me",
            ],
        }
        dl._collect_files(job, info, FakeYdl())
        self.assertEqual(job.files, [str(one), str(two), str(globbed)])
        self.assertEqual(job.title, "First")
        self.assertEqual(job.thumbnail, "https://example.com/t.jpg")
        self.assertEqual(job.duration, 42)

    def test_prepare_filename_fallback_and_non_playlist(self):
        dl, cfg, _log = self.make_dl()
        prepared = cfg.output_path / "prepared.mp4"
        prepared.write_bytes(b"x")

        class FakeYdl:
            def __init__(self, value):
                self.value = value

            def prepare_filename(self, entry):
                return self.value

        job = make_job()
        info = {"id": "vid1", "title": "Single", "filepath": str(prepared)}
        dl._collect_files(job, info, FakeYdl(""))
        self.assertEqual(job.files, [str(prepared)])

        job2 = make_job()
        info2 = {"id": "vid2", "title": "Second", "_filename": str(self.tmp / "missing.mp4")}
        dl._collect_files(job2, info2, FakeYdl(str(prepared)))
        self.assertEqual(job2.files, [str(prepared)])

        job3 = make_job()
        dl._collect_files(job3, None, FakeYdl(""))
        dl._collect_files(job3, {"entries": ["not-a-dict"]}, FakeYdl(""))
        self.assertEqual(job3.files, [])


class InstagramFlowTests(DownloaderTestBase):
    def test_instagram_uses_playlist_options_and_collects_entries(self):
        dl, cfg, _log = self.make_dl(browser_for_cookies="firefox")
        file_one = cfg.output_path / "Video by alice [CODE1].mp4"
        file_one.write_bytes(b"x")
        captured = []

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                captured.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=True):
                self.url = url
                self.download = download
                return {
                    "_type": "playlist",
                    "entries": [
                        {
                            "id": "CODE1",
                            "title": "Video by alice",
                            "duration": 8,
                            "requested_downloads": [{"filepath": str(file_one)}],
                        }
                    ],
                }

            def prepare_filename(self, entry):
                return ""

        def fake_finalize(job):
            return Outcome(
                ok=True,
                title=job.title,
                files=list(job.files),
                duration=job.duration,
            )

        with mock.patch.object(downloader.yt_dlp, "YoutubeDL", FakeYDL):
            with mock.patch.object(dl, "_finalize", side_effect=fake_finalize):
                outcome = dl.download(
                    "https://www.instagram.com/stories/alice/", "instagram"
                )

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.files, [str(file_one)])
        self.assertEqual(outcome.title, "Video by alice")
        self.assertEqual(len(captured), 1)
        opts = captured[0]
        self.assertFalse(opts["noplaylist"])
        self.assertEqual(opts["playlistend"], 25)
        self.assertEqual(opts["merge_output_format"], "mp4/mkv")
        self.assertEqual(opts["cookiesfrombrowser"], ("firefox",))
        self.assertTrue(opts["overwrites"])
        if dl.ffmpeg:
            self.assertEqual(opts["format"], "bv*+ba/b")
        if downloader.IMPERSONATE_AVAILABLE and downloader.ImpersonateTarget:
            self.assertIn("impersonate", opts)

    def test_instagram_login_error_is_friendly(self):
        dl, _cfg, log = self.make_dl(browser_for_cookies="firefox")
        created = []

        class FailingYDL:
            def __init__(self, opts):
                created.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=True):
                raise RuntimeError(
                    "ERROR: [instagram:story] You need to log in to access this content"
                )

        with mock.patch.object(downloader.yt_dlp, "YoutubeDL", FailingYDL):
            outcome = dl.download(
                "https://www.instagram.com/stories/alice/", "instagram"
            )

        self.assertFalse(outcome.ok)
        self.assertIn("logged-in session", outcome.error)
        self.assertEqual(len(created), 1)
        self.assertTrue(any("You need to log in" in m for m in log.messages("WARN")))
        self.assertIn("All download attempts failed", log.messages("ERROR"))


class YouTubeProbeTests(DownloaderTestBase):
    PROBE_INFO = {
        "title": "Probe Video",
        "duration": 100,
        "thumbnail": "https://example.com/t.jpg",
        "formats": [
            {"format_id": "137", "ext": "mp4", "vcodec": "avc1.640028",
             "acodec": "none", "width": 1920, "height": 1080, "tbr": 4000},
            {"format_id": "136", "ext": "mp4", "vcodec": "avc1.4d401f",
             "acodec": "none", "width": 1280, "height": 720, "tbr": 2000},
            {"format_id": "140", "ext": "m4a", "vcodec": "none",
             "acodec": "mp4a.40.2", "abr": 128},
        ],
    }

    def _run_probe_flow(self, cfg_overrides: dict, probe_errors: list[str], actual_file: Path):
        dl, cfg, log = self.make_dl(**cfg_overrides)
        probe_opts: list[dict] = []
        download_opts: list[dict] = []
        probe_info = dict(self.PROBE_INFO, formats=[dict(f) for f in self.PROBE_INFO["formats"]])
        errors = list(probe_errors)

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False):
                self.opts = dict(self.opts)
                probe_opts.append(self.opts)
                if errors:
                    raise RuntimeError(errors.pop(0))
                return probe_info

            def process_ie_result(self, payload, download=True):
                download_opts.append(dict(self.opts))
                self.payload = payload
                return {
                    "title": payload.get("title"),
                    "duration": payload.get("duration"),
                    "requested_downloads": [{"filepath": str(actual_file)}],
                }

            def prepare_filename(self, entry):
                return ""

        job = make_job("https://www.youtube.com/watch?v=abc123", "youtube")

        def fake_finalize(job):
            return Outcome(ok=True, title=job.title, files=list(job.files), duration=job.duration)

        with mock.patch.object(downloader.yt_dlp, "YoutubeDL", FakeYDL):
            with mock.patch.object(dl, "_finalize", side_effect=fake_finalize):
                outcome = dl._download_youtube(job)
        return dl, cfg, log, outcome, job, probe_opts, download_opts

    def test_cookies_txt_is_used_for_probes_and_download(self):
        cookie_file = self.tmp / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        actual = self.tmp / "video.mp4"
        actual.write_bytes(b"x")

        dl, cfg, log, outcome, job, probe_opts, download_opts = self._run_probe_flow(
            {"browser_for_cookies": "", "cookies_file": str(cookie_file)},
            ["ERROR: Sign in to confirm your age"],
            actual,
        )
        self.assertIsNotNone(outcome)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.files, [str(actual)])
        self.assertEqual(job.title, "Probe Video")
        self.assertEqual(job.duration, 100)
        self.assertEqual(len(probe_opts), 2)
        self.assertTrue(probe_opts[0]["skip_download"])
        self.assertNotIn("cookiefile", probe_opts[0])
        self.assertNotIn("cookiesfrombrowser", probe_opts[0])
        self.assertTrue(probe_opts[1]["skip_download"])
        self.assertEqual(probe_opts[1]["cookiefile"], str(cookie_file))
        self.assertEqual(len(download_opts), 1)
        self.assertEqual(download_opts[0]["cookiefile"], str(cookie_file))
        self.assertEqual(download_opts[0]["format"], "136+140")
        self.assertFalse(download_opts[0].get("skip_download"))
        self.assertEqual(download_opts[0]["merge_output_format"], "mp4/mkv")
        self.assertTrue(any("probe [cookies.txt]" in m for m in log.messages()))

    def test_browser_cookies_are_used_when_no_cookies_txt(self):
        actual = self.tmp / "video.mp4"
        actual.write_bytes(b"x")
        dl, cfg, log, outcome, job, probe_opts, download_opts = self._run_probe_flow(
            {"browser_for_cookies": "firefox", "cookies_file": ""},
            ["ERROR: Sign in to confirm your age"],
            actual,
        )
        self.assertIsNotNone(outcome)
        self.assertTrue(outcome.ok)
        self.assertEqual(len(probe_opts), 2)
        self.assertEqual(probe_opts[1]["cookiesfrombrowser"], ("firefox",))
        self.assertNotIn("cookiefile", probe_opts[1])
        self.assertEqual(download_opts[0]["cookiesfrombrowser"], ("firefox",))
        self.assertEqual(download_opts[0]["format"], "136+140")

    def test_without_cookies_only_one_probe_and_falls_back(self):
        actual = self.tmp / "video.mp4"
        actual.write_bytes(b"x")
        dl, cfg, log, outcome, job, probe_opts, download_opts = self._run_probe_flow(
            {"browser_for_cookies": "", "cookies_file": ""},
            ["ERROR: Unable to download webpage: Read timed out"],
            actual,
        )
        self.assertIsNone(outcome)
        self.assertEqual(len(probe_opts), 1)
        self.assertEqual(download_opts, [])
        self.assertTrue(any("using the normal download path" in m for m in log.messages("WARN")))

    def test_no_cookies_fatal_probe_returns_friendly_error(self):
        actual = self.tmp / "video.mp4"
        actual.write_bytes(b"x")
        dl, cfg, log, outcome, job, probe_opts, download_opts = self._run_probe_flow(
            {"browser_for_cookies": "", "cookies_file": ""},
            ["ERROR: Sign in to confirm your age"],
            actual,
        )
        self.assertIsNotNone(outcome)
        self.assertFalse(outcome.ok)
        self.assertIn("age-restricted", outcome.error)
        self.assertEqual(len(probe_opts), 1)
        self.assertEqual(download_opts, [])

    def test_all_probes_fail_private_returns_friendly_error(self):
        cookie_file = self.tmp / "cookies.txt"
        cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        actual = self.tmp / "video.mp4"
        actual.write_bytes(b"x")
        dl, cfg, log, outcome, job, probe_opts, download_opts = self._run_probe_flow(
            {"browser_for_cookies": "firefox", "cookies_file": str(cookie_file)},
            ["ERROR: Private video"] * 3,
            actual,
        )
        self.assertIsNotNone(outcome)
        self.assertFalse(outcome.ok)
        self.assertIn("private", outcome.error)
        self.assertEqual(len(probe_opts), 3)
        self.assertEqual(download_opts, [])


class FakeResponse:
    def __init__(self, text="", payload=None, status_code=200):
        self.text = text
        self._payload = payload
        self.status_code = status_code
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self._payload is None:
            raise ValueError("No JSON in response")
        return self._payload


class EmbedFallbackTests(DownloaderTestBase):
    HENTAIMAMA_HTML = """
    <html><head><title>3D &#8211; Amazonian Mist Episode 1 &#8211; Hentaimama</title></head>
    <body>
      <div id="playex"><div id="option-5"></div><div id="option-3"></div><div id="option-1"></div></div>
      <a class="options" href="#option-5">mi-1</a><a class="options" href="#option-3">mi-2</a>
      <input type="hidden" name="idpost" value="79021">
      <script>
        $.post("https://hentaimama.io/wp-admin/admin-ajax.php",
               {action: 'get_player_contents',a: '79021',i: n}, function(response) {});
      </script>
      <script>var related = "https://hentaimama.io/wp-content/uploads/2022/12/Other-Episode.mp4";</script>
    </body></html>
    """

    HENTAISEA_HTML = """
    <html><head><title>Bondage Game Shinsou no Reijoutachi - Episode 1 | Hentaisea</title>
    <script type="application/ld+json">
      {"@context": "https://schema.org", "@type": "VideoObject", "name": "Episode 1",
       "contentUrl": "https://hentaisea.com/stream/49.mp4",
       "embedUrl": "https://hentaisea.com/embed/49"}
    </script></head>
    <body>
      <div class="player" id="player" data-src="/stream/49.mp4"></div>
      <iframe src="https://ads.example.com/banner"></iframe>
    </body></html>
    """

    def test_dooplay_player_detection(self):
        self.assertEqual(
            Downloader._dooplay_player_info(self.HENTAIMAMA_HTML),
            (
                "https://hentaimama.io/wp-admin/admin-ajax.php",
                "79021",
                [5, 3, 1],
            ),
        )
        fallback = (
            '<input value="42" name="idpost"><div id="option-2"></div>'
            "<script>function dtLoadOption() { get_player_contents }</script>"
        )
        self.assertEqual(
            Downloader._dooplay_player_info(fallback),
            ("/wp-admin/admin-ajax.php", "42", [2]),
        )
        self.assertIsNone(Downloader._dooplay_player_info("<html><body>plain</body></html>"))

    def test_ajax_player_urls_queries_mirrors(self):
        dl, _cfg, log = self.make_dl()
        payload = [
            "",
            "",
            "",
            "",
            '<iframe src="https://hentaimama.io/?dt_embed=r2-mp4&#038;p=abc&#038;ep=79021"></iframe>',
        ]
        calls = []

        def fake_post(url, data, headers, timeout=30):
            calls.append((url, dict(data), dict(headers)))
            if data["i"] == "5":
                return FakeResponse(payload=payload)
            return FakeResponse(payload=["", ""])

        with mock.patch.object(dl, "_post_form", side_effect=fake_post):
            urls = dl._ajax_player_urls(
                "https://hentaimama.io/episodes/3d-amazonian-mist-episode-1/",
                self.HENTAIMAMA_HTML,
            )

        self.assertEqual(
            urls, ["https://hentaimama.io/?dt_embed=r2-mp4&p=abc&ep=79021"]
        )
        self.assertEqual([call[1]["i"] for call in calls], ["5", "3", "1"])
        self.assertEqual(calls[0][1]["action"], "get_player_contents")
        self.assertEqual(calls[0][1]["a"], "79021")
        self.assertEqual(calls[0][0], "https://hentaimama.io/wp-admin/admin-ajax.php")
        self.assertEqual(calls[0][2]["X-Requested-With"], "XMLHttpRequest")
        self.assertEqual(calls[0][2]["Origin"], "https://hentaimama.io")
        self.assertTrue(any("mirror 5" in message for message in log.messages("INFO")))

    def test_generic_embed_fallback_uses_ajax_player_not_related_media(self):
        dl, cfg, _log = self.make_dl(browser_for_cookies="firefox")
        out_file = cfg.output_path / "episode.mp4"
        out_file.write_bytes(b"x")
        extracted = []
        captured_opts = []

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                captured_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=True):
                extracted.append(url)
                return {
                    "id": "79021",
                    "title": "video",
                    "requested_downloads": [{"filepath": str(out_file)}],
                }

            def prepare_filename(self, entry):
                return ""

        def fake_post(url, data, headers, timeout=30):
            if data["i"] == "5":
                return FakeResponse(
                    payload=[
                        "",
                        "",
                        "",
                        "",
                        '<iframe src="https://hentaimama.io/?dt_embed=r2-mp4&#038;p=abc"></iframe>',
                    ]
                )
            return FakeResponse(payload=[])

        job = make_job(
            "https://hentaimama.io/episodes/3d-amazonian-mist-episode-1/", "other"
        )
        with mock.patch.object(
            dl, "_fetch_page", return_value=FakeResponse(text=self.HENTAIMAMA_HTML)
        ), mock.patch.object(dl, "_post_form", side_effect=fake_post), mock.patch.object(
            downloader.yt_dlp, "YoutubeDL", FakeYDL
        ), mock.patch.object(
            dl,
            "_finalize",
            side_effect=lambda j: Outcome(ok=True, title=j.title, files=list(j.files)),
        ):
            outcome = dl._generic_embed_fallback(job)

        self.assertTrue(outcome.ok)
        self.assertEqual(
            extracted, ["https://hentaimama.io/?dt_embed=r2-mp4&p=abc"]
        )
        self.assertFalse(any("Other-Episode" in url for url in extracted))
        self.assertEqual(
            outcome.title, "3D – Amazonian Mist Episode 1 – Hentaimama"
        )
        self.assertEqual(job.files, [str(out_file)])
        self.assertEqual(
            captured_opts[0]["outtmpl"],
            "3D – Amazonian Mist Episode 1 – Hentaimama.%(ext)s",
        )

    def test_embed_outtmpl_escapes_percent_and_handles_empty_title(self):
        self.assertEqual(
            Downloader._embed_outtmpl("100% Real [HD]"),
            "100%% Real [HD].%(ext)s",
        )
        self.assertIsNone(Downloader._embed_outtmpl(""))
        self.assertIsNone(Downloader._embed_outtmpl("   "))

    def test_json_ld_urls_are_preferred(self):
        self.assertEqual(
            Downloader._json_ld_urls(self.HENTAISEA_HTML),
            ["https://hentaisea.com/stream/49.mp4", "https://hentaisea.com/embed/49"],
        )
        self.assertEqual(Downloader._json_ld_urls("<html></html>"), [])
        self.assertEqual(
            Downloader._json_ld_urls('<script type="application/ld+json">{broken</script>'),
            [],
        )
        urls = Downloader._find_embed_urls(
            self.HENTAISEA_HTML, "https://hentaisea.com/video/episode-1"
        )
        self.assertEqual(urls[0], "https://hentaisea.com/stream/49.mp4")
        self.assertIn("https://ads.example.com/banner", urls)

    def test_scan_scripts_can_be_disabled(self):
        html = '<script>var u = "https://cdn.example.com/clip.mp4";</script>'
        self.assertEqual(
            Downloader._find_embed_urls(html, "https://site.example/"),
            ["https://cdn.example.com/clip.mp4"],
        )
        self.assertEqual(
            Downloader._find_embed_urls(html, "https://site.example/", scan_scripts=False),
            [],
        )

    def test_fetch_page_falls_back_to_tls_impersonation(self):
        dl, _cfg, _log = self.make_dl(
            browser_for_cookies="firefox", retry_attempts=1
        )
        good = FakeResponse(text="<html>ok</html>")
        with mock.patch.object(
            downloader.requests, "get", side_effect=ConnectionError("reset")
        ), mock.patch.object(downloader, "cffi_requests") as cffi:
            cffi.get.return_value = good
            response = dl._fetch_page("https://hentaisea.com/video/x")
        self.assertIs(response, good)
        self.assertEqual(cffi.get.call_args.kwargs["impersonate"], "firefox")

        with mock.patch.object(
            downloader.requests, "get", side_effect=ConnectionError("reset")
        ), mock.patch.object(downloader, "cffi_requests") as cffi:
            cffi.get.side_effect = ConnectionError("reset")
            self.assertIsNone(dl._fetch_page("https://hentaisea.com/video/x"))


if __name__ == "__main__":
    unittest.main()
