"""URL cleanup and platform detection."""

from __future__ import annotations

import re
from urllib.parse import urlparse

MEDIA_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".wmv",
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus",
    ".m3u8", ".mpd",
)

PLATFORM_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "pornhub": "PornHub",
    "hanime": "Hanime",
    "direct": "Direct",
    "other": "Web",
}

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

# Sites that only host adult content.  Used for the 18+ gate; the download
# path is the same as any other site (yt-dlp + embedded-player fallback).
ADULT_HOSTS = (
    "pornhub.com", "hanime.tv", "xvideos.com", "xhamster.com", "xnxx.com",
    "spankbang.com", "beeg.com", "redtube.com", "youporn.com", "tube8.com",
    "eporner.com", "tnaflix.com", "drtuber.com", "sunporno.com", "hclips.com",
    "txxx.com", "upornia.com", "hotmovs.com", "vjav.com", "javhd.com",
    "missav.com", "supjav.com", "jav.guru", "porn.com", "sex.com",
    "motherless.com", "heavy-r.com", "thisvid.com", "rule34video.com",
    "hentaihaven.xxx", "e-hentai.org", "nhentai.net", "pornone.com",
    "porntrex.com", "hqporner.com", "pornhd.com", "vip4k.com", "private.com",
    "brazzers.com", "realitykings.com", "bangbros.com", "naughtyamerica.com",
    "mofos.com", "digitalplayground.com", "adulttime.com", "blacked.com",
    "tushy.com", "vixen.com", "deeper.com", "sexvid.xxx", "av01.tv",
)


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def is_adult_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if host.startswith("www."):
        host = host[4:]
    return any(_host_matches(host, adult) for adult in ADULT_HOSTS)


def normalize_url(text: str) -> str | None:
    """Pull a usable URL out of arbitrary pasted text."""
    if not text:
        return None
    text = str(text).strip().strip("\"'<>")
    if not text:
        return None

    match = _URL_RE.search(text)
    if match:
        candidate = match.group(0)
    else:
        token = text.split()[0]
        candidate = token

    candidate = candidate.strip().strip("\"'<>()[]{}.,;")
    if not candidate:
        return None

    low = candidate.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        if low.startswith("//"):
            candidate = "https:" + candidate
        elif "." in candidate.split("/")[0]:
            candidate = "https://" + candidate
        else:
            return None

    try:
        parsed = urlparse(candidate)
    except Exception:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return candidate


def detect_platform(url: str) -> str:
    if not url:
        return "other"
    try:
        parsed = urlparse(url)
    except Exception:
        return "other"
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    full = f"{host}{path}"

    if any(_host_matches(host, d) for d in ("youtube.com", "youtu.be", "youtube-nocookie.com")):
        return "youtube"
    if any(_host_matches(host, d) for d in ("instagram.com", "instagr.am", "cdninstagram.com")):
        return "instagram"
    if _host_matches(host, "pornhub.com"):
        return "pornhub"
    if _host_matches(host, "hanime.tv"):
        return "hanime"
    if path.endswith(MEDIA_EXTENSIONS) or ".m3u8" in full or ".mpd" in full:
        return "direct"
    return "other"


def platform_label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform, "Web")


def pretty_url(url: str, max_len: int = 70) -> str:
    try:
        parsed = urlparse(url)
    except Exception:
        return url[:max_len]
    host = (parsed.netloc or "").replace("www.", "")
    rest = parsed.path or "/"
    if parsed.query:
        rest += "?" + parsed.query
    text = f"{host}{rest}"
    return text if len(text) <= max_len else text[: max_len - 3] + "..."
