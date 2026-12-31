"""Runtime fix for Instagram stories and highlights.

yt-dlp's ``instagram:story`` extractor (as of 2026.12.12) reads story data from
``/api/v1/feed/reels_media/``.  Instagram now answers that endpoint with
HTTP 500 for web sessions, so yt-dlp wrongly reports "You need to log in to
access this content" even when valid cookies are supplied.

The story page itself (``instagram.com/stories/<user>/...``) already embeds the
complete reel as JSON (``xdt_api__v1__feed__reels_media``).  This module
installs a small runtime patch that reads the embedded data first and only
falls back to yt-dlp's original implementation when it is missing.  The patch
is applied in memory on every start, so it works in the frozen build too and
keeps working if yt-dlp changes its API usage again.
"""

from __future__ import annotations

import json

try:  # pragma: no cover - exercised only when yt-dlp is installed
    from yt_dlp.extractor.instagram import InstagramStoryIE, _pk_to_id
    from yt_dlp.utils import ExtractorError, filter_dict
except Exception:  # yt-dlp missing or its internals changed
    InstagramStoryIE = None  # type: ignore[assignment]
    _pk_to_id = None  # type: ignore[assignment]

    class ExtractorError(Exception):  # type: ignore[no-redef]
        def __init__(self, msg, expected=False):
            super().__init__(msg)
            self.expected = expected

    def filter_dict(d, *args, **kwargs):  # type: ignore[no-redef]
        return {k: v for k, v in dict(d).items() if v is not None}


_MARKERS = (
    '"xdt_api__v1__feed__reels_media":',
    '"xdt_api__v1__feed__reels_media__connection":',
)

_ORIGINAL_REAL_EXTRACT = None


def _parse_json_after_marker(html: str, marker: str):
    """Decode the JSON value that follows *marker* in *html*."""
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        index = html.find(marker, pos)
        if index < 0:
            return None
        start = index + len(marker)
        while start < len(html) and html[start] in " \t\r\n":
            start += 1
        if start < len(html) and html[start] == "{":
            try:
                data, _end = decoder.raw_decode(html, start)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        pos = index + len(marker)


def _reels_to_map(data) -> dict:
    reels: dict = {}
    if not isinstance(data, dict):
        return reels

    entries = data.get("reels_media")
    if isinstance(entries, list):
        for reel in entries:
            if isinstance(reel, dict) and reel.get("id") is not None:
                reels[str(reel["id"])] = reel

    edges = data.get("edges")
    if isinstance(edges, list):
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if isinstance(node, dict) and node.get("id") is not None:
                reels[str(node["id"])] = node
    return reels


def reels_from_webpage(extractor, html: str, display_id: str) -> dict:
    """Return ``{reel_id: reel_dict}`` from embedded story page data."""
    for marker in _MARKERS:
        data = _parse_json_after_marker(html, marker)
        reels = _reels_to_map(data)
        if reels:
            return reels
        if extractor is not None and hasattr(extractor, "_search_json"):
            try:
                data = extractor._search_json(
                    marker, html, marker.strip('":'), display_id,
                    fatal=False, default=None,
                )
            except Exception:
                data = None
            reels = _reels_to_map(data)
            if reels:
                return reels
    return {}


def _merge_user(item: dict, reel_user: dict) -> dict:
    merged = dict(item)
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    user = dict(user)
    user.update(reel_user or {})
    merged["user"] = user
    return merged


def _item_matches_story(item: dict, story_id: str) -> bool:
    story_id = str(story_id)
    pk = str(item.get("pk") or "")
    item_id = str(item.get("id") or "")
    if pk:
        return pk == story_id or item_id.startswith(f"{story_id}_")
    return item_id.startswith(story_id)


