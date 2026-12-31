"""Download engines.

Everything goes through yt-dlp (YouTube, Instagram, PornHub, generic sites,
direct file and HLS links).  Hanime keeps its own API path.  Every finished
file is passed through `ensure_mp4` so that the result is a normal MP4 that
plays in any player instead of a raw .ts stream.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlparse

import requests

from . import ffmpeg_utils
from .config import BASE_DIR, RESOURCE_DIR, Config
from .logbus import LogBus
from .platforms import detect_platform, is_adult_url
from .utils import human_bytes, move_file, unique_path

try:
    import yt_dlp
    from yt_dlp.utils import DownloadCancelled
except Exception:  # pragma: no cover
    yt_dlp = None

    class DownloadCancelled(Exception):  # type: ignore
        pass

try:
    import curl_cffi  # noqa: F401
    from curl_cffi import requests as cffi_requests

    IMPERSONATE_AVAILABLE = True
except Exception:  # pragma: no cover
    cffi_requests = None
    IMPERSONATE_AVAILABLE = False

try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
except Exception:  # pragma: no cover
    ImpersonateTarget = None  # type: ignore

# Instagram's web API now returns HTTP 500 for story reels, so yt-dlp's stock
# story extractor wrongly reports "You need to log in".  The story page itself
# embeds the reel data; this in-memory patch reads that instead.
try:
    from .instagram_fix import install_instagram_story_patch

    INSTAGRAM_STORY_FIX = install_instagram_story_patch()
except Exception:  # pragma: no cover - defensive
    INSTAGRAM_STORY_FIX = False


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
)

HANIME_API_BASES = (
    "https://guest.freeanimehentai.net",
    "https://cached.freeanimehentai.net",
    "https://hanime.tv",
)

_NATIVE_EXTRACTORS = None


def _has_native_extractor(url: str) -> bool:
    """True when yt-dlp has a real site extractor (not just the generic one)."""
    global _NATIVE_EXTRACTORS
    if _NATIVE_EXTRACTORS is None:
        try:
            from yt_dlp.extractor import gen_extractor_classes

            _NATIVE_EXTRACTORS = list(gen_extractor_classes())
        except Exception:  # pragma: no cover
            _NATIVE_EXTRACTORS = []
    for cls in _NATIVE_EXTRACTORS:
        try:
            if cls.ie_key() == "Generic":
                continue
            if cls.suitable(url):
                return True
        except Exception:
            continue
    return False


# --------------------------------------------------------------------------- data
@dataclass
class ProgressEvent:
    stage: str = "Downloading"
    percent: float = 0.0
    speed: float | None = None
    eta: int | None = None
    downloaded: int = 0
    total: int = 0


@dataclass
class Outcome:
    ok: bool = False
    title: str = ""
    thumbnail: str = ""
    duration: int = 0
    files: list[str] = field(default_factory=list)
    error: str = ""
    warning: str = ""


@dataclass
class _Job:
    url: str
    platform: str
    cancel: threading.Event | None
    progress: Callable[[ProgressEvent], None]
    status: Callable[[str], None]
    title: str = ""
    thumbnail: str = ""
    duration: int = 0
    files: list[str] = field(default_factory=list)
    done_bytes: int = 0
    total_all: int = 0
    started_downloading: bool = False

    def cancelled(self) -> bool:
        return bool(self.cancel and self.cancel.is_set())

    def emit(self, stage: str, percent: float, speed=None, eta=None,
             downloaded: int = 0, total: int = 0) -> None:
        try:
            self.progress(ProgressEvent(
                stage=stage,
                percent=max(0.0, min(float(percent), 100.0)),
                speed=speed,
                eta=eta,
                downloaded=int(downloaded or 0),
                total=int(total or 0),
            ))
        except Exception:
            pass

    def say(self, text: str) -> None:
        try:
            self.status(text)
        except Exception:
            pass


# ------------------------------------------------------------------------ logger
class _YdlLogger:
    def __init__(self, log: LogBus) -> None:
        self._log = log

    def debug(self, msg) -> None:
        text = str(msg)
        if not text.strip():
            return
        for line in text.splitlines():
            line = line.strip()
            if line:
                self._log.debug(line[:400])

    def info(self, msg) -> None:
        text = str(msg)
        if text.strip():
            self._log.info(text.strip()[:400])

    def warning(self, msg) -> None:
        text = str(msg)
        if text.strip():
            self._log.warn(text.strip()[:400])

    def error(self, msg) -> None:
        text = str(msg)
        if text.strip():
            self._log.error(text.strip()[:400])


# ---------------------------------------------------------------------- downloader
class Downloader:
    def __init__(self, config: Config, log: LogBus) -> None:
        self.cfg = config
        self.log = log
        self.ffmpeg = ffmpeg_utils.find_ffmpeg()
        self._logger = _YdlLogger(log)
        self._js_runtimes = self._detect_js_runtimes()
        self.node_hint = ", ".join(self._js_runtimes.keys()) if self._js_runtimes else ""

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _detect_js_runtimes() -> dict:
        runtimes: dict = {}

        # The bundled QuickJS runtime makes YouTube work on a clean Windows
        # install without Node.js, Deno or Bun.  It is tiny and stays
        # replaceable next to the other third-party binaries.
        for bundled in (
            RESOURCE_DIR / "js" / "qjs.exe",
            BASE_DIR / "js" / "qjs.exe",
        ):
            if bundled.exists():
                runtimes["quickjs"] = {"path": str(bundled)}
                break

        if shutil.which("deno"):
            runtimes["deno"] = {}
        if shutil.which("node"):
            runtimes["node"] = {}
        if shutil.which("bun"):
            runtimes["bun"] = {}
        return runtimes

    def _format(self, quality: int | None = None) -> str:
        q = quality or self.cfg.default_quality
        if not self.ffmpeg:
            return f"b[height<={q}]/b" if q else "b"
        # Quality capping is done in format_sort with "res:N" (short side =
        # min(width, height)).  That way a portrait 720x1280 reel/pin counts
        # as 720p instead of being limited to a lower landscape tier.
        return "bv*+ba/b"

    def _outtmpl(self) -> str:
        return "%(title).90B [%(id)s].%(ext)s"

    @staticmethod
    def _temp_root() -> Path:
        # Keep fragments out of the download folder entirely.
        return Path(tempfile.gettempdir()) / "UniversalDL" / "fragments"

    def _temp_dir(self) -> Path:
        """Fragments, .part files and remux output live here."""
        path = self._temp_root()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _cleanup_temp(self) -> None:
        """Remove stale fragments, but keep recent .part files for resume."""
        temp = self._temp_root()
        if not temp.is_dir():
            return
        cutoff = time.time() - 24 * 3600
        try:
            for entry in temp.iterdir():
                try:
                    if entry.is_file() and entry.stat().st_mtime < cutoff:
                        entry.unlink(missing_ok=True)
                    elif entry.is_dir() and entry.stat().st_mtime < cutoff:
                        if not any(entry.iterdir()):
                            entry.rmdir()
                except Exception:
                    pass
        except Exception:
            pass

    def _cookie_browser(self) -> str:
        return self.cfg.browser_for_cookies or ""

    def _cookie_file(self) -> str:
        """Path of the configured cookies.txt file, or '' when unusable."""
        raw = (self.cfg.cookies_file or "").strip()
        if not raw:
            return ""
        try:
            return raw if Path(raw).is_file() else ""
        except Exception:
            return ""

    def _impersonate(self):
        if not IMPERSONATE_AVAILABLE or not ImpersonateTarget:
            return None
        target = self.cfg.impersonate_target
        if not target:
            return None
        try:
            return ImpersonateTarget.from_str(target)
        except Exception:
            return None

    def _build_opts(
        self,
        job: _Job,
        *,
        use_cookies: bool = True,
        use_impersonate: bool = True,
        format_override: str | None = None,
        allow_playlist: bool = False,
        extra_headers: dict | None = None,
        extractor_args: dict | None = None,
        outtmpl: str | None = None,
    ) -> dict:
        cfg = self.cfg
        opts: dict = {
            "paths": {
                "home": str(cfg.output_path),
                "temp": str(self._temp_dir()),
            },
            "outtmpl": outtmpl or self._outtmpl(),
            "windowsfilenames": True,
            "trim_file_name": 160,
            "noplaylist": not allow_playlist,
            "playlistend": 25,
            "quiet": True,
            "no_warnings": False,
            "noprogress": True,
            "logger": self._logger,
            "retries": cfg.retry_attempts,
            "fragment_retries": max(3, cfg.retry_attempts * 2),
            "concurrent_fragment_downloads": max(1, cfg.segments_concurrent),
            "socket_timeout": 30,
            "continuedl": True,
            # Re-adding the same video must replace an older/low-quality file
            # instead of silently reporting the existing one as "downloaded".
            "overwrites": True,
            "merge_output_format": "mp4/mkv",
            "format": format_override or self._format(),
            "progress_hooks": [self._make_progress_hook(job)],
            "postprocessor_hooks": [self._make_pp_hook(job)],
            "ignoreerrors": False,
            "geo_bypass": True,
            "no_color": True,
            "nocheckcertificate": False,
        }
        if self._js_runtimes:
            opts["js_runtimes"] = self._js_runtimes
        # Prefer the requested resolution (short side), then direct HTTP
        # formats over HLS/DASH (some sites serve expired HLS fragments), then
        # H.264/AAC when requested.
        sort_fields: list[str] = []
        if cfg.default_quality:
            sort_fields.append(f"res:{int(cfg.default_quality)}")
        sort_fields.append("proto")
        if cfg.prefer_h264:
            sort_fields.extend(["vcodec:h264", "acodec:aac"])
        opts["format_sort"] = sort_fields
        if self.ffmpeg:
            opts["ffmpeg_location"] = self.ffmpeg
        rate = ffmpeg_utils.parse_ratelimit(cfg.speed_limit)
        if rate:
            opts["ratelimit"] = rate
        cookies_file = self._cookie_file()
        if use_cookies and cookies_file:
            # cookies.txt wins over the browser database when the user picked one
            opts["cookiefile"] = cookies_file
        elif use_cookies and self._cookie_browser():
            opts["cookiesfrombrowser"] = (self._cookie_browser(),)
        if use_impersonate:
            impersonate = self._impersonate()
            if impersonate is not None:
                opts["impersonate"] = impersonate
        if extra_headers:
            opts["http_headers"] = dict(extra_headers)
        if extractor_args:
            opts["extractor_args"] = extractor_args
        return opts

    def _make_progress_hook(self, job: _Job):
        def hook(data: dict) -> None:
            if job.cancelled():
                raise DownloadCancelled("Cancelled by user")
            if not isinstance(data, dict):
                return
            info = data.get("info_dict") or {}
            if not job.title:
                job.title = (info.get("title") or "").strip()
            if not job.thumbnail:
                job.thumbnail = info.get("thumbnail") or ""
            if not job.duration:
                try:
                    job.duration = int(info.get("duration") or 0)
                except Exception:
                    job.duration = 0

            requested = info.get("requested_formats") or []
            if requested and not job.total_all:
                sizes = []
                for fmt in requested:
                    size = fmt.get("filesize") or fmt.get("filesize_approx") or 0
                    sizes.append(int(size))
                if sum(sizes) > 0 and all(sizes):
                    job.total_all = sum(sizes)

            status = data.get("status")
            total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
            downloaded = int(data.get("downloaded_bytes") or 0)

            if status == "downloading":
                job.started_downloading = True
                if job.total_all:
                    percent = (job.done_bytes + downloaded) / job.total_all * 100
                    seen = job.done_bytes + downloaded
                    total_seen = job.total_all
                elif total:
                    percent = downloaded / total * 100
                    seen, total_seen = downloaded, total
                else:
                    percent, seen, total_seen = 0.0, downloaded, 0

                vcodec = (info.get("vcodec") or "none").lower()
                acodec = (info.get("acodec") or "none").lower()
                if vcodec == "none" and acodec != "none":
                    stage = "Downloading audio"
                elif acodec == "none" and vcodec != "none":
                    stage = "Downloading video"
                else:
                    stage = "Downloading"

                job.emit(
                    stage,
                    min(percent, 99.0),
                    speed=data.get("speed"),
                    eta=data.get("eta"),
                    downloaded=seen,
                    total=total_seen,
                )

            elif status == "finished":
                job.started_downloading = True
                job.done_bytes += total or downloaded
                job.emit("Processing", 99.0, downloaded=job.done_bytes,
                         total=job.total_all or job.done_bytes)

        return hook

    def _make_pp_hook(self, job: _Job):
        def hook(data: dict) -> None:
            if job.cancelled():
                raise DownloadCancelled("Cancelled by user")
            status = (data or {}).get("status")
            if status != "started":
                return
            name = str((data or {}).get("postprocessor") or "")
            if "Merger" in name:
                job.emit("Merging video + audio", 99.0,
                         downloaded=job.done_bytes, total=job.total_all)
            elif "Remux" in name or "Convert" in name:
                job.emit("Converting to MP4", 99.0,
                         downloaded=job.done_bytes, total=job.total_all)

        return hook

    # ------------------------------------------------------------------- public
    def download(
        self,
        url: str,
        platform: str,
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[ProgressEvent], None] | None = None,
        status_cb: Callable[[str], None] | None = None,
    ) -> Outcome:
        job = _Job(
            url=url,
            platform=platform or detect_platform(url),
            cancel=cancel_event,
            progress=progress_cb or (lambda _e: None),
            status=status_cb or (lambda _s: None),
        )
        try:
            if is_adult_url(job.url) and not (
                self.cfg.enable_adult and self.cfg.adult_confirmed
            ):
                return Outcome(ok=False, error="Adult sources are disabled in Settings")
            if job.platform == "hanime":
                return self._download_hanime(job)

            if yt_dlp is None:
                return Outcome(
                    ok=False,
                    error="yt-dlp is not installed. Run: pip install -U yt-dlp",
                )

            if job.platform == "youtube":
                quality_outcome = self._download_youtube(job)
                if quality_outcome is not None:
                    return quality_outcome

            # Web pages usually embed the real player in an iframe. Read that
            # player URL first when yt-dlp has no dedicated site extractor;
            # the generic extractor often guesses a broken one.
            embed_first = (
                job.platform == "other"
                and not job.cancelled()
                and not _has_native_extractor(job.url)
            )
            if embed_first:
                fallback = self._generic_embed_fallback(job)
                if fallback is not None and fallback.ok:
                    return fallback

            outcome = self._download_ytdlp(job)
            if not outcome.ok and job.platform == "pornhub" and not job.cancelled():
                self.log.warn("yt-dlp failed for PornHub, trying page fallback...")
                fallback = self._pornhub_fallback(job)
                if fallback.ok:
                    return fallback
                if fallback.error and not outcome.error:
                    outcome.error = fallback.error
            if not outcome.ok and job.platform == "other" and not embed_first and not job.cancelled():
                fallback = self._generic_embed_fallback(job)
                if fallback is not None and fallback.ok:
                    return fallback
            return outcome

        except DownloadCancelled:
            return Outcome(ok=False, error="Cancelled")
        except Exception as exc:  # pragma: no cover - defensive
            self.log.error(f"Unexpected download error: {exc}")
            return Outcome(ok=False, error=str(exc)[:300])
        finally:
            self._cleanup_temp()

    # ---------------------------------------------------------------- yt-dlp flow
    def _download_youtube(self, job: _Job) -> Outcome | None:
        """Pick the best format *before* downloading.

        Logged-in YouTube accounts are sometimes part of the SABR-only
        experiment: with browser cookies yt-dlp then only sees a 360p
        progressive format.  A quick metadata probe without cookies usually
        exposes the full 720p/1080p DASH ladder, so we probe the available
        clients, keep the one that offers the best quality and only then
        download the exact video+audio stream we want.
        """
        quality = int(self.cfg.default_quality or 720)
        probes: list[tuple[str, dict]] = [
            ("no cookies", {"use_cookies": False, "use_impersonate": False}),
        ]
        has_cookie_file = bool(self._cookie_file())
        if self._cookie_browser() or has_cookie_file:
            cookie_label = "browser cookies" if self._cookie_browser() else "cookies.txt"
            probes.append((cookie_label, {"use_impersonate": False}))
            probes.append(
                (
                    "safari client",
                    {
                        "use_impersonate": False,
                        "extractor_args": {"youtube": {"player_client": ["web_safari"]}},
                    },
                )
            )

        # A video whose real ceiling is 480p should not trigger every probe.
        barrier = min(quality, 480)
        best: tuple[int, dict, dict, str, str] | None = None
        errors: list[str] = []

        for index, (label, kwargs) in enumerate(probes):
            if job.cancelled():
                return Outcome(ok=False, error="Cancelled")
            job.say(f"Checking available quality ({label})")
            opts = self._build_opts(job, allow_playlist=False, **kwargs)
            opts.update({"skip_download": True, "format": "bv*+ba/b"})
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(job.url, download=False)
            except DownloadCancelled:
                return Outcome(ok=False, error="Cancelled")
            except Exception as exc:
                errors.append(str(exc))
                self.log.debug(f"YouTube probe [{label}] failed: {str(exc)[:220]}")
                continue
            if not isinstance(info, dict):
                continue
            selector, height = self._selector_for(info, quality)
            if not selector:
                continue
            self.log.info(f"YouTube probe [{label}]: best available {height}p")
            if best is None or height > best[0]:
                best = (height, info, kwargs, label, selector)
            if index == 0:
                # No-cookie requests expose the full DASH ladder.  Cookies are
                # only needed when this probe fails (private/age-restricted).
                break
            if height >= barrier:
                break

        if best is None:
            self.log.warn("YouTube quality probe failed; using the normal download path")
            if errors:
                self.log.debug(f"Last probe error: {errors[-1][:220]}")
                if self._is_fatal_error(errors[-1]):
                    return Outcome(ok=False, error=self._friendly_error(errors[-1]))
            return None

        height, info, kwargs, label, selector = best
        job.title = (info.get("title") or "").strip() or job.title
        job.thumbnail = info.get("thumbnail") or job.thumbnail
        try:
            job.duration = int(info.get("duration") or job.duration or 0)
        except Exception:
            pass

        if height < barrier:
            self.log.warn(f"YouTube only offers {height}p for this video")

        job.say(f"Downloading {height}p")
        self.log.info(f"YouTube using {label} at {height}p (format {selector})")
        opts = self._build_opts(
            job, allow_playlist=False, format_override=selector, **kwargs
        )
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                # Re-use the metadata from the probe: no second extraction
                # round-trip, so the download starts ~2-4s sooner.  Drop the
                # probe's own format choice so our selector is applied again.
                payload = dict(info)
                for key in ("requested_formats", "requested_downloads", "format_id", "format", "url"):
                    payload.pop(key, None)
                downloaded = ydl.process_ie_result(payload, download=True)
                self._collect_files(job, downloaded, ydl)
        except DownloadCancelled:
            return Outcome(ok=False, error="Cancelled")
        except Exception as exc:
            self.log.debug(f"Re-using probe info failed ({str(exc)[:160]}); extracting again")
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(job.url, download=True)
                    self._collect_files(job, info, ydl)
            except DownloadCancelled:
                return Outcome(ok=False, error="Cancelled")
            except Exception as exc2:
                self.log.warn(f"YouTube download with {label} failed: {str(exc2)[:240]}")
                return None

        if not job.files:
            return None
        return self._finalize(job)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _friendly_error(message: str) -> str:
        """Turn yt-dlp's noisy messages into something a user can act on."""
        text = (message or "").replace("\n", " ").strip()
        low = text.lower()
        if "sign in to confirm your age" in low or "age-restricted" in low:
            return (
                "This video is age-restricted. In Settings pick the browser you "
                "are logged into (with an account that can view it), then retry."
            )
        if "you need to log in" in low or "login required" in low or "log in to access" in low:
            return (
                "This content needs a logged-in session. In Settings pick the "
                "browser where you are logged in (or choose a cookies.txt file), "
                "then retry."
            )
        if "private video" in low or "members-only" in low:
            return "This video is private or members-only."
        if "video unavailable" in low or "this video is unavailable" in low:
            return "This video is unavailable (removed, region-locked or members-only)."
        if "requested format is not available" in low:
            return (
                "This video has no stream at the selected quality. "
                "Try a different quality in Settings."
            )
        if "'nonetype' object is not subscriptable" in low:
            return (
                "This site's embedded video player could not be read automatically. "
                "Open the video in your browser, press play, then use Capture again."
            )
        if "confirm you" in low and "bot" in low:
            return (
                "YouTube asked for a sign-in / bot check. Update yt-dlp, keep "
                "Node.js installed, or select your logged-in browser in Settings."
            )
        if "failed to decrypt" in low or "dpapi" in low or "unable to get key" in low:
            return (
                "This browser's cookies could not be decrypted (new Chrome "
                "encryption). Export a cookies.txt with a browser extension and "
                "select it in Settings, or use Firefox in Settings."
            )
        if "cookies" in low and any(
            word in low for word in ("could not", "failed", "unable", "refused")
        ):
            return (
                "Could not read cookies from the selected browser. Close that "
                "browser and retry, or choose another browser in Settings."
            )
        if "http error 403" in low or "403 forbidden" in low:
            return "The site refused the download (HTTP 403). Update yt-dlp and retry."
        if "http error 404" in low:
            return "The video was not found (HTTP 404)."
        if "unsupported url" in low:
            return (
                "This page's video player could not be found automatically. "
                "Open the video in your browser, press play, then use Capture again."
            )
        if "timed out" in low or "timeout" in low:
            return "The connection timed out. Check your internet and retry."
        if "unable to download" in low or "connection reset" in low:
            return "Network error while downloading. Check your connection and retry."
        if "ffmpeg" in low and ("not found" in low or "not installed" in low):
            return "ffmpeg is missing, so the video could not be merged/converted."
        if text.lower().startswith("error:"):
            text = text[6:].strip()
        return text[:300] or "Download failed"

    @staticmethod
    def _is_fatal_error(message: str) -> bool:
        """True when retrying with another client/cookie setup cannot help."""
        low = (message or "").lower()
        return any(
            marker in low
            for marker in (
                "video unavailable",
                "this video is unavailable",
                "private video",
                "members-only",
                "removed by the uploader",
                "http error 404",
                "sign in to confirm your age",
                "age-restricted",
            )
        )

    @staticmethod
    def _tidy_name(path: Path) -> Path:
        """Drop a redundant ' [id]' suffix when the title already equals the id."""
        stem = path.stem
        match = re.match(r"^(.*) \[([^\]]+)\]$", stem)
        if not match:
            return path
        title, media_id = match.group(1).strip(), match.group(2).strip()
        if not title or title.lower() != media_id.lower():
            return path
        cleaned = path.with_name(title + path.suffix)
        try:
            if not cleaned.exists():
                path.rename(cleaned)
                return cleaned
        except Exception:
            pass
        return path

    def _selector_for(self, info: dict, quality: int) -> tuple[str, int]:
        """Build an explicit 'video+audio' selector capped at `quality`."""
        formats = info.get("formats") or []
        videos: list[dict] = []
        audios: list[dict] = []
        for fmt in formats:
            if not isinstance(fmt, dict):
                continue
            ext = (fmt.get("ext") or "").lower()
            if ext in ("mhtml", "json"):
                continue
            if "storyboard" in str(fmt.get("format_note") or "").lower():
                continue
            vcodec = (fmt.get("vcodec") or "none").lower()
            acodec = (fmt.get("acodec") or "none").lower()
            if vcodec not in ("none", "") and (fmt.get("height") or fmt.get("width")):
                videos.append(fmt)
            elif acodec not in ("none", "") and vcodec in ("none", ""):
                audios.append(fmt)

        if not videos:
            return "", 0

        def short_side(fmt: dict) -> int:
            sides = [int(fmt[k]) for k in ("width", "height") if fmt.get(k)]
            return min(sides) if sides else 0

        # Cap on the short side so vertical Shorts (720x1280) count as 720p.
        capped = [f for f in videos if 0 < short_side(f) <= quality]
        if not capped:
            # Every stream is above the requested quality: take the smallest
            # one instead of jumping to the highest available stream.
            sizes = [short_side(f) for f in videos if short_side(f) > 0]
            smallest = min(sizes) if sizes else 0
            capped = [f for f in videos if short_side(f) == smallest] or videos

        def video_score(fmt: dict):
            vcodec = (fmt.get("vcodec") or "").lower()
            ext = (fmt.get("ext") or "").lower()
            return (
                short_side(fmt),
                1 if vcodec.startswith(("avc", "h264")) and self.cfg.prefer_h264 else 0,
                1 if ext in ("mp4", "m4v") else 0,
                float(fmt.get("tbr") or 0),
            )

        video = max(capped, key=video_score)
        height = short_side(video) or int(video.get("height") or 0)
        video_id = str(video.get("format_id") or "")
        if not video_id:
            return "", 0
        if (video.get("acodec") or "none").lower() not in ("none", ""):
            return video_id, height

        if audios:
            def audio_score(fmt: dict):
                ext = (fmt.get("ext") or "").lower()
                return (
                    1 if ext in ("m4a", "mp4") else 0,
                    float(fmt.get("abr") or fmt.get("tbr") or 0),
                )

            audio = max(audios, key=audio_score)
            audio_id = str(audio.get("format_id") or "")
            if audio_id:
                return f"{video_id}+{audio_id}", height
        return video_id, height

    def _download_ytdlp(self, job: _Job) -> Outcome:
        allow_playlist = job.platform == "instagram"
        is_youtube = job.platform == "youtube"

        attempts: list[tuple[str, dict]] = [
            ("standard", {"use_impersonate": not is_youtube}),
        ]
        if is_youtube:
            attempts.append(
                (
                    "alternate YouTube client",
                    {
                        "use_cookies": False,
                        "use_impersonate": False,
                        "extractor_args": {"youtube": {"player_client": ["tv", "web_safari"]}},
                    },
                )
            )

        errors: list[str] = []
        info = None
        used_label = ""

        for label, kwargs in attempts:
            if job.cancelled():
                return Outcome(ok=False, error="Cancelled")
            if job.started_downloading:
                break
            job.say(f"Preparing download ({label})")
            opts = self._build_opts(job, allow_playlist=allow_playlist, **kwargs)
            try:
                self.log.info(f"[{label}] starting {job.url[:100]}")
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(job.url, download=True)
                    self._collect_files(job, info, ydl)
                used_label = label
                break
            except DownloadCancelled:
                return Outcome(ok=False, error="Cancelled")
            except Exception as exc:
                message = str(exc)
                errors.append(message)
                self.log.warn(f"[{label}] failed: {message[:240]}")
                if job.cancelled():
                    return Outcome(ok=False, error="Cancelled")
                if job.started_downloading:
                    self.log.error("Failure happened after data was downloaded; not retrying")
                    break
                if self._is_fatal_error(message):
                    self.log.error("This video cannot be downloaded; skipping further attempts")
                    break

        if not job.files:
            if job.cancelled():
                return Outcome(ok=False, error="Cancelled")
            if not errors:
                errors.append("No downloadable file was produced")
            error = self._friendly_error(errors[-1])
            self.log.error("All download attempts failed")
            job.emit("Failed", 0)
            return Outcome(ok=False, error=error)

        if not job.title:
            job.title = Path(job.files[0]).stem

        outcome = self._finalize(job)
        if outcome.ok and used_label:
            self.log.info(f"Download finished via '{used_label}': {job.title}")
        return outcome

    def _collect_files(self, job: _Job, info, ydl) -> None:
        if not isinstance(info, dict):
            return
        entries = info.get("entries") if info.get("_type") == "playlist" else [info]
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            if not job.title:
                job.title = (entry.get("title") or "").strip()
            if not job.thumbnail:
                job.thumbnail = entry.get("thumbnail") or ""
            if not job.duration:
                try:
                    job.duration = int(entry.get("duration") or 0)
                except Exception:
                    job.duration = 0

            paths: list[str] = []
            for dl in entry.get("requested_downloads") or []:
                for key in ("filepath", "_filename"):
                    path = dl.get(key)
                    if path and Path(path).exists() and path not in paths:
                        paths.append(path)
            for key in ("filepath", "_filename"):
                path = entry.get(key)
                if path and Path(path).exists() and path not in paths:
                    paths.append(path)
            if not paths:
                try:
                    guessed = ydl.prepare_filename(entry)
                    if guessed and Path(guessed).exists():
                        paths.append(guessed)
                except Exception:
                    pass
            if not paths:
                media_id = entry.get("id")
                if media_id:
                    for candidate in self.cfg.output_path.glob(f"*{media_id}*"):
                        if candidate.is_file() and candidate.suffix.lower() in (
                            ".mp4", ".mkv", ".webm", ".mov", ".ts", ".m4v",
                            ".mp3", ".m4a", ".opus", ".webm",
                        ):
                            paths.append(str(candidate))
            for path in paths:
                if path not in job.files:
                    job.files.append(path)

    # ------------------------------------------------------------------ finalize
    def _finalize(self, job: _Job) -> Outcome:
        playable: list[str] = []
        warnings: list[str] = []
        total = len(job.files)

        for index, raw_path in enumerate(list(job.files), start=1):
            if job.cancelled():
                return Outcome(ok=False, error="Cancelled")
            path = Path(raw_path)
            if not path.exists():
                continue
            if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".json", ".txt", ".vtt", ".srt"):
                continue
            label = "Converting to MP4" if total == 1 else f"Converting file {index}/{total} to MP4"
            job.emit(label, 99.0, downloaded=job.done_bytes, total=job.total_all)
            ok, final_path, message = ffmpeg_utils.ensure_mp4(
                self.ffmpeg,
                path,
                on_status=job.say,
                cancel_event=job.cancel,
                keep_original=self.cfg.keep_original_format,
                temp_dir=self._temp_dir(),
            )
            if job.cancelled():
                self.log.info("Download cancelled during post-processing")
                return Outcome(ok=False, error="Cancelled")
            if ok:
                final_path = self._tidy_name(final_path)
                playable.append(str(final_path))
                if message:
                    warnings.append(message)
            else:
                warnings.append(f"{path.name}: {message}")
                self.log.error(f"Post-processing failed for {path.name}: {message}")

        if not playable:
            return Outcome(
                ok=False,
                title=job.title,
                thumbnail=job.thumbnail,
                duration=job.duration,
                error="Downloaded data could not be turned into a playable file. "
                      + (warnings[0] if warnings else ""),
            )

        if len(playable) == 1:
            job.title = job.title or Path(playable[0]).stem

        job.emit("Complete", 100.0, downloaded=job.done_bytes, total=job.total_all)
        return Outcome(
            ok=True,
            title=job.title,
            thumbnail=job.thumbnail,
            duration=job.duration,
            files=playable,
            warning=" ".join(dict.fromkeys(warnings))[:400],
        )

    # ---------------------------------------------------------- generic embeds
    def _fetch_page(
        self,
        url: str,
        headers: dict | None = None,
        job: _Job | None = None,
        timeout: int = 45,
    ):
        """GET an HTML page, retrying with a browser TLS fingerprint.

        Some hosts reset plain ``requests`` connections while a browser-like
        TLS handshake (curl_cffi) gets through.  Returns the response, or None
        when every attempt failed.
        """
        request_headers = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if headers:
            request_headers.update(headers)
        attempts = max(1, min(int(self.cfg.retry_attempts or 1), 2))
        for attempt in range(attempts):
            if job is not None and job.cancelled():
                return None
            try:
                response = requests.get(url, headers=request_headers, timeout=timeout)
                response.raise_for_status()
                return response
            except Exception as exc:
                self.log.debug(f"Page fetch failed ({url[:80]}): {str(exc)[:160]}")
            if cffi_requests is not None and not (job is not None and job.cancelled()):
                target = self.cfg.impersonate_target or "chrome"
                try:
                    response = cffi_requests.get(
                        url, headers=request_headers, timeout=timeout, impersonate=target
                    )
                    response.raise_for_status()
                    self.log.debug(
                        f"Page fetched with {target} TLS impersonation: {url[:80]}"
                    )
                    return response
                except Exception as exc:
                    self.log.debug(
                        f"Impersonated page fetch failed ({url[:80]}): {str(exc)[:160]}"
                    )
            if attempt + 1 < attempts:
                time.sleep(0.4 * (attempt + 1))
        return None

    def _post_form(self, url: str, data: dict, headers: dict, timeout: int = 30):
        """POST a form, falling back to curl_cffi when plain requests fails."""
        try:
            response = requests.post(url, data=data, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except Exception as exc:
            self.log.debug(f"Form POST failed ({url[:80]}): {str(exc)[:160]}")
        if cffi_requests is not None:
            target = self.cfg.impersonate_target or "chrome"
            try:
                response = cffi_requests.post(
                    url, data=data, headers=headers, timeout=timeout, impersonate=target
                )
                response.raise_for_status()
                return response
            except Exception as exc:
                self.log.debug(
                    f"Impersonated form POST failed ({url[:80]}): {str(exc)[:160]}"
                )
        return None

    @staticmethod
    def _dooplay_player_info(html_text: str) -> tuple[str, str, list[int]] | None:
        """Detect DooPlay-style AJAX players.

        These themes leave the player boxes empty and load the real iframe
        from wp-admin/admin-ajax.php (action=get_player_contents) in the
        browser.  Returns ``(ajax_url, post_id, mirror_numbers)`` or ``None``.
        """
        if "get_player_contents" not in html_text:
            return None
        match = re.search(
            r"action\s*:\s*['\"]get_player_contents['\"]\s*,\s*a\s*:\s*['\"](\d+)['\"]",
            html_text,
        )
        if not match:
            for pattern in (
                r'name\s*=\s*["\']idpost["\'][^>]*?value\s*=\s*["\'](\d+)["\']',
                r'value\s*=\s*["\'](\d+)["\'][^>]*?name\s*=\s*["\']idpost["\']',
                r'data-post-id\s*=\s*["\'](\d+)["\']',
                r'data-post\s*=\s*["\'](\d+)["\']',
            ):
                match = re.search(pattern, html_text, re.IGNORECASE)
                if match:
                    break
        if not match:
            return None
        post_id = match.group(1)
        ajax_match = re.search(
            r'["\'](https?://[^"\'\s<>]+/wp-admin/admin-ajax\.php)["\']', html_text
        )
        ajax_url = (
            unescape(ajax_match.group(1)) if ajax_match else "/wp-admin/admin-ajax.php"
        )
        mirrors: list[int] = []
        for pattern in (
            r'href\s*=\s*["\']#option-(\d+)["\']',
            r'id\s*=\s*["\']option-(\d+)["\']',
        ):
            for value in re.findall(pattern, html_text, re.IGNORECASE):
                number = int(value)
                if number not in mirrors:
                    mirrors.append(number)
        return ajax_url, post_id, mirrors or [1, 2, 3, 4, 5]

    def _ajax_player_urls(
        self, page_url: str, html_text: str, job: _Job | None = None
    ) -> list[str]:
        """Ask a DooPlay player for its mirror iframes."""
        info = self._dooplay_player_info(html_text)
        if not info:
            return []
        ajax_url, post_id, mirrors = info
        ajax_url = urljoin(page_url, ajax_url)
        parsed = urlparse(page_url)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": page_url,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        if parsed.scheme and parsed.netloc:
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"

        found: list[str] = []
        for number in mirrors[:6]:
            if job is not None and job.cancelled():
                break
            response = self._post_form(
                ajax_url,
                {"action": "get_player_contents", "a": post_id, "i": str(number)},
                headers,
            )
            if response is None:
                continue
            try:
                payload = response.json()
            except Exception as exc:
                self.log.debug(
                    f"AJAX player mirror {number} returned no JSON: {str(exc)[:120]}"
                )
                continue
            fragments: list[str] = []
            if isinstance(payload, list):
                fragments = [item for item in payload if isinstance(item, str)]
            elif isinstance(payload, str):
                fragments = [payload]
            elif isinstance(payload, dict):
                fragments = [item for item in payload.values() if isinstance(item, str)]
            added = 0
            for fragment in fragments:
                for url in self._find_embed_urls(fragment, page_url, scan_scripts=False):
                    if url not in found:
                        found.append(url)
                        added += 1
            if added:
                self.log.info(f"AJAX player mirror {number} found {added} player URL(s)")
        return found

    def _generic_embed_fallback(self, job: _Job) -> Outcome | None:
        """Last resort for sites whose player is loaded dynamically.

        Reads the page, resolves AJAX/iframe players (DooPlay themes, embedded
        players, schema.org VideoObject metadata), then downloads the player
        URL (or the direct media URL) through yt-dlp.
        """
        job.say("Looking for the embedded player...")
        response = self._fetch_page(
            job.url,
            headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": job.url,
            },
            job=job,
        )
        if response is None:
            self.log.debug("Embed fallback page fetch failed for every client")
            return None
        if job.cancelled():
            return Outcome(ok=False, error="Cancelled")
        html_text = response.text

        title = self._page_title(html_text) or job.title
        is_ajax_player = self._dooplay_player_info(html_text) is not None
        candidates = self._ajax_player_urls(job.url, html_text, job)
        # A DooPlay page also lists other episodes' media URLs; only trust the
        # real player boxes and structured metadata there, not a page-wide
        # media scan that would grab a random "related" video.
        for url in self._find_embed_urls(
            html_text, job.url, scan_scripts=not is_ajax_player
        ):
            if url not in candidates:
                candidates.append(url)
        if not candidates:
            self.log.debug("Embed fallback found no player URL")
            return None

        # Player URLs often carry generic file names ("480p.h264", "video");
        # name the saved file after the page title instead.
        embed_outtmpl = self._embed_outtmpl(title)
        for target in candidates[:6]:
            if job.cancelled():
                return Outcome(ok=False, error="Cancelled")
            self.log.info(f"Trying embedded player: {target[:140]}")
            job.say("Downloading from the embedded player...")
            sub = _Job(
                url=target,
                platform=detect_platform(target),
                cancel=job.cancel,
                progress=job.progress,
                status=job.status,
            )
            sub.title = title
            sub.thumbnail = job.thumbnail
            # Dailymotion rejects the player request when a foreign Referer is
            # attached; only send one to embed hosts that actually need it.
            headers = {"User-Agent": USER_AGENT}
            if "dailymotion.com" not in target:
                headers["Referer"] = job.url
            opts = self._build_opts(
                sub,
                allow_playlist=False,
                use_impersonate=False,
                extra_headers=headers,
                outtmpl=embed_outtmpl,
            )
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(target, download=True)
                    self._collect_files(sub, info, ydl)
            except DownloadCancelled:
                return Outcome(ok=False, error="Cancelled")
            except Exception as exc:
                self.log.debug(f"Embedded player failed ({target[:80]}): {str(exc)[:180]}")
                continue
            if not sub.files:
                continue
            job.files = sub.files
            job.title = sub.title or title
            job.thumbnail = sub.thumbnail or job.thumbnail
            job.duration = sub.duration or job.duration
            self.log.info(f"Embedded player worked: {target[:100]}")
            return self._finalize(job)
        return None

    @staticmethod
    def _embed_outtmpl(title: str) -> str | None:
        """Use the page title as the file name for embedded-player downloads."""
        title = (title or "").strip()
        if not title:
            return None
        # No [%(id)s] here: yt-dlp's generic extractor uses the URL tail
        # (including query strings) as the id for direct media links.
        return f"{title.replace('%', '%%')}.%(ext)s"

    @staticmethod
    def _json_ld_urls(html_text: str) -> list[str]:
        """Main video/embed URLs published in schema.org JSON-LD blocks."""
        found: list[str] = []

        def collect(node) -> None:
            if isinstance(node, list):
                for item in node:
                    collect(item)
                return
            if not isinstance(node, dict):
                return
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if any(
                str(kind).lower() in ("videoobject", "movie", "clip")
                for kind in types
                if kind
            ):
                for key in ("contentUrl", "embedUrl"):
                    value = node.get(key)
                    if (
                        isinstance(value, str)
                        and value.startswith(("http://", "https://"))
                        and value not in found
                    ):
                        found.append(value)
            for key in ("@graph", "video", "mainEntity"):
                if key in node:
                    collect(node[key])

        for block in re.findall(
            r'<script[^>]+type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html_text,
            re.IGNORECASE | re.DOTALL,
        ):
            try:
                data = json.loads(block.strip())
            except Exception:
                continue
            collect(data)
        return found

    @staticmethod
    def _find_embed_urls(
        html_text: str, base_url: str, scan_scripts: bool = True
    ) -> list[str]:
        found: list[str] = []
        raw_urls: list[str] = []
        # Structured metadata names the main video even when the player itself
        # is built by JavaScript or lives behind lazy-loaded tags.
        raw_urls += Downloader._json_ld_urls(html_text)
        # Only player tags; scanning the whole page would also pick up
        # lazy-loaded scripts and stylesheets (e.g. jquery.min.js).
        for tag in re.findall(r"<(?:iframe|video|source)\b[^>]*>", html_text, re.IGNORECASE):
            for attr in ("data-litespeed-src", "data-video-src", "data-src", "src"):
                match = re.search(
                    rf"{attr}\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))",
                    tag,
                    re.IGNORECASE,
                )
                if not match:
                    continue
                value = next((group for group in match.groups() if group), "").strip()
                if value and value.lower() not in ("about:blank", "#"):
                    raw_urls.append(value)
        raw_urls += [
            f"https://www.dailymotion.com/video/{video_id}"
            for video_id in re.findall(
                r"https?://(?:www\.|geo\.)?dailymotion\.com/"
                r"(?:player/[^\"'\s<>]*?video=|embed/video/|video/)([A-Za-z0-9]+)",
                html_text,
                re.IGNORECASE,
            )
        ]
        if not raw_urls and scan_scripts:
            # No iframe/HTML5 player: fall back to media URLs written into the
            # page scripts (common on adult tubes with a custom player).
            text = html_text.replace("\\/", "/")
            raw_urls = re.findall(
                r"https?://[^\s\"'<>\\]+?\.(?:m3u8|mp4)(?:\?[^\s\"'<>\\]*)?",
                text,
                re.IGNORECASE,
            )
        # Try real player/embed URLs before ad iframes.
        raw_urls.sort(
            key=lambda value: 0
            if re.search(r"player|embed|video|stream", value, re.IGNORECASE)
            else 1
        )
        for raw in raw_urls:
            raw = unescape(str(raw)).strip().strip("\"'")
            if not raw:
                continue
            if raw.startswith("//"):
                raw = "https:" + raw
            elif raw.startswith("/"):
                raw = urljoin(base_url, raw)
            if not raw.startswith(("http://", "https://")):
                continue
            dailymotion = re.search(
                r"(?:video=|embed/video/|/video/)([A-Za-z0-9]+)", raw
            )
            if dailymotion and "dailymotion.com" in raw:
                raw = f"https://www.dailymotion.com/video/{dailymotion.group(1)}"
            if raw not in found:
                found.append(raw)
        return found

    # -------------------------------------------------------------- PornHub extra
    def _pornhub_fallback(self, job: _Job) -> Outcome:
        """Scrape the page for a media URL and hand that URL to yt-dlp."""
        job.say("Reading PornHub page...")
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.pornhub.com/",
        }
        session = requests.Session()
        session.headers.update(headers)
        cookies_file = (self.cfg.cookies_file or "").strip()
        if cookies_file and Path(cookies_file).exists():
            try:
                from http.cookiejar import MozillaCookieJar

                jar = MozillaCookieJar(cookies_file)
                jar.load(ignore_discard=True, ignore_expires=True)
                session.cookies.update(jar)
                self.log.info("Loaded cookies.txt for the PornHub fallback")
            except Exception as exc:
                self.log.warn(f"cookies.txt could not be read: {exc}")
        elif self._cookie_browser():
            try:
                from yt_dlp.cookies import extract_cookies_from_browser

                jar = extract_cookies_from_browser(self._cookie_browser())
                session.cookies.update(jar)
                self.log.info(f"Loaded cookies from {self._cookie_browser()} for PornHub fallback")
            except Exception as exc:
                self.log.warn(f"Cookie load skipped: {exc}")

        try:
            response = session.get(job.url, timeout=45)
            response.raise_for_status()
        except Exception as exc:
            return Outcome(ok=False, error=f"Could not open PornHub page: {exc}")

        media = self._extract_media_definitions(response.text)
        if not media:
            return Outcome(
                ok=False,
                error="PornHub page did not expose a video stream. Open the video in "
                      "your browser first, then retry.",
            )

        title = self._page_title(response.text) or "PornHub video"
        quality = self.cfg.default_quality

        hls = [m for m in media if str(m.get("videoUrl", "")).find(".m3u8") >= 0]
        mp4s = []
        for item in media:
            url = str(item.get("videoUrl") or "")
            if not url or ".m3u8" in url:
                continue
            try:
                q = int(str(item.get("quality", "")).strip())
            except Exception:
                q = 0
            mp4s.append((q, url))
        mp4s.sort(key=lambda pair: pair[0], reverse=True)
        mp4s = [pair for pair in mp4s if pair[0] <= quality] or mp4s

        target = (hls[0]["videoUrl"] if hls else (mp4s[0][1] if mp4s else ""))
        if not target:
            return Outcome(ok=False, error="No usable video URL found on the page")
        target = target.replace("\\/", "/")
        if target.startswith("//"):
            target = "https:" + target
        elif target.startswith("/"):
            target = urljoin(job.url, target)

        cookie_header = "; ".join(f"{c.name}={c.value}" for c in session.cookies)
        extra_headers = {
            "User-Agent": headers["User-Agent"],
            "Referer": "https://www.pornhub.com/",
        }
        if cookie_header:
            extra_headers["Cookie"] = cookie_header

        self.log.info(f"PornHub fallback media URL: {target[:120]}")
        job.say("Downloading stream...")
        job.title = title
        job.thumbnail = ""

        opts = self._build_opts(
            job,
            use_cookies=False,
            use_impersonate=False,
            extra_headers=extra_headers,
            allow_playlist=False,
        )
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=True)
                self._collect_files(job, info, ydl)
        except DownloadCancelled:
            return Outcome(ok=False, error="Cancelled")
        except Exception as exc:
            self.log.warn(f"PornHub fallback failed: {exc}")
            return Outcome(ok=False, error=f"Stream download failed: {str(exc)[:200]}")

        if not job.files:
            return Outcome(ok=False, error="Stream download produced no file")
        job.title = title
        return self._finalize(job)

    @staticmethod
    def _extract_media_definitions(html: str) -> list[dict]:
        anchor = html.find("mediaDefinitions")
        if anchor < 0:
            return []
        start = html.find("[", anchor)
        if start < 0:
            return []
        try:
            data, _ = json.JSONDecoder().raw_decode(html[start:])
        except Exception:
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict) and item.get("videoUrl")]

    @staticmethod
    def _page_title(html: str) -> str:
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if not match:
            return ""
        title = re.sub(r"\s+", " ", unescape(match.group(1))).strip()
        title = title.split(" - Pornhub")[0].split(" | ")[0]
        return title[:150]

    # --------------------------------------------------------------------- Hanime
    def _download_hanime(self, job: _Job) -> Outcome:
        slug = self._parse_hanime_slug(job.url)
        if not slug:
            return Outcome(ok=False, error="Invalid Hanime URL (expected /videos/hentai/<name>)")

        job.say("Fetching Hanime video info...")
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://hanime.tv/",
            "Accept": "application/json",
        }
        data = self._fetch_hanime_data(slug, headers)
        if not data:
            self.log.warn("Hanime API unavailable, trying yt-dlp fallback")
            job.say("Trying generic extractor...")
            return self._download_ytdlp(job)

        video_info = data.get("hentai_video") or {}
        title = (video_info.get("name") or slug).strip()
        job.title = title
        thumbnail = video_info.get("poster_url") or ""
        job.thumbnail = thumbnail if str(thumbnail).startswith("http") else ""

        dl_url = data.get("dl_url") or ""
        if not dl_url:
            return Outcome(ok=False, title=title, error="Hanime API returned no download URL")

        file_id = dl_url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        if not file_id:
            return Outcome(ok=False, title=title, error="Could not parse Pixeldrain file id")

        api_url = f"https://pixeldrain.com/api/file/{file_id}"
        job.say(f"Downloading {title}")
        ok, final_path, message = self._stream_to_file(
            job, api_url, title, headers, suffix=".mp4"
        )
        if not ok:
            return Outcome(ok=False, title=title, error=message or "Download failed")

        ok2, final_path2, message2 = ffmpeg_utils.ensure_mp4(
            self.ffmpeg, final_path, on_status=job.say, cancel_event=job.cancel,
            keep_original=self.cfg.keep_original_format,
            temp_dir=self._temp_dir(),
        )
        if not ok2:
            return Outcome(ok=False, title=title, error=message2)

        job.emit("Complete", 100.0, downloaded=job.done_bytes, total=job.total_all)
        return Outcome(
            ok=True,
            title=title,
            thumbnail=job.thumbnail,
            duration=0,
            files=[str(final_path2)],
            warning=message2 or "",
        )

    @staticmethod
    def _parse_hanime_slug(url: str) -> str | None:
        for marker in ("/videos/hentai/", "/hentai/"):
            if marker in url:
                slug = url.split(marker, 1)[1].split("?")[0].split("#")[0].strip("/")
                if slug:
                    return slug
        return None

    def _fetch_hanime_data(self, slug: str, headers: dict) -> dict | None:
        ids = [slug]
        try:
            page = requests.get(
                f"https://hanime.tv/videos/hentai/{slug}",
                headers={"User-Agent": USER_AGENT},
                timeout=20,
            )
            if page.status_code == 200:
                match = re.search(r'"video_id"\s*:\s*(\d+)', page.text)
                if match and match.group(1) != slug:
                    ids.insert(0, match.group(1))
        except Exception as exc:
            self.log.debug(f"Hanime page fetch failed: {exc}")

        for base in HANIME_API_BASES:
            for video_id in ids:
                try:
                    response = requests.get(
                        f"{base}/api/v8/video?id={video_id}", headers=headers, timeout=20
                    )
                    if response.status_code != 200:
                        continue
                    payload = response.json()
                    if isinstance(payload, dict) and (
                        payload.get("dl_url") or payload.get("hentai_video")
                    ):
                        return payload
                except Exception as exc:
                    self.log.debug(f"Hanime API {base}: {exc}")
        return None

    def _stream_to_file(
        self,
        job: _Job,
        url: str,
        title: str,
        headers: dict,
        suffix: str = ".mp4",
    ) -> tuple[bool, Path, str]:
        """Download a single direct file with resume + progress."""
        cfg = self.cfg
        final_path = unique_path(cfg.output_path, title, suffix)
        part_path = self._temp_dir() / (final_path.name + ".part")
        attempts = max(1, cfg.retry_attempts)

        for attempt in range(1, attempts + 1):
            if job.cancelled():
                return False, final_path, "Cancelled"
            try:
                existing = part_path.stat().st_size if part_path.exists() else 0
                req_headers = dict(headers)
                if existing:
                    req_headers["Range"] = f"bytes={existing}-"
                    job.say(f"Resuming at {human_bytes(existing)}")
                with requests.get(
                    url, headers=req_headers, stream=True, timeout=(20, 120)
                ) as response:
                    if response.status_code == 416:
                        part_path.unlink(missing_ok=True)
                        continue
                    response.raise_for_status()
                    content_type = (response.headers.get("Content-Type") or "").lower()
                    if "text/html" in content_type or "application/json" in content_type:
                        return False, final_path, "Server returned a web page instead of a video"

                    try:
                        content_length = int(response.headers.get("Content-Length") or 0)
                    except Exception:
                        content_length = 0

                    if existing and response.status_code == 206:
                        mode = "ab"
                        downloaded = existing
                        total = content_length + existing if content_length else 0
                    else:
                        mode = "wb"
                        downloaded = 0
                        existing = 0
                        total = content_length

                    job.total_all = total
                    with part_path.open(mode) as fh:
                        for chunk in response.iter_content(chunk_size=256 * 1024):
                            if job.cancelled():
                                raise DownloadCancelled("Cancelled by user")
                            if not chunk:
                                continue
                            fh.write(chunk)
                            downloaded += len(chunk)
                            job.done_bytes = downloaded
                            percent = (downloaded / total * 100) if total else 0
                            job.emit(
                                "Downloading",
                                min(percent, 99.0) if total else 0,
                                speed=None,
                                downloaded=downloaded,
                                total=total,
                            )
                    if total and downloaded < total * 0.98:
                        raise IOError(
                            f"Incomplete download ({human_bytes(downloaded)} of {human_bytes(total)})"
                        )
                move_file(part_path, final_path)
                return True, final_path, ""
            except DownloadCancelled:
                part_path.unlink(missing_ok=True)
                return False, final_path, "Cancelled"
            except Exception as exc:
                self.log.warn(f"Direct download attempt {attempt}/{attempts} failed: {exc}")
                if attempt < attempts:
                    time.sleep(min(2 ** attempt, 8))
        return False, final_path, "Download failed after several attempts"
