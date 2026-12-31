from __future__ import annotations

import json
import re
import unittest
from unittest import mock

from tests.support import ROOT  # noqa: F401
from app import instagram_fix


def video_item(pk: str, code: str, user_id: str = "5001") -> dict:
    return {
        "pk": pk,
        "id": f"{pk}_{user_id}",
        "code": code,
        "media_type": 2,
        "has_audio": True,
        "video_versions": [
            {
                "id": "v1",
                "type": 101,
                "url": f"https://example.com/{code}.mp4",
                "width": 720,
                "height": 1280,
            }
        ],
    }


def photo_item(pk: str, code: str, user_id: str = "5001") -> dict:
    return {"pk": pk, "id": f"{pk}_{user_id}", "code": code, "media_type": 1}


def make_reel(reel_id: str, username: str = "alice", full_name: str = "Alice A", items=None) -> dict:
    return {
        "id": reel_id,
        "title": "Rare",
        "user": {"pk": "5001", "username": username, "full_name": full_name},
        "items": items if items is not None else [],
    }


def page_html(reels, marker: str = '"xdt_api__v1__feed__reels_media":') -> str:
    payload = json.dumps({"reels_media": reels, "unviewable_authors_infos": []})
    return (
        "<!DOCTYPE html><html><head><title>Instagram</title></head><body>"
        "<script>window.__additionalDataLoaded('extra', {"
        f"{marker}{payload}"
        "});</script></body></html>"
    )


class FakeIE:
    _can_impersonate = True
    _is_web_app = True

    def __init__(self, html: str, playlist_yes: bool = False) -> None:
        self.html = html
        self.playlist_yes = playlist_yes
        self.downloaded: list[tuple] = []
        self.warnings: list[str] = []
        self.login_required: list[str] = []

    def _match_valid_url(self, url):
        return re.match(
            r"https?://(?:www\.)?instagram\.com/stories/(?P<user>[^/?#]+)(?:/(?P<id>\d+))?",
            url,
        )

    def _download_webpage(self, url, display_id, impersonate=False):
        self.downloaded.append((url, display_id, impersonate))
        return self.html

    def _extract_product(self, item, get_comments=False, *args, **kwargs):
        if not item.get("video_versions"):
            return {}
        user = item.get("user") or {}
        return {
            "id": item.get("code"),
            "title": f"Video by {user.get('username')}",
            "formats": [
                {
                    "format_id": "v1",
                    "url": f"https://example.com/{item.get('code')}.mp4",
                    "ext": "mp4",
                    "vcodec": "avc1",
                    "acodec": "none",
                }
            ],
        }

    def _yes_playlist(self, *args, **kwargs):
        return self.playlist_yes

    def playlist_result(self, entries, playlist_id=None, playlist_title=None, **kwargs):
        return {
            "_type": "playlist",
            "entries": entries,
            "id": playlist_id,
            "title": playlist_title,
        }

    def raise_login_required(self, msg, *args, **kwargs):
        self.login_required.append(msg)
        raise instagram_fix.ExtractorError(msg, expected=True)

    def report_warning(self, msg, *args, **kwargs):
        self.warnings.append(msg)


class ReelsParsingTests(unittest.TestCase):
    def test_reels_from_webpage(self):
        reel = make_reel("5001", items=[video_item("101", "CODE1")])
        html = page_html([reel])
        videos = instagram_fix.reels_from_webpage(None, html, "alice")
        self.assertEqual(list(videos), ["5001"])
        self.assertEqual(videos["5001"]["items"][0]["pk"], "101")

    def test_skips_broken_marker_and_finds_next(self):
        reel = make_reel("5001", items=[video_item("101", "CODE1")])
        good = json.dumps({"reels_media": [reel]})
        html = (
            '<script>"xdt_api__v1__feed__reels_media": {broken json}</script>'
            '<script>"xdt_api__v1__feed__reels_media": '
            + good
            + "</script>"
        )
        videos = instagram_fix.reels_from_webpage(None, html, "alice")
        self.assertEqual(list(videos), ["5001"])

    def test_connection_edges_marker(self):
        html = (
            '"xdt_api__v1__feed__reels_media__connection": '
            '{"edges":[{"node":{"id":"highlight:77","title":"Rare","items":[]}}]}'
        )
        videos = instagram_fix.reels_from_webpage(None, html, "highlights")
        self.assertEqual(list(videos), ["highlight:77"])
        self.assertEqual(videos["highlight:77"]["title"], "Rare")

    def test_missing_marker_returns_empty(self):
        self.assertEqual(
            instagram_fix.reels_from_webpage(None, "<html>login</html>", "alice"), {}
        )