def build_story_entries(extractor, videos: dict, username: str, story_id: str | None):
    """Turn embedded reels into yt-dlp info entries.

    Returns ``(entries, story_title)``.  Image-only items are skipped, just
    like the upstream extractor.
    """
    reels = list(videos.values())
    if username == "highlights":
        selected = [
            reel for key, reel in videos.items()
            if str(key) in (str(story_id), f"highlight:{story_id}")
        ]
        if not selected:
            selected = reels
    else:
        selected = reels

    entries: list[dict] = []
    story_title = ""
    full_name = ""
    uploader_id = ""

    for reel in selected:
        if not isinstance(reel, dict):
            continue
        reel_user = reel.get("user") if isinstance(reel.get("user"), dict) else {}
        if not full_name:
            full_name = str(
                reel_user.get("full_name") or reel_user.get("username") or username or ""
            )
        if not uploader_id:
            uploader_id = str(
                reel_user.get("pk") or reel_user.get("id") or reel.get("id") or ""
            )
        if username == "highlights" and not story_title:
            story_title = str(reel.get("title") or "")

        items = reel.get("items") if isinstance(reel.get("items"), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            if username != "highlights" and story_id and not _item_matches_story(item, story_id):
                continue
            merged = _merge_user(item, reel_user)
            if not merged.get("pk"):
                candidate = str(merged.get("id") or "").split("_")[0]
                if candidate.isdigit():
                    merged["pk"] = candidate
            if not merged.get("pk"):
                continue
            try:
                product = extractor._extract_product(merged, get_comments=False)
            except Exception as exc:
                try:
                    extractor.report_warning(f"Could not read an Instagram story item: {exc}")
                except Exception:
                    pass
                continue
            if not isinstance(product, dict) or not product.get("formats"):
                continue
            entry = filter_dict(product)
            entry["uploader"] = full_name or username
            entry["uploader_id"] = uploader_id
            if not entry.get("title"):
                entry["title"] = story_title or f"Story by {username}"
            if not entry.get("id"):
                entry["id"] = str(merged.get("code") or merged.get("pk") or len(entries) + 1)
            entries.append(entry)

    if not story_title:
        story_title = "Highlight" if username == "highlights" else f"Story by {username}"
    return entries, story_title


def _patched_real_extract(self, url):
    match = self._match_valid_url(url)
    username, story_id = match.group("user"), match.group("id")
    if username == "highlights" and not story_id:
        raise ExtractorError("Input URL is missing a highlight ID", expected=True)

    display_id = story_id or username
    story_info = self._download_webpage(
        url, display_id, impersonate=self._can_impersonate and self._is_web_app
    )
    videos = reels_from_webpage(self, story_info, display_id)
    if not videos:
        # The page had no embedded data (login wall, new layout, ...).  Let
        # yt-dlp's own extractor try the API and produce its usual error.
        if _ORIGINAL_REAL_EXTRACT is not None:
            return _ORIGINAL_REAL_EXTRACT(self, url)
        self.raise_login_required(
            "Instagram did not return story data. Log in to Instagram in the "
            "selected browser (or use cookies.txt) and retry."
        )

    entries, story_title = build_story_entries(self, videos, username, story_id)
    if not entries:
        raise ExtractorError(
            "This Instagram story has no downloadable video "
            "(it may contain only photos, or it has expired).",
            expected=True,
        )

    if username != "highlights" and story_id and not self._yes_playlist(username, story_id):
        target = _pk_to_id(story_id)
        for entry in entries:
            if entry.get("id") == target:
                return entry
        if len(entries) == 1:
            return entries[0]
        raise ExtractorError(
            f"Story {story_id} was not found in the page data (it may have expired).",
            expected=True,
        )

    return self.playlist_result(
        entries, playlist_id=story_id or username, playlist_title=story_title
    )


def install_instagram_story_patch() -> bool:
    """Apply the Instagram story fix once. Returns True when active."""
    global _ORIGINAL_REAL_EXTRACT
    if InstagramStoryIE is None:
        return False
    if getattr(InstagramStoryIE, "_universaldl_story_patch", False):
        return True
    try:
        _ORIGINAL_REAL_EXTRACT = InstagramStoryIE._real_extract
        InstagramStoryIE._real_extract = _patched_real_extract
        InstagramStoryIE._universaldl_story_patch = True
        return True
    except Exception:
        return False
