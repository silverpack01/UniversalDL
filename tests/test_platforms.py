from __future__ import annotations

import unittest

from tests.support import ROOT  # noqa: F401 - ensures project root is importable
from app.platforms import (
    detect_platform,
    is_adult_url,
    normalize_url,
    platform_label,
    pretty_url,
)


class NormalizeUrlTests(unittest.TestCase):
    def test_keeps_clean_http_urls(self):
        self.assertEqual(
            normalize_url("https://www.youtube.com/watch?v=abc123"),
            "https://www.youtube.com/watch?v=abc123",
        )

    def test_extracts_url_from_shared_text(self):
        self.assertEqual(
            normalize_url("check this out https://youtu.be/abc123?t=5 now"),
            "https://youtu.be/abc123?t=5",
        )

    def test_strips_wrapping_punctuation(self):
        self.assertEqual(
            normalize_url("(https://example.com/video.mp4)."),
            "https://example.com/video.mp4",
        )
        self.assertEqual(
            normalize_url('"https://example.com/a?b=1"'),
            "https://example.com/a?b=1",
        )

    def test_adds_missing_scheme(self):
        self.assertEqual(
            normalize_url("youtube.com/watch?v=x"), "https://youtube.com/watch?v=x"
        )
        self.assertEqual(
            normalize_url("//example.com/a.mp4"), "https://example.com/a.mp4"
        )
        self.assertEqual(
            normalize_url("www.example.com/video.mp4"),
            "https://www.example.com/video.mp4",
        )

    def test_rejects_garbage(self):
        for value in (
            "",
            None,
            "not a link",
            "ftp://example.com/video.mp4",
            "javascript:alert(1)",
            "hello",
        ):
            with self.subTest(value=value):
                self.assertIsNone(normalize_url(value))


class DetectPlatformTests(unittest.TestCase):
    def test_youtube_variants(self):
        for url in (
            "https://www.youtube.com/watch?v=abc",
            "https://youtu.be/abc",
            "https://music.youtube.com/watch?v=abc",
            "https://www.youtube-nocookie.com/embed/abc",
            "https://m.youtube.com/shorts/abc",
        ):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "youtube")

    def test_instagram_variants(self):
        for url in (
            "https://www.instagram.com/stories/alice/123456789/",
            "https://instagram.com/stories/alice/",
            "https://instagr.am/p/abc/",
            "https://www.instagram.com/reel/abc/",
        ):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "instagram")

    def test_adult_platforms(self):
        self.assertEqual(
            detect_platform("https://www.pornhub.com/view_video.php?viewkey=abc"),
            "pornhub",
        )
        self.assertEqual(
            detect_platform("https://hanime.tv/videos/hentai/slug"), "hanime"
        )

    def test_direct_media(self):
        for url in (
            "https://cdn.example.com/video.mp4",
            "https://cdn.example.com/video.mp4?token=1",
            "https://cdn.example.com/live/master.m3u8",
            "https://cdn.example.com/manifest.mpd",
            "https://cdn.example.com/audio.mp3",
        ):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "direct")

    def test_unknown_hosts_are_other(self):
        for url in (
            "https://example.com/watch?v=1",
            "https://notyoutube.com/watch?v=1",
            "https://youtube.com.evil.example/watch",
            "https://notinstagram.com/p/abc/",
            "https://notpornhub.com/view",
            "",
            "not a url",
        ):
            with self.subTest(url=url):
                self.assertEqual(detect_platform(url), "other")

    def test_ports_and_uppercase_hosts(self):
        self.assertEqual(
            detect_platform("https://WWW.YOUTUBE.COM:443/watch?v=1"), "youtube"
        )
        self.assertEqual(
            detect_platform("https://www.instagram.com:443/stories/alice/"),
            "instagram",
        )


class AdultUrlTests(unittest.TestCase):
    def test_known_adult_hosts_and_subdomains(self):
        for url in (
            "https://www.pornhub.com/view_video.php?viewkey=1",
            "https://de.pornhub.com/view_video.php?viewkey=1",
            "https://hanime.tv/videos/hentai/x",
            "https://www.xvideos.com/video123",
            "https://m.xhamster.com/videos/x",
            "https://pornhub.com:443/view_video.php?viewkey=1",
        ):
            with self.subTest(url=url):
                self.assertTrue(is_adult_url(url))

    def test_non_adult_hosts(self):
        for url in (
            "https://www.youtube.com/watch?v=1",
            "https://notpornhub.com/view",
            "https://pornhub.com.evil.example/view",
            "https://example.com/pornhub.com",
            "",
            "not a url",
        ):
            with self.subTest(url=url):
                self.assertFalse(is_adult_url(url))


class LabelsAndPrettyUrlTests(unittest.TestCase):
    def test_platform_labels(self):
        self.assertEqual(platform_label("youtube"), "YouTube")
        self.assertEqual(platform_label("instagram"), "Instagram")
        self.assertEqual(platform_label("other"), "Web")
        self.assertEqual(platform_label("weird"), "Web")

    def test_pretty_url(self):
        self.assertEqual(
            pretty_url("https://www.youtube.com/watch?v=abc"),
            "youtube.com/watch?v=abc",
        )
        self.assertEqual(pretty_url("https://example.com/"), "example.com/")
        long_url = "https://example.com/" + "a" * 100
        pretty = pretty_url(long_url, max_len=30)
        self.assertEqual(len(pretty), 30)
        self.assertTrue(pretty.endswith("..."))


if __name__ == "__main__":
    unittest.main()