class BuildStoryEntriesTests(unittest.TestCase):
    def setUp(self):
        self.reel = make_reel(
            "5001",
            items=[
                video_item("101", "CODE1"),
                video_item("102", "CODE2"),
                photo_item("103", "PHOTO3"),
            ],
        )
        self.videos = {"5001": self.reel}
        self.ie = FakeIE("")

    def test_builds_video_entries_and_skips_photos(self):
        entries, story_title = instagram_fix.build_story_entries(
            self.ie, self.videos, "alice", None
        )
        self.assertEqual([e["id"] for e in entries], ["CODE1", "CODE2"])
        self.assertEqual(entries[0]["uploader"], "Alice A")
        self.assertEqual(entries[0]["uploader_id"], "5001")
        self.assertEqual(entries[0]["title"], "Video by alice")
        self.assertEqual(story_title, "Story by alice")

    def test_filters_single_story_id(self):
        entries, _ = instagram_fix.build_story_entries(
            self.ie, self.videos, "alice", "102"
        )
        self.assertEqual([e["id"] for e in entries], ["CODE2"])

    def test_photo_only_story_yields_no_entries(self):
        self.reel["items"] = [photo_item("103", "PHOTO3")]
        entries, _ = instagram_fix.build_story_entries(
            self.ie, self.videos, "alice", None
        )
        self.assertEqual(entries, [])

    def test_product_error_is_reported_but_other_items_continue(self):
        class FlakyIE(FakeIE):
            def _extract_product(self, item, get_comments=False, *args, **kwargs):
                if item.get("pk") == "101":
                    raise ValueError("bad item")
                return super()._extract_product(item, get_comments=False)

        ie = FlakyIE("")
        entries, _ = instagram_fix.build_story_entries(ie, self.videos, "alice", None)
        self.assertEqual([e["id"] for e in entries], ["CODE2"])
        self.assertEqual(len(ie.warnings), 1)
        self.assertIn("bad item", ie.warnings[0])

    def test_highlights_use_title_and_matching_reel(self):
        rare = make_reel(
            "highlight:77",
            username="bob",
            full_name="Bob B",
            items=[video_item("201", "HCODE1", user_id="9001")],
        )
        rare["title"] = "Rare"
        other = make_reel("88", username="carol", items=[video_item("301", "OTHER")])
        other["title"] = "Other"
        videos = {"highlight:77": rare, "88": other}
        entries, title = instagram_fix.build_story_entries(
            self.ie, videos, "highlights", "77"
        )
        self.assertEqual([e["id"] for e in entries], ["HCODE1"])
        self.assertEqual(entries[0]["uploader"], "Bob B")
        self.assertEqual(title, "Rare")

    def test_highlights_accepts_plain_reel_id_key(self):
        rare = make_reel("77", items=[video_item("201", "HCODE1")])
        entries, title = instagram_fix.build_story_entries(
            self.ie, {"77": rare}, "highlights", "77"
        )
        self.assertEqual([e["id"] for e in entries], ["HCODE1"])
        self.assertEqual(title, "Rare")


class PatchedExtractTests(unittest.TestCase):
    def setUp(self):
        self.reel = make_reel(
            "5001",
            items=[
                video_item("101", "CODE1"),
                video_item("102", "CODE2"),
                photo_item("103", "PHOTO3"),
            ],
        )
        self.html = page_html([self.reel])

    def test_all_stories_returns_playlist(self):
        ie = FakeIE(self.html)
        result = instagram_fix._patched_real_extract(
            ie, "https://www.instagram.com/stories/alice/"
        )
        self.assertEqual(result["_type"], "playlist")
        self.assertEqual(result["id"], "alice")
        self.assertEqual(result["title"], "Story by alice")
        self.assertEqual([e["id"] for e in result["entries"]], ["CODE1", "CODE2"])
        self.assertEqual(
            ie.downloaded, [("https://www.instagram.com/stories/alice/", "alice", True)]
        )

    def test_single_story_returns_playlist_when_playlist_allowed(self):
        ie = FakeIE(self.html, playlist_yes=True)
        url = "https://www.instagram.com/stories/alice/102/"
        result = instagram_fix._patched_real_extract(ie, url)
        self.assertEqual(result["_type"], "playlist")
        self.assertEqual(result["id"], "102")
        self.assertEqual([e["id"] for e in result["entries"]], ["CODE2"])

    def test_single_story_returns_entry_when_noplaylist(self):
        ie = FakeIE(self.html, playlist_yes=False)
        url = "https://www.instagram.com/stories/alice/102/"
        with mock.patch.object(instagram_fix, "_pk_to_id", return_value="CODE2"):
            result = instagram_fix._patched_real_extract(ie, url)
        self.assertEqual(result["id"], "CODE2")
        self.assertNotIn("entries", result)

    def test_missing_story_id_raises(self):
        ie = FakeIE(self.html, playlist_yes=False)
        url = "https://www.instagram.com/stories/alice/999/"
        with mock.patch.object(instagram_fix, "_pk_to_id", return_value="CODE999"):
            with self.assertRaises(instagram_fix.ExtractorError):
                instagram_fix._patched_real_extract(ie, url)

    def test_photo_only_story_raises_clear_error(self):
        html = page_html([make_reel("5001", items=[photo_item("103", "PHOTO3")])])
        ie = FakeIE(html)
        with self.assertRaises(instagram_fix.ExtractorError) as ctx:
            instagram_fix._patched_real_extract(
                ie, "https://www.instagram.com/stories/alice/"
            )
        self.assertIn("no downloadable video", str(ctx.exception))

    def test_highlights_requires_id(self):
        ie = FakeIE(self.html)
        with self.assertRaises(instagram_fix.ExtractorError) as ctx:
            instagram_fix._patched_real_extract(
                ie, "https://www.instagram.com/stories/highlights/"
            )
        self.assertIn("missing a highlight ID", str(ctx.exception))
        self.assertEqual(ie.downloaded, [])

    def test_highlights_playlist(self):
        rare = make_reel(
            "highlight:77",
            items=[video_item("201", "HCODE1"), video_item("202", "HCODE2")],
        )
        html = page_html([rare])
        ie = FakeIE(html)
        result = instagram_fix._patched_real_extract(
            ie, "https://www.instagram.com/stories/highlights/77/"
        )
        self.assertEqual(result["_type"], "playlist")
        self.assertEqual(result["title"], "Rare")
        self.assertEqual([e["id"] for e in result["entries"]], ["HCODE1", "HCODE2"])

    def test_missing_data_falls_back_to_original_extractor(self):
        ie = FakeIE("<html>login wall</html>")
        original = mock.Mock(return_value="ORIGINAL")
        with mock.patch.object(instagram_fix, "_ORIGINAL_REAL_EXTRACT", original):
            result = instagram_fix._patched_real_extract(
                ie, "https://www.instagram.com/stories/alice/"
            )
        self.assertEqual(result, "ORIGINAL")
        original.assert_called_once_with(ie, "https://www.instagram.com/stories/alice/")

    def test_missing_data_without_original_raises_login_required(self):
        ie = FakeIE("<html>login wall</html>")
        with mock.patch.object(instagram_fix, "_ORIGINAL_REAL_EXTRACT", None):
            with self.assertRaises(instagram_fix.ExtractorError):
                instagram_fix._patched_real_extract(
                    ie, "https://www.instagram.com/stories/alice/"
                )
        self.assertTrue(ie.login_required)
        self.assertIn("log in to instagram", ie.login_required[0].lower())


class InstallPatchTests(unittest.TestCase):
    def test_patch_is_installed_and_idempotent(self):
        from app import downloader

        self.assertTrue(downloader.INSTAGRAM_STORY_FIX)
        self.assertTrue(instagram_fix.install_instagram_story_patch())
        self.assertTrue(instagram_fix.install_instagram_story_patch())
        if instagram_fix.InstagramStoryIE is not None:
            self.assertTrue(
                getattr(instagram_fix.InstagramStoryIE, "_universaldl_story_patch", False)
            )


if __name__ == "__main__":
    unittest.main()
