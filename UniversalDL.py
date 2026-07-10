import sys, os, re, json, socket, time, threading, queue, ctypes, shutil
from pathlib import Path
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from dataclasses import dataclass

import pyperclip
import keyboard
import requests as req_lib

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QComboBox, QLabel, QProgressBar,
    QTextEdit, QFileDialog, QCheckBox, QGroupBox, QTabWidget,
    QSpinBox, QMessageBox, QListWidget, QListWidgetItem, QDialog,
    QPlainTextEdit, QFrame, QSizePolicy
)
from PySide6.QtCore import Qt, QThread, Signal, Slot, QUrl, QTimer, QSize, QObject
from PySide6.QtGui import QFont, QTextCursor, QColor, QDesktopServices

from platformdirs import user_downloads_dir

INSTALLED = {}
try:
    import yt_dlp
    from yt_dlp.networking.impersonate import ImpersonateTarget
    INSTALLED["yt_dlp"] = True
except ImportError:
    INSTALLED["yt_dlp"] = False

try:
    from pytubefix import YouTube
    INSTALLED["pytubefix"] = True
except ImportError:
    INSTALLED["pytubefix"] = False

try:
    import instaloader
    INSTALLED["instaloader"] = True
except ImportError:
    INSTALLED["instaloader"] = False

SUPPORTED_COOKIE_BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "chromium", "vivaldi", "whale", ""]
IMPERSONATE_MAP = {
    "firefox": "firefox", "chrome": "chrome", "edge": "edge",
    "brave": "chrome", "opera": "chrome", "chromium": "chrome",
    "vivaldi": "chrome", "whale": "chrome", "": "firefox",
}

@dataclass
class Config:
    output_dir: str = ""
    max_concurrent: int = 2
    default_quality: int = 1080
    retry_attempts: int = 3
    hotkey: str = "ctrl+alt+d"
    browser_for_cookies: str = "firefox"
    enable_hanime: bool = True
    queue_persistence: bool = True
    download_timeout: int = 3600
    speed_limit: str = ""
    segments_concurrent: int = 3

    def __post_init__(self):
        if not self.output_dir:
            self.output_dir = str(Path(user_downloads_dir() or "D:/download") / "UniversalDL")

    @property
    def impersonate_target(self):
        return IMPERSONATE_MAP.get(self.browser_for_cookies, "firefox")

def _config_path():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent / "config.json"
    return Path(__file__).parent / "config.json"

def load_config():
    cfg_file = _config_path()
    if cfg_file.exists():
        try:
            with open(cfg_file, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                valid = {k: v for k, v in data.items() if k in Config.__dataclass_fields__}
                cfg = Config(**valid)
                print(f"[Config] Loaded from {cfg_file}: speed={cfg.speed_limit!r}, browser={cfg.browser_for_cookies!r}")
                return cfg
        except Exception as e:
            print(f"[Config] Load error: {e}")
    print(f"[Config] No config at {cfg_file}, using defaults")
    return Config()

def save_config(cfg):
    cfg_file = _config_path()
    try:
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump(cfg.__dict__, f, indent=2)
        print(f"[Config] Saved to {cfg_file}: speed={cfg.speed_limit!r}")
    except Exception as e:
        print(f"[Config] Save error: {e}")

config = load_config()
OUTPUT_DIR = Path(config.output_dir)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
QUEUE_BACKUP = OUTPUT_DIR / "queue_backup.json"

DOWNLOAD_QUEUE = queue.Queue()
queued_urls = set()
queued_lock = threading.Lock()
pause_event = threading.Event()
pause_event.set()
active_downloads = {}
active_lock = threading.Lock()
cancel_events = {}
completed_lock = threading.Lock()
queue_snapshot = []
snapshot_lock = threading.Lock()
log_buffer = []
log_buffer_lock = threading.Lock()
MAX_LOG_BUFFER = 2000

def has_ffmpeg():
    for prog in ["ffmpeg", "ffmpeg.exe"]:
        for path in os.environ.get("PATH", "").split(os.pathsep):
            if os.path.exists(os.path.join(path, prog)):
                return True
    shim = Path(__file__).parent / "ffmpeg.exe"
    return shim.exists()

FFMPEG_AVAILABLE = has_ffmpeg()

def is_aria2c_available():
    return shutil.which("aria2c") is not None

def log(msg, level="INFO"):
    timestamp = datetime.now().strftime('%H:%M:%S')
    formatted = f"[{timestamp}] [{level}] {msg}"
    print(formatted, flush=True)
    with log_buffer_lock:
        log_buffer.append(formatted)
        if len(log_buffer) > MAX_LOG_BUFFER:
            log_buffer.pop(0)

def log_error(msg): log(msg, "ERROR")
def log_warn(msg):  log(msg, "WARN")
def log_debug(msg): log(msg, "DEBUG")

def _short_url(url, max_len=55):
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.replace("www.", "")
        path = (parsed.path or "/") + ("?" + parsed.query[:20] if parsed.query else "")
        if len(path) > 25:
            path = path[:22] + "..."
        short = f"{domain}{path}"
        return short[:max_len] + "..." if len(short) > max_len else short
    except Exception:
        return url[:max_len]

def detect_platform(url):
    if not url:
        return "unknown"
    domain = urlparse(url).netloc.lower()
    if any(d in domain for d in ["youtube.com", "youtu.be", "m.youtube.com"]):
        return "youtube"
    if "instagram.com" in domain:
        return "instagram"
    if any(d in domain for d in ["pornhub.com", "pornhubpremium.com"]):
        return "pornhub"
    if "hanime.tv" in url.lower():
        return "hanime"
    return "other"

def release_modifiers():
    try:
        for k in ('ctrl', 'shift', 'alt', 'windows'):
            keyboard.release(k)
    except Exception:
        pass

def get_current_tab_url():
    backup = ""
    try:
        backup = pyperclip.paste()
    except Exception:
        pass

    def _try_combo(combo):
        try:
            release_modifiers()
            time.sleep(0.15)
            keyboard.press_and_release(combo)
            time.sleep(0.45)
            keyboard.press_and_release("ctrl+c")
            time.sleep(0.25)
            keyboard.press_and_release("esc")
            time.sleep(0.15)
            result = pyperclip.paste().strip()
            return result if result.startswith("http") else None
        except Exception as e:
            log_error(f"URL combo {combo} error: {e}")
            return None

    for combo in ("ctrl+l", "alt+d"):
        url = _try_combo(combo)
        if url:
            log(f"URL captured via {combo}: {url[:80]}")
            try:
                if backup and backup.strip().startswith("http"):
                    pyperclip.copy(backup)
            except Exception:
                pass
            return url

    try:
        if backup and backup.strip().startswith("http"):
            log(f"Falling back to clipboard URL: {backup[:80]}")
            return backup.strip()
    except Exception:
        pass
    log_warn("Could not capture URL from browser")
    return None

class YtdlpLogger:
    def debug(self, msg):
        if msg.strip():
            log_debug(msg.strip()[:300])
    def info(self, msg):
        if msg.strip():
            log(msg.strip()[:300])
    def warning(self, msg):
        if msg.strip():
            log_warn(msg.strip()[:300])
    def error(self, msg):
        if msg.strip():
            log_error(msg.strip()[:300])

ytdlp_logger = YtdlpLogger()

# ---------- Hanime ----------
class HanimeVideo:
    def __init__(self, json_data):
        hv = json_data.get("hentai_video", {})
        self.title = hv.get("name", "unknown")
        self.slug  = hv.get("slug", "video")
        self.sources = {}
        manifest = json_data.get("videos_manifest", {})
        for server in manifest.get("servers", []):
            server_name = server.get("name", "")
            for stream in server.get("streams", []):
                url    = stream.get("url")
                height = stream.get("height", 0)
                if url:
                    self.sources[f"{server_name}-{height}"] = {"url": url, "height": height}

    @staticmethod
    def from_slug(slug):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
        }
        api_bases = [
            "https://guest.freeanimehentai.net",
            "https://cached.freeanimehentai.net",
            "https://hanime.tv",
        ]
        ids_to_try = [slug]
        try:
            page = req_lib.get(f"https://hanime.tv/videos/hentai/{slug}", headers=headers, timeout=15)
            if page.status_code == 200:
                m = re.search(r'"video_id"\s*:\s*(\d+)', page.text)
                if m and m.group(1) != slug:
                    ids_to_try.insert(0, m.group(1))
        except Exception:
            pass
        for base in api_bases:
            for vid_id in ids_to_try:
                try:
                    r = req_lib.get(f"{base}/api/v8/video?id={vid_id}", headers=headers, timeout=15)
                    if r.status_code == 200:
                        return HanimeVideo(r.json())
                except Exception:
                    continue
        msg = f"Hanime API unreachable (tried {len(api_bases)} endpoints with {len(ids_to_try)} ids)"
        raise Exception(msg)

    def get_best_source(self, max_res=1080):
        best, best_h = None, 0
        for data in self.sources.values():
            h = int(data.get("height", 0))
            if h <= max_res and h > best_h:
                best, best_h = data["url"], h
        if not best and self.sources:
            for data in self.sources.values():
                h = int(data.get("height", 0))
                if h > best_h:
                    best, best_h = data["url"], h
        return best

def parse_hanime_url(url):
    for pattern in ("/hentai/", "/videos/"):
        if pattern in url:
            parts = url.split(pattern)
            if len(parts) > 1:
                slug = parts[1].strip("/").split("?")[0].split("#")[0]
                if slug:
                    return slug
    return None

# ---------- Download Engines ----------
def run_ytdlp_download(url, status_callback=None, cancel_event=None):
    def _make_imp(s):
        try:
            return ImpersonateTarget.from_str(s)
        except Exception:
            return ImpersonateTarget("chrome")

    impersonate = _make_imp(config.impersonate_target)
    use_aria2c = is_aria2c_available()
    dl_temp_dir = OUTPUT_DIR / f".temp_{int(time.time() * 1000)}_{os.urandom(4).hex()}"
    dl_temp_dir.mkdir(parents=True, exist_ok=True)

    # Pre-extract total size for aria2c progress monitoring
    _expected_total = 0
    _expected_title = ""

    def _qf():
        q = config.default_quality
        if q and q < 2160:
            return f"best[height<={q}]/best"
        return "best"

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "logger": ytdlp_logger,
                               "remote_components": ["ejs:github"],
                               "format": _qf(), "skip_download": True}) as _ydl:
            _info = _ydl.extract_info(url, download=False)
        if isinstance(_info, dict):
            if _info.get("_type") == "playlist" and _info.get("entries"):
                _info = _info["entries"][0]
            _expected_total = _info.get("filesize") or _info.get("filesize_approx") or 0
            _expected_title = _info.get("title", "") or ""
    except Exception:
        pass

    # Remove stale output file so yt-dlp doesn't treat it as already-downloaded
    if _expected_title:
        for f in OUTPUT_DIR.iterdir():
            if _expected_title in f.name and f.is_file():
                log(f"Removing stale file: {f.name}")
                f.unlink(missing_ok=True)

    def build_base_opts(format_str, use_cookies=True, client_override=None,
                        impersonate_override=None, with_aria2c=False, with_impersonate=True):
        opts = {
            "outtmpl":              str(dl_temp_dir / "%(id)s.%(ext)s"),
            "no_playlist":          True,
            "quiet":                False,
            "no_warnings":          False,
            "extract_flat":         False,
            "retries":              config.retry_attempts,
            "fragment_retries":     10,
            "continuedl":           True,
            "noprogress":           False,
            "socket_timeout":       30,
            "hls_use_mpegts":       True,
            "logger":               ytdlp_logger,
            "format":               format_str,
            "abort_on_error":       False,
            "buffersize":           8192,
            "remote_components":    ["ejs:github"],
        }
        if with_aria2c:
            opts["external_downloader"] = "aria2c"
            sc = min(config.segments_concurrent, 16)
            opts["external_downloader_args"] = {
                "default": [
                    f"-x{sc}", f"-s{sc}", "-k2M",
                    "--min-split-size=1M",
                    "--file-allocation=none",
                    "--allow-overwrite=true",
                    "--console-log-level=error",
                ]}
        else:
            opts["concurrent_fragments"] = config.segments_concurrent
            opts["http_chunk_size"] = 52428800
            opts["http_chunk_size"] = 52428800
            if with_impersonate:
                imp = _make_imp(impersonate_override) if impersonate_override else impersonate
                opts["impersonate"] = imp
        if use_cookies and config.browser_for_cookies:
            opts["cookiesfrombrowser"] = (config.browser_for_cookies,)
        if config.speed_limit:
            try:
                s = config.speed_limit.upper()
                if s.endswith("M"):
                    opts["ratelimit"] = int(s[:-1]) * 1024 * 1024
                elif s.endswith("K"):
                    opts["ratelimit"] = int(s[:-1]) * 1024
                else:
                    opts["ratelimit"] = int(s)
            except Exception as e:
                log_error(f"Invalid speed limit: {e}")
        if client_override:
            opts["extractor_args"] = {"youtube": {"player_client": [client_override]}}
        return opts

    _aria2c_done_evt = threading.Event()

    def _monitor_bytes():
        try:
            return sum(f.stat().st_size for f in dl_temp_dir.iterdir() if f.is_file())
        except Exception:
            return 0

    def _aria2c_monitor_thread(stop_evt):
        prev_bytes = 0
        prev_time = time.time()
        while not stop_evt.wait(1):
            if cancel_event and cancel_event.is_set():
                os.system("taskkill /f /im aria2c.exe >nul 2>&1")
                break
            if _aria2c_done_evt.is_set():
                break
            current = _monitor_bytes()
            now = time.time()
            elapsed = now - prev_time
            speed = (current - prev_bytes) / elapsed if elapsed > 0 else 0
            prev_bytes, prev_time = current, now
            spd_str = ""
            if speed > 0:
                spd_str = f" @ {speed/1048576:.1f} MB/s" if speed >= 1048576 else f" @ {speed/1024:.1f} KB/s"
            if _expected_total > 0:
                pct = min(current / _expected_total * 100, 99)
                if status_callback:
                    status_callback(f"Downloading{spd_str}", int(pct))
            else:
                downloaded_mb = current / 1048576
                if status_callback:
                    status_callback(f"Downloading {downloaded_mb:.1f}MB{spd_str}", 0)

    def progress_hook(d):
        if cancel_event and cancel_event.is_set():
            raise Exception("CANCELLED_BY_USER")
        if status_callback:
            if d["status"] == "downloading":
                total      = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes", 0)
                percent    = (downloaded / total * 100) if total > 0 else 0
                speed      = d.get("speed", 0)
                spd_str    = ""
                if speed:
                    spd_str = f" @ {speed/1048576:.1f} MB/s" if speed > 1048576 else f" @ {speed/1024:.1f} KB/s"
                status_callback(f"Downloading{spd_str}", percent)
            elif d["status"] == "finished":
                _aria2c_done_evt.set()
                status_callback("Post-processing", 95)
            elif d["status"] == "processing":
                status_callback("Merging/Converting", 98)

    def attempt(opts, label):
        log(f"Trying [{label}]...")
        if status_callback:
            status_callback(f"Trying {label}...", 0)
        opts["progress_hooks"] = [progress_hook]
        aria2c_stop = None
        if opts.get("external_downloader") == "aria2c":
            log(f"Aria2c progress monitor started, total_size={_expected_total}")
            aria2c_stop = threading.Event()
            t = threading.Thread(target=_aria2c_monitor_thread, args=(aria2c_stop,), daemon=True)
            t.start()
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
            return True
        except Exception as e:
            err = str(e)
            if "CANCELLED_BY_USER" in err:
                raise
            log_error(f"[{label}] failed: {err[:200]}")
            if any(x in err for x in ("n challenge", "Only images", "Requested format is not available")):
                return "NSIG"
            return "FAIL"
        finally:
            if aria2c_stop:
                aria2c_stop.set()

    log(f"Starting download: {url}")

    def _cleanup():
        if dl_temp_dir.exists():
            for f in dl_temp_dir.iterdir():
                if f.is_file():
                    name = f.name
                    if _expected_title and f.suffix in (".mp4", ".mkv", ".webm", ".ts"):
                        safe = re.sub(r'[\\/*?:"<>|]', "_", _expected_title)[:80]
                        name = f"{safe}{f.suffix}"
                    dst = OUTPUT_DIR / name
                    try:
                        f.rename(dst)
                    except Exception:
                        shutil.copy2(f, dst)
                        f.unlink()
            shutil.rmtree(dl_temp_dir, ignore_errors=True)

    try:
        if use_aria2c:
            f = _qf()
            r = attempt(build_base_opts(f, with_aria2c=True), "aria2c + Cookies")
            if r is True:
                return True
            r5 = attempt(build_base_opts(f, use_cookies=False, with_aria2c=True), "aria2c No-Cookies")
            if r5 is True:
                return True
        bare = {
            "outtmpl": str(dl_temp_dir / "%(id)s.%(ext)s"),
            "no_playlist": True, "retries": config.retry_attempts,
            "fragment_retries": 2, "continuedl": True, "logger": ytdlp_logger,
            "format": _qf(), "abort_on_error": False,
            "remote_components": ["ejs:github"],
        }
        bare["progress_hooks"] = [progress_hook]
        r6 = attempt(bare, "Bare")
        if r6 is True:
            return True
        f = _qf()
        r = attempt(build_base_opts(f, with_impersonate=True), "Impersonate + Cookies")
        if r is True:
            return True
        if r == "NSIG":
            r3 = attempt(build_base_opts(f"{f}[ext=mp4]/{f}", client_override="tv",
                                         with_impersonate=False), "TV Client")
            if r3 is True:
                return True
            r4 = attempt(build_base_opts(f"{f}[ext=mp4]/{f}", use_cookies=False,
                                         client_override="ios", with_impersonate=False), "iOS Client")
            if r4 is True:
                return True
        log_error("ALL DOWNLOAD METHODS FAILED")
        if status_callback:
            status_callback("Failed - check logs", -1)
        return False
    finally:
        _cleanup()

def hanime_download(url, status_callback=None, cancel_event=None):
    if not config.enable_hanime:
        if status_callback:
            status_callback("Hanime disabled in settings", 0)
        return False
    for attempt_num in range(config.retry_attempts):
        if cancel_event and cancel_event.is_set():
            raise Exception("CANCELLED_BY_USER")
        try:
            slug = parse_hanime_url(url)
            if not slug:
                if status_callback:
                    status_callback("Invalid hanime URL", 0)
                return False
            if status_callback:
                status_callback("Fetching video info...", 5)
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            r = req_lib.get(f"https://guest.freeanimehentai.net/api/v8/video?id={slug}", headers=headers, timeout=15)
            if r.status_code != 200:
                raise Exception(f"API returned {r.status_code}")
            data = r.json()
            dl_url = data.get("dl_url", "")
            if not dl_url:
                raise Exception("No dl_url in API response")
            video_title = data.get("hentai_video", {}).get("name", slug)
            if status_callback:
                status_callback(f"Downloading {video_title} from pixeldrain...", 10)
            file_id = dl_url.rstrip("/").rsplit("/", 1)[-1]
            api_url = f"https://pixeldrain.com/api/file/{file_id}"
            r2 = req_lib.get(api_url, headers=headers, stream=True, timeout=60)
            if r2.status_code != 200:
                raise Exception(f"Pixeldrain API returned {r2.status_code}")
            total_size = int(r2.headers.get("content-length", 0))
            fname = r2.headers.get("x-file-name", f"{slug}.mp4")
            out = OUTPUT_DIR / re.sub(r'[\\/*?:"<>|]', "_", fname)
            dl = 0
            with open(out, "wb") as f:
                for chunk in r2.iter_content(8192):
                    if cancel_event and cancel_event.is_set():
                        raise Exception("CANCELLED_BY_USER")
                    if chunk:
                        f.write(chunk)
                        dl += len(chunk)
                        if total_size and status_callback:
                            pct = int(dl / total_size * 100)
                            status_callback(f"Pixeldrain: {video_title} [{pct}%]", pct)
            log(f"Pixeldrain download complete: {out}")
            if status_callback:
                status_callback("Complete", 100)
            return True
        except Exception as e:
            if "CANCELLED_BY_USER" in str(e):
                raise
            log_error(f"Hanime error (attempt {attempt_num + 1}): {e}")
            if status_callback:
                status_callback(f"Error: {str(e)[:50]}", 0)
        if attempt_num < config.retry_attempts - 1:
            time.sleep(2 ** attempt_num)
    log_error("ALL HANIME DOWNLOAD METHODS FAILED")
    if status_callback:
        status_callback("Failed - check logs", -1)
    return False

def _set_dark_title_bar(widget):
    try:
        DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        hwnd = int(widget.winId())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(ctypes.c_int(1)), ctypes.sizeof(ctypes.c_int)
        )
    except Exception:
        pass

def _try_dump_html(html):
    try:
        dump_path = Path(__file__).parent / "pornhub_debug.html"
        with open(dump_path, "w", encoding="utf-8") as f:
            f.write(html[:50000])
        log(f"Dumped first 50K of page to {dump_path}")
    except Exception:
        pass

def _resolve_cdn_host(url):
    host = urlparse(url).hostname
    try:
        ips = socket.getaddrinfo(host, 443)
        log(f"CDN {host} → {ips[0][4][0]}")
    except Exception:
        log(f"Could not resolve {host}")

def _session_get_retry(session, url, retries=3, timeout=120, cancel_event=None):
    for attempt in range(retries):
        if cancel_event and cancel_event.is_set():
            raise Exception("CANCELLED_BY_USER")
        try:
            return session.get(url, timeout=timeout)
        except req_lib.exceptions.Timeout:
            if attempt < retries - 1:
                log(f"Timeout fetching {url[:80]}, retry {attempt+1}/{retries}")
                time.sleep(2 ** attempt)
                continue
            raise
        except req_lib.exceptions.HTTPError as e:
            if e.response is not None and e.response.status_code in (502, 503, 504) and attempt < retries - 1:
                log(f"CDN error {e.response.status_code}, retry {attempt+1}/{retries}")
                time.sleep(3 ** attempt)
                continue
            raise

def download_pornhub(url, status_callback=None, cancel_event=None):
    if status_callback:
        status_callback("Bypassing yt-dlp — fetching page with requests...", 0)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
        "Accept-Language": "en-US,en;q=0.5",
        "Referer": "https://www.pornhub.com/",
    }
    session = req_lib.Session()
    session.headers.update(headers)

    if config.browser_for_cookies:
        try:
            import browser_cookie3 as bc3
            cookie_jar = getattr(bc3, config.browser_for_cookies, bc3.firefox)()
            session.cookies.update(cookie_jar)
            log(f"Loaded cookies from {config.browser_for_cookies}")
        except Exception as ex:
            log(f"Cookie load skipped: {ex}")

    if cancel_event and cancel_event.is_set():
        raise Exception("CANCELLED_BY_USER")

    log("Fetching PornHub page... (open & play the video in browser if this fails)")
    r = _session_get_retry(session, url, retries=3, timeout=60, cancel_event=cancel_event)
    r.raise_for_status()
    html = r.text

    idx = html.find('mediaDefinitions":')
    if idx == -1:
        log_warn("mediaDefinitions not found in page HTML")
        _try_dump_html(html)
        if status_callback:
            status_callback("No video data - try playing the video in browser first, then retry", -1)
        return False
    idx = html.index('[', idx)
    depth, end = 0, idx
    for i, ch in enumerate(html[idx:], start=idx):
        if ch == '[':
            depth += 1
        elif ch == ']':
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    raw = html[idx:end]
    media = json.loads(raw)
    chosen = None
    for vid in media:
        if vid.get("format") == "hls" and vid.get("videoUrl"):
            chosen = vid
            break
    if not chosen:
        if status_callback:
            status_callback("No HLS video URL found in mediaDefinitions", -1)
        return False

    video_url = chosen["videoUrl"].replace("\\/", "/")
    quality = chosen.get("quality", "unknown")
    log(f"Found video: {quality}p")

    title_match = re.search(r'<title>(.*?)</title>', html, re.DOTALL)
    video_title = re.sub(r'[\\/*?:"<>|]', "_", (title_match.group(1).strip() if title_match else "pornhub_video").split('-')[0].strip())

    if cancel_event and cancel_event.is_set():
        raise Exception("CANCELLED_BY_USER")

    if status_callback:
        status_callback("Fetching HLS master playlist...", 10)
    _resolve_cdn_host(video_url)
    r = _session_get_retry(session, video_url, retries=3, timeout=120, cancel_event=cancel_event)
    r.raise_for_status()
    content = r.text

    base = video_url.rsplit('/', 1)[0]
    best_line = None
    best_res = 0
    target = min(config.default_quality, 2160)
    for line in content.splitlines():
        if line.startswith('#EXT-X-STREAM-INF'):
            res_match = re.search(r'RESOLUTION=(\d+)x(\d+)', line)
            if res_match:
                h = int(res_match.group(2))
                if h <= target and h > best_res:
                    best_res = h
        elif line.startswith('http') and best_res > 0:
            best_line = line
            break
        elif not line.startswith('#') and line.strip():
            best_line = line

    if best_line and not best_line.startswith('http'):
        best_line = base + '/' + best_line
    if not best_line:
        best_line = video_url

    if status_callback:
        status_callback("Downloading HLS stream playlist...", 20)
    if best_line.startswith('http'):
        r2 = _session_get_retry(session, best_line, retries=3, timeout=120, cancel_event=cancel_event)
        r2.raise_for_status()
        seg_content = r2.text
    else:
        seg_content = content

    seg_base = (best_line if best_line.startswith('http') else video_url).rsplit('/', 1)[0]
    seg_urls = []
    for line in seg_content.splitlines():
        if line.startswith('#'):
            continue
        line = line.strip()
        if line:
            seg_urls.append(line if line.startswith('http') else seg_base + '/' + line)

    if not seg_urls:
        if status_callback:
            status_callback("No segments found", -1)
        return False

    log(f"Downloading {len(seg_urls)} segments (sequential)...")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"{video_title}.ts"

    total = len(seg_urls)
    seg_data = {}
    start_time = time.time()
    bytes_downloaded = 0
    speed_lock = threading.Lock()

    seg_limit_bps = 0
    if config.speed_limit:
        try:
            s = config.speed_limit.upper().strip()
            if s.endswith("M"):
                seg_limit_bps = int(float(s[:-1]) * 1024 * 1024)
            elif s.endswith("K"):
                seg_limit_bps = int(float(s[:-1]) * 1024)
            else:
                seg_limit_bps = int(s)
        except Exception:
            pass
    if seg_limit_bps:
        limit_str = f"{seg_limit_bps/1024/1024:.1f} MB/s" if seg_limit_bps > 1024*1024 else f"{seg_limit_bps/1024:.1f} KB/s"
        log(f"Speed limit set to {limit_str} (config: '{config.speed_limit}')")

    def download_seg(i, url):
        nonlocal bytes_downloaded
        if cancel_event and cancel_event.is_set():
            return (i, None)
        for attempt in range(3):
            if cancel_event and cancel_event.is_set():
                return (i, None)
            try:
                data = b""
                with session.get(url, stream=True, timeout=180) as resp:
                    resp.raise_for_status()
                    seg_start = time.time()
                    for chunk in resp.iter_content(chunk_size=65536):
                        if cancel_event and cancel_event.is_set():
                            return (i, None)
                        if chunk:
                            data += chunk
                            with speed_lock:
                                bytes_downloaded += len(chunk)
                            if seg_limit_bps > 0:
                                elapsed_seg = time.time() - seg_start
                                expected = len(data) / seg_limit_bps
                                if elapsed_seg < expected:
                                    time.sleep(min(expected - elapsed_seg, 0.1))
                return (i, data)
            except req_lib.exceptions.HTTPError as e:
                if e.response is not None and e.response.status_code in (502, 503, 504):
                    log(f"Seg {i}: CDN {e.response.status_code}, retry {attempt+1}/3")
                    time.sleep(2 ** attempt)
                    continue
                if attempt < 2:
                    time.sleep(1)
                    continue
                return (i, None)
            except Exception:
                if attempt < 2:
                    time.sleep(1)
                    continue
                return (i, None)

    with ThreadPoolExecutor(max_workers=config.segments_concurrent) as pool:
        futures = {pool.submit(download_seg, i, u): i for i, u in enumerate(seg_urls)}
        for future in as_completed(futures):
            i, data = future.result()
            seg_data[i] = data
            done = len([x for x in seg_data.values() if x is not None])
            pct = int(done / total * 100)
            elapsed = time.time() - start_time
            speed_str = ""
            eta_str = ""
            if done > 0 and elapsed > 0:
                speed_bps = bytes_downloaded / elapsed
                speed_str = f"{speed_bps/1024/1024:.1f} MB/s" if speed_bps > 1024*1024 else f"{speed_bps/1024:.1f} KB/s"
                eta_secs = (total - done) * (elapsed / done)
                eta_str = f"ETA {int(eta_secs//60)}m{int(eta_secs%60):02d}s" if eta_secs > 60 else f"ETA {int(eta_secs)}s"
            if status_callback:
                status_callback(f"seg {done}/{total} | {speed_str} | {eta_str}", pct)

    count = 0
    with open(out_path, 'wb') as f:
        for i in range(total):
            if seg_data.get(i) is not None:
                f.write(seg_data[i])
                count += 1

    total_elapsed = time.time() - start_time
    time_str = f"{int(total_elapsed//60)}m {int(total_elapsed%60)}s" if total_elapsed > 60 else f"{int(total_elapsed)}s"

    log(f"Downloaded {count}/{total} segments to {out_path} in {time_str}")
    if status_callback:
        status_callback(f"Downloaded {count}/{total} segments in {time_str}!", 100)
    return True

def download_instagram(url, status_callback=None, cancel_event=None):
    if status_callback:
        status_callback("Starting Instagram download...", 0)
    loader = instaloader.Instaloader(
        download_pictures=True, download_videos=True,
        download_video_thumbnails=False, compress_json=False,
        save_metadata=False, max_connection_attempts=3,
    )
    shortcode = url.strip("/").split("/")[-1]
    if shortcode.startswith("?"):
        shortcode = url.strip("/").split("/")[-2]
    try:
        if status_callback:
            status_callback("Downloading Instagram post...", 10)
        post = instaloader.Post.from_shortcode(loader.context, shortcode)
        loader.download_post(post, target=OUTPUT_DIR / shortcode)
        if status_callback:
            status_callback("Complete", 100)
        return True
    except Exception:
        if status_callback:
            status_callback("Downloading profile...", 10)
        loader.download_profile(shortcode, profile_pic=False)
        if status_callback:
            status_callback("Complete", 100)
        return True

def download_youtube_pytubefix(url, status_callback=None, cancel_event=None):
    if not INSTALLED.get("pytubefix"):
        log_warn("pytubefix not installed, falling back to yt-dlp")
        return run_ytdlp_download(url, status_callback, cancel_event)

    if status_callback:
        status_callback("Fetching video info...", 0)

    try:
        def on_progress(stream, chunk, bytes_remaining):
            if cancel_event and cancel_event.is_set():
                raise Exception("CANCELLED_BY_USER")
            total = stream.filesize
            downloaded = total - bytes_remaining if total else 0
            pct = downloaded / total * 100 if total > 0 else 0
            speed = getattr(on_progress, '_last_bytes', 0)
            spd = (downloaded - speed) / 2 if downloaded != speed else 0
            on_progress._last_bytes = downloaded
            spd_str = f" @ {spd/1048576:.1f} MB/s" if spd > 1048576 else (f" @ {spd/1024:.1f} KB/s" if spd > 0 else "")
            spd_str = spd_str.replace(" @ 0.0", "")
            if status_callback:
                status_callback(f"Downloading{spd_str}", pct)

        yt = YouTube(url, on_progress_callback=on_progress)
        if cancel_event and cancel_event.is_set():
            raise Exception("CANCELLED_BY_USER")

        # Try progressive (video+audio) first, then adaptive
        stream = (
            yt.streams.filter(progressive=True, file_extension='mp4')
            .order_by('resolution').desc().first()
            or yt.streams.filter(file_extension='mp4')
            .order_by('resolution').desc().first()
            or yt.streams.get_highest_resolution()
        )
        if not stream:
            if status_callback:
                status_callback("No streams found", -1)
            return False

        title = re.sub(r'[\\/*?:"<>|]', "_", stream.title)[:80]
        if status_callback:
            status_callback(f"Downloading: {title}", 5)

        out_path = OUTPUT_DIR / f"{title}.mp4"
        stream.download(output_path=str(OUTPUT_DIR), filename=f"{title}.mp4")
        if status_callback:
            status_callback("Complete", 100)
        return True
    except Exception as e:
        if "CANCELLED_BY_USER" in str(e):
            raise
        log_error(f"pytubefix failed: {str(e)[:200]}")
        if status_callback:
            status_callback(f"pytubefix error, falling back...", 0)
        return run_ytdlp_download(url, status_callback, cancel_event)

def run_download(url, platform, status_callback=None, cancel_event=None):
    if not platform:
        platform = detect_platform(url)
    if platform == "youtube":
        return download_youtube_pytubefix(url, status_callback, cancel_event)
    elif platform == "instagram":
        return download_instagram(url, status_callback, cancel_event)
    elif platform == "pornhub":
        return download_pornhub(url, status_callback, cancel_event)
    elif platform == "hanime":
        return hanime_download(url, status_callback, cancel_event)
    else:
        return run_ytdlp_download(url, status_callback, cancel_event)

# ---------- Queue ----------
def save_queue_state():
    if not config.queue_persistence:
        return
    with snapshot_lock:
        try:
            with open(QUEUE_BACKUP, "w", encoding="utf-8") as f:
                json.dump(queue_snapshot, f, indent=2)
        except Exception as e:
            log_error(f"Failed to save queue: {e}")

def load_queue_state():
    if not config.queue_persistence or not QUEUE_BACKUP.exists():
        return
    try:
        with open(QUEUE_BACKUP, "r", encoding="utf-8") as f:
            pending = json.load(f)
        count = 0
        for item in pending:
            url = item if isinstance(item, str) else item[0]
            p = detect_platform(url)
            with queued_lock:
                if url not in queued_urls:
                    queued_urls.add(url)
                    DOWNLOAD_QUEUE.put((url, p))
                    with snapshot_lock:
                        queue_snapshot.append(url)
                    count += 1
        QUEUE_BACKUP.unlink(missing_ok=True)
        log(f"Loaded {count} items from queue backup")
    except Exception as e:
        log_error(f"Failed to load queue: {e}")

def add_to_queue(url):
    url = url.strip()
    if not url or not url.startswith("http"):
        return False
    platform = detect_platform(url)
    if platform == "unknown":
        return False
    with queued_lock:
        if url in queued_urls:
            return False
        queued_urls.add(url)
    DOWNLOAD_QUEUE.put((url, platform))
    with snapshot_lock:
        queue_snapshot.append(url)
    log(f"Added to queue: {url[:80]}")
    save_queue_state()
    return True

def remove_from_snapshot(url):
    with snapshot_lock:
        if url in queue_snapshot:
            queue_snapshot.remove(url)

# ---------- Signals & Worker ----------
class DownloadSignals(QObject):
    progress_update  = Signal(str, str, float, str)
    download_complete = Signal(str, str, bool)
    queue_changed    = Signal()
    status_message   = Signal(str)

def download_worker(signals, worker_id, semaphore):
    log(f"Worker {worker_id} started")
    while True:
        pause_event.wait()
        try:
            url, platform = DOWNLOAD_QUEUE.get(timeout=2)
        except queue.Empty:
            continue

        with semaphore:
            download_id = f"w{worker_id}_{int(time.time() * 1000)}"
            cancel_evt  = threading.Event()
            with active_lock:
                cancel_events[download_id] = cancel_evt
                active_downloads[download_id] = {"url": url, "progress": 0, "status": "Starting", "start_time": time.time(), "worker_id": worker_id}
            signals.queue_changed.emit()

            def update_status(status, progress, _did=download_id, _evt=cancel_evt):
                if _evt.is_set():
                    return
                with active_lock:
                    if _did in active_downloads:
                        active_downloads[_did]["progress"] = progress
                        active_downloads[_did]["status"]   = status
                signals.progress_update.emit(_did, url, progress, status)

            try:
                log(f"Worker {worker_id} processing: {url}")
                update_status("Starting download", 0)
                success = run_download(url, platform, update_status, cancel_evt)

                if cancel_evt.is_set():
                    update_status("Cancelled", -1)
                    signals.download_complete.emit(download_id, url, False)
                    log(f"[CANCELLED] {url[:60]}")
                elif success:
                    update_status("Complete", 100)
                    with queued_lock:
                        queued_urls.discard(url)
                    log(f"[OK] {url[:60]}")
                    signals.download_complete.emit(download_id, url, True)
                else:
                    update_status("Failed", -1)
                    signals.download_complete.emit(download_id, url, False)
            except Exception as e:
                if "CANCELLED_BY_USER" in str(e):
                    update_status("Cancelled", -1)
                    log(f"[CANCELLED] {url[:60]}")
                else:
                    log_error(f"Worker {worker_id} error: {e}")
                    update_status(f"Error: {str(e)[:30]}", -1)
                signals.download_complete.emit(download_id, url, False)
            finally:
                time.sleep(1)
                with active_lock:
                    active_downloads.pop(download_id, None)
                    cancel_events.pop(download_id, None)
                DOWNLOAD_QUEUE.task_done()
                remove_from_snapshot(url)
                signals.queue_changed.emit()
                save_queue_state()

# ---------- GUI Widgets ----------
class DownloadItemWidget(QFrame):
    def __init__(self, download_id, url, parent=None):
        super().__init__(parent)
        self.download_id = download_id
        self.setFixedHeight(40)
        self.setStyleSheet("""
            DownloadItemWidget {
                background-color: #0d0d0d;
                border: 1px solid #1a1a1a;
                border-radius: 4px;
            }
        """)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 6, 4)
        layout.setSpacing(8)
        self.text_label = QLabel(f"[0.0%] {_short_url(url)}")
        self.text_label.setStyleSheet("color: #e0e0e0; font-size: 12px; background: transparent;")
        layout.addWidget(self.text_label, stretch=1)
        self.cancel_btn = QPushButton("X")
        self.cancel_btn.setFixedSize(28, 28)
        self.cancel_btn.setStyleSheet("""
            QPushButton {
                background-color: #d32f2f; color: white; border: none;
                border-radius: 4px; font-weight: bold; font-size: 14px;
                padding: 0px;
            }
            QPushButton:hover { background-color: #b71c1c; }
        """)
        self.cancel_btn.setToolTip("Cancel Download")
        layout.addWidget(self.cancel_btn)

    def update_text(self, text, color="#e0e0e0"):
        self.text_label.setText(text)
        self.text_label.setStyleSheet(f"color: {color}; font-size: 12px; background: transparent;")

class LogViewerWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("System Logs")
        self.setGeometry(150, 150, 850, 600)
        self.setStyleSheet(PREMIUM_STYLE)
        _set_dark_title_bar(self)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(15, 15, 15, 15)

        header_layout = QHBoxLayout()
        title = QLabel("TERMINAL OUTPUT")
        title.setStyleSheet("font-size: 16px; font-weight: bold; color: #42a5f5;")
        header_layout.addWidget(title)
        header_layout.addStretch()

        self.auto_scroll_check = QCheckBox("Auto-scroll")
        self.auto_scroll_check.setChecked(True)
        self.auto_scroll_check.setStyleSheet("color: #888; font-size: 11px;")
        header_layout.addWidget(self.auto_scroll_check)

        self.log_filter_combo = QComboBox()
        self.log_filter_combo.addItems(["All", "ERROR", "WARN", "INFO", "DEBUG"])
        self.log_filter_combo.setFixedWidth(100)
        self.log_filter_combo.currentTextChanged.connect(self.apply_log_filter)
        header_layout.addWidget(self.log_filter_combo)

        clear_btn = QPushButton("Clear Viewer")
        clear_btn.setObjectName("dangerBtn")
        clear_btn.setFixedWidth(120)
        clear_btn.clicked.connect(self.clear_log_viewer)
        header_layout.addWidget(clear_btn)

        copy_btn = QPushButton("Copy All")
        copy_btn.setFixedWidth(100)
        copy_btn.clicked.connect(self.copy_all_logs)
        header_layout.addWidget(copy_btn)
        layout.addLayout(header_layout)

        self.log_viewer = QPlainTextEdit()
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setMaximumBlockCount(1500)
        layout.addWidget(self.log_viewer)

        self.last_log_count = 0
        self.load_initial_logs()
        self.log_timer = QTimer()
        self.log_timer.timeout.connect(self.flush_logs)
        self.log_timer.start(250)

    def load_initial_logs(self):
        with log_buffer_lock:
            all_logs = list(log_buffer)
        f = self.log_filter_combo.currentText()
        for entry in all_logs:
            self._append_entry(entry, f)
        self.last_log_count = len(all_logs)

    def _append_entry(self, entry, current_filter="All"):
        if current_filter != "All" and f"[{current_filter}]" not in entry:
            return
        if "[ERROR]" in entry:
            self.log_viewer.appendHtml(f'<span style="color:#ff5252;">{entry}</span>')
        elif "[WARN]" in entry:
            self.log_viewer.appendHtml(f'<span style="color:#ffab40;">{entry}</span>')
        elif "[DEBUG]" in entry:
            self.log_viewer.appendHtml(f'<span style="color:#555555;">{entry}</span>')
        else:
            self.log_viewer.appendHtml(f'<span style="color:#bbdefb;">{entry}</span>')

    def flush_logs(self):
        new_entries = []
        with log_buffer_lock:
            if len(log_buffer) > self.last_log_count:
                new_entries = log_buffer[self.last_log_count:]
                self.last_log_count = len(log_buffer)
        f = self.log_filter_combo.currentText()
        for entry in new_entries:
            self._append_entry(entry, f)
        if self.auto_scroll_check.isChecked() and new_entries:
            self.log_viewer.verticalScrollBar().setValue(
                self.log_viewer.verticalScrollBar().maximum()
            )

    def apply_log_filter(self, _):
        self.log_viewer.clear()
        self.last_log_count = 0
        self.load_initial_logs()

    def clear_log_viewer(self):
        self.log_viewer.clear()
        self.last_log_count = len(log_buffer)

    def copy_all_logs(self):
        with log_buffer_lock:
            text = "\n".join(log_buffer)
        pyperclip.copy(text)

    def closeEvent(self, event):
        self.log_timer.stop()
        super().closeEvent(event)

class FloatingBrowserButton(QFrame):
    def __init__(self, main_window=None):
        super().__init__()
        self.main_window = main_window
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFixedSize(60, 60)
        screen = QApplication.primaryScreen().geometry()
        self.move(screen.width() - 80, screen.height() - 80)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.btn = QPushButton("+")
        self.btn.setFixedSize(56, 56)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.btn.setToolTip("Click to Capture URL (Drag to move)")
        self.btn.setStyleSheet("""
            QPushButton { background-color: #d32f2f; color: white; border: none;
                border-radius: 28px; font-size: 28px; font-weight: bold; }
            QPushButton:hover { background-color: #f44336; border: 3px solid #ffeb3b; }
            QPushButton:pressed { background-color: #b71c1c; }
        """)
        self.btn.clicked.connect(self._on_button_click)
        layout.addWidget(self.btn)

        self._drag_active = False
        self._drag_pos    = None
        self._drag_dist   = 0
        self._did_drag    = False
        self.setMouseTracking(True)
        self.btn.setMouseTracking(True)
        self.btn.installEventFilter(self)
        self.show()
        self.raise_()
        log("Floating button ready")

    def _on_button_click(self):
        if self._did_drag:
            return
        def _capture():
            time.sleep(0.15)
            try:
                self._activate_browser_window()
            except Exception as e:
                log_error(f"Browser activation error (non-fatal): {e}")
            time.sleep(0.35)
            if self.main_window:
                self.main_window.capture_url_from_browser()
        threading.Thread(target=_capture, daemon=True).start()

    def _activate_browser_window(self):
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
            BROWSER_TITLES = [
                "chrome", "firefox", "microsoft edge", "brave", "opera",
                "vivaldi", "chromium", "whale", "arc", "waterfox",
                "librewolf", "palemoon", "basilisk", "seamonkey"
            ]
            found_hwnd = None
            def _enum_cb(hwnd, _):
                nonlocal found_hwnd
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length == 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.lower()
                if any(b in title for b in BROWSER_TITLES):
                    found_hwnd = hwnd
                    return False
                return True

            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            if not found_hwnd:
                return False

            cur_tid    = kernel32.GetCurrentThreadId()
            target_tid = user32.GetWindowThreadProcessId(found_hwnd, None)
            if cur_tid != target_tid:
                user32.AttachThreadInput(cur_tid, target_tid, True)
                user32.SetForegroundWindow(found_hwnd)
                user32.AttachThreadInput(cur_tid, target_tid, False)
            else:
                user32.SetForegroundWindow(found_hwnd)
            log("Browser window activated")
            return True
        except Exception as e:
            log_error(f"Browser activation error: {e}")
            return False

    def eventFilter(self, obj, event):
        if obj is self.btn:
            if event.type() == event.Type.MouseButtonPress and event.button() == Qt.LeftButton:
                self._drag_active = True
                self._did_drag = False
                self._drag_dist = 0
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                return False
            elif event.type() == event.Type.MouseMove and self._drag_active and event.buttons() & Qt.LeftButton:
                new_pos = event.globalPosition().toPoint() - self._drag_pos
                delta = (new_pos - self.pos()).manhattanLength()
                if delta > 5 or self._did_drag:
                    self._did_drag = True
                    self.move(new_pos)
                return True
            elif event.type() == event.Type.MouseButtonRelease:
                was_drag = self._did_drag
                self._drag_active = False
                self._did_drag = False
                if was_drag:
                    self._keep_on_screen()
                    return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event): pass
    def mouseMoveEvent(self, event): pass
    def mouseReleaseEvent(self, event): pass

    def _keep_on_screen(self):
        screen = QApplication.primaryScreen().geometry()
        p = self.pos()
        p.setX(max(0, min(p.x(), screen.width() - 60)))
        p.setY(max(0, min(p.y(), screen.height() - 60)))
        self.move(p)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._keep_on_screen()

class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(500)
        self.setStyleSheet(PREMIUM_STYLE)
        _set_dark_title_bar(self)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        dir_layout = QHBoxLayout()
        dir_layout.addWidget(QLabel("Output Directory:"))
        self.dir_input = QLineEdit(str(config.output_dir))
        dir_btn = QPushButton("Browse")
        dir_btn.clicked.connect(self.browse_dir)
        dir_layout.addWidget(self.dir_input, stretch=1)
        dir_layout.addWidget(dir_btn)
        layout.addLayout(dir_layout)

        conc_layout = QHBoxLayout()
        conc_layout.addWidget(QLabel("Max Concurrent Downloads:"))
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 10)
        self.concurrent_spin.setValue(config.max_concurrent)
        conc_layout.addWidget(self.concurrent_spin)
        conc_layout.addStretch()
        layout.addLayout(conc_layout)

        qual_layout = QHBoxLayout()
        qual_layout.addWidget(QLabel("Default Quality:"))
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(["2160", "1080", "720", "480", "360"])
        self.quality_combo.setCurrentText(str(config.default_quality))
        qual_layout.addWidget(self.quality_combo)
        qual_layout.addStretch()
        layout.addLayout(qual_layout)

        seg_layout = QHBoxLayout()
        seg_layout.addWidget(QLabel("Concurrent Segments (more = faster):"))
        self.seg_spin = QSpinBox()
        self.seg_spin.setRange(1, 10)
        self.seg_spin.setValue(config.segments_concurrent)
        seg_layout.addWidget(self.seg_spin)
        seg_layout.addStretch()
        layout.addLayout(seg_layout)

        browser_layout = QHBoxLayout()
        browser_layout.addWidget(QLabel("Browser (cookies + impersonate):"))
        self.browser_combo = QComboBox()
        self.browser_combo.addItems(SUPPORTED_COOKIE_BROWSERS)
        self.browser_combo.setCurrentText(config.browser_for_cookies)
        self.browser_combo.currentTextChanged.connect(self._update_impersonate_preview)
        browser_layout.addWidget(self.browser_combo)
        browser_layout.addStretch()
        layout.addLayout(browser_layout)

        self.impersonate_label = QLabel()
        self.impersonate_label.setStyleSheet("color: #42a5f5; font-size: 11px; padding-left: 4px;")
        self._update_impersonate_preview(config.browser_for_cookies)
        layout.addWidget(self.impersonate_label)

        hotkey_layout = QHBoxLayout()
        hotkey_layout.addWidget(QLabel("Hotkey:"))
        self.hotkey_input = QLineEdit(config.hotkey)
        self.hotkey_input.setPlaceholderText("e.g., ctrl+alt+d")
        hotkey_layout.addWidget(self.hotkey_input)
        hotkey_layout.addStretch()
        layout.addLayout(hotkey_layout)

        speed_layout = QHBoxLayout()
        speed_layout.addWidget(QLabel("Speed Limit:"))
        self.speed_input = QLineEdit(config.speed_limit)
        self.speed_input.setPlaceholderText("e.g., 1M or 500K (empty = unlimited)")
        speed_layout.addWidget(self.speed_input)
        speed_layout.addStretch()
        layout.addLayout(speed_layout)

        btn_layout = QHBoxLayout()
        ok_btn = QPushButton("SAVE")
        ok_btn.clicked.connect(self.save_settings)
        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setObjectName("dangerBtn")
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addStretch()
        btn_layout.addWidget(ok_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

    def _update_impersonate_preview(self, browser):
        target = IMPERSONATE_MAP.get(browser, "firefox")
        self.impersonate_label.setText(f"yt-dlp will impersonate: {target}")

    def browse_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Select Output Directory")
        if d:
            self.dir_input.setText(d)

    def save_settings(self):
        try:
            config.output_dir          = self.dir_input.text()
            config.max_concurrent      = self.concurrent_spin.value()
            config.default_quality     = int(self.quality_combo.currentText())
            config.browser_for_cookies = self.browser_combo.currentText()
            config.hotkey              = self.hotkey_input.text().strip() or "ctrl+alt+d"
            config.speed_limit         = self.speed_input.text().strip()
            config.segments_concurrent = self.seg_spin.value()
            Path(config.output_dir).mkdir(parents=True, exist_ok=True)
            global OUTPUT_DIR
            OUTPUT_DIR = Path(config.output_dir)
            save_config(config)
            log(f"Settings saved: dir={config.output_dir}, browser={config.browser_for_cookies}, hotkey={config.hotkey}, speed={config.speed_limit}")
            self.accept()
        except Exception as e:
            log_error(f"Settings save error: {e}")
            QMessageBox.critical(self, "Error", f"Failed to save settings:\n{e}")

# ---------- Main GUI ----------
class MainWindow(QMainWindow):
    hotkey_signal = Signal()

    def __init__(self):
        super().__init__()
        self.signals = DownloadSignals()
        self.signals.status_message.connect(self.show_status)
        self.hotkey_signal.connect(self._on_hotkey_triggered)

        self.completed_count = 0
        self.error_count = 0
        self.active_items  = {}
        self.item_widgets  = {}
        self.is_paused     = False
        self.workers       = []
        self.log_window    = None
        self._hotkey_active = False
        self._completed_logged = set()
        self._fail_logged = set()

        self.init_ui()
        _set_dark_title_bar(self)
        self.start_workers()
        self.start_hotkey_listener()
        self.floating_button = FloatingBrowserButton(main_window=self)
        QTimer.singleShot(500, self.on_startup)

    def on_startup(self):
        load_queue_state()
        self.queue_list.clear()
        self.show_status(f"Ready | Hotkey: {config.hotkey} | Browser: {config.browser_for_cookies or 'none'} | Impersonate: {config.impersonate_target}")

    def init_ui(self):
        self.setWindowTitle("Universal Downloader")
        self.setGeometry(100, 100, 950, 700)
        self.setMinimumSize(800, 550)
        self.setStyleSheet(PREMIUM_STYLE)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(15, 15, 15, 15)

        header = QLabel()
        header.setText(
            '<span style="font-size:26px; font-weight:900; letter-spacing:4px;"'
            ' font-family:Consolas,monospace;">'
            '<span style="color:#42a5f5;">U</span>'
            '<span style="color:#1e88e5;">n</span>'
            '<span style="color:#1976d2;">i</span>'
            '<span style="color:#1565c0;">v</span>'
            '<span style="color:#0d47a1;">e</span>'
            '<span style="color:#1565c0;">r</span>'
            '<span style="color:#1976d2;">s</span>'
            '<span style="color:#1e88e5;">a</span>'
            '<span style="color:#42a5f5;">l</span>'
            '<span style="color:#1976d2;"> </span>'
            '<span style="color:#e53935;">D</span>'
            '<span style="color:#ef5350;">L</span>'
            '</span>'
        )
        header.setTextFormat(Qt.RichText)
        header.setAlignment(Qt.AlignCenter)
        header.setStyleSheet("padding: 6px;")
        main_layout.addWidget(header)

        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(10)
        self.queue_count_label  = QLabel("QUEUE: 0")
        self.active_count_label = QLabel("ACTIVE: 0")
        self.completed_label    = QLabel("DONE: 0")
        self.error_count_label  = QLabel("ERRORS: 0")
        stat_style = (
            "background-color: #0a0a0a; padding: 10px 14px; border-radius: 4px; "
            "border: 1px solid #1a1a1a; color: #42a5f5; font-size: 13px; min-width: 110px;"
        )
        for lbl in [self.queue_count_label, self.active_count_label, self.completed_label, self.error_count_label]:
            lbl.setStyleSheet(stat_style)
            stats_layout.addWidget(lbl)
        stats_layout.addStretch()
        main_layout.addLayout(stats_layout)

        tabs = QTabWidget()

        downloads_tab = QWidget()
        dl_layout = QVBoxLayout(downloads_tab)
        dl_layout.setContentsMargins(5, 5, 5, 5)
        dl_toolbar = QHBoxLayout()
        dl_toolbar.addWidget(QLabel("Click X to cancel individual download:"))
        dl_toolbar.addStretch()
        cancel_all_btn = QPushButton("CANCEL ALL")
        cancel_all_btn.setObjectName("dangerBtn")
        cancel_all_btn.clicked.connect(self.cancel_all_downloads)
        dl_toolbar.addWidget(cancel_all_btn)
        dl_layout.addLayout(dl_toolbar)
        self.downloads_list = QListWidget()
        dl_layout.addWidget(self.downloads_list)
        tabs.addTab(downloads_tab, "ACTIVE DOWNLOADS")

        queue_tab = QWidget()
        q_layout = QVBoxLayout(queue_tab)
        q_layout.setContentsMargins(5, 5, 5, 5)
        queue_btn_layout = QHBoxLayout()
        self.clear_queue_btn = QPushButton("Clear Queue")
        self.clear_queue_btn.setObjectName("dangerBtn")
        self.clear_queue_btn.clicked.connect(self.clear_queue)
        queue_btn_layout.addStretch()
        queue_btn_layout.addWidget(self.clear_queue_btn)
        self.queue_list = QListWidget()
        q_layout.addLayout(queue_btn_layout)
        q_layout.addWidget(self.queue_list)
        tabs.addTab(queue_tab, "PENDING QUEUE")

        history_tab = QWidget()
        h_layout = QVBoxLayout(history_tab)
        h_layout.setContentsMargins(5, 5, 5, 5)
        history_btn_layout = QHBoxLayout()
        self.clear_history_btn = QPushButton("Clear History")
        self.clear_history_btn.setObjectName("dangerBtn")
        self.clear_history_btn.clicked.connect(self.clear_history)
        history_btn_layout.addStretch()
        history_btn_layout.addWidget(self.clear_history_btn)
        self.history_list = QListWidget()
        h_layout.addLayout(history_btn_layout)
        h_layout.addWidget(self.history_list)
        tabs.addTab(history_tab, "HISTORY")

        main_layout.addWidget(tabs, stretch=1)

        control_group = QGroupBox("CONTROLS")
        control_layout = QVBoxLayout(control_group)
        control_layout.setSpacing(8)

        input_layout = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste URL here and press Enter...")
        self.url_input.returnPressed.connect(self.add_manual_url)
        self.add_url_btn = QPushButton("ADD URL")
        self.add_url_btn.clicked.connect(self.add_manual_url)
        input_layout.addWidget(self.url_input, stretch=1)
        input_layout.addWidget(self.add_url_btn)
        control_layout.addLayout(input_layout)

        btn_layout = QHBoxLayout()
        self.pause_btn = QPushButton("PAUSE ALL")
        self.pause_btn.setObjectName("pauseBtn")
        self.pause_btn.clicked.connect(self.toggle_pause)

        self.capture_btn = QPushButton("CAPTURE URL")
        self.capture_btn.clicked.connect(self.capture_url_from_browser)
        self.capture_btn.setToolTip(f"Hotkey: {config.hotkey}")

        self.settings_btn    = QPushButton("SETTINGS")
        self.settings_btn.clicked.connect(self.show_settings)

        self.open_folder_btn = QPushButton("OPEN FOLDER")
        self.open_folder_btn.clicked.connect(self.open_download_folder)

        self.logs_btn = QPushButton("VIEW LOGS")
        self.logs_btn.clicked.connect(self.open_log_window)

        for b in [self.pause_btn, self.capture_btn, self.settings_btn, self.open_folder_btn, self.logs_btn]:
            btn_layout.addWidget(b)
        btn_layout.addStretch()
        control_layout.addLayout(btn_layout)
        main_layout.addWidget(control_group)

        self.status_label = QLabel("Initializing...")
        self.status_label.setStyleSheet(
            "background-color: #0a0a0a; padding: 8px 12px; border-radius: 4px; "
            "color: #888888; font-size: 12px; border: 1px solid #1a1a1a;"
        )
        main_layout.addWidget(self.status_label)

        self.timer = QTimer()
        self.timer.timeout.connect(self._tick)
        self.timer.start(500)

    def start_workers(self):
        semaphore = threading.Semaphore(config.max_concurrent)
        for i in range(config.max_concurrent * 2):
            t = threading.Thread(target=download_worker, args=(self.signals, i, semaphore), daemon=True)
            t.start()
            self.workers.append(t)
        log(f"Started {len(self.workers)} worker threads")

    def start_hotkey_listener(self):
        def _run():
            try:
                time.sleep(1)
                keyboard.hook(self._key_event_handler)
                log(f"Hotkey listener active: {config.hotkey}")
                keyboard.wait()
            except Exception as e:
                log_error(f"Keyboard hook failed: {e}")
        threading.Thread(target=_run, daemon=True).start()

    def _key_event_handler(self, event):
        try:
            keys = [k.strip() for k in config.hotkey.lower().split('+')]
            all_pressed = all(keyboard.is_pressed(k) for k in keys)
            if all_pressed and not self._hotkey_active:
                self._hotkey_active = True
                self.hotkey_signal.emit()
            elif not all_pressed:
                self._hotkey_active = False
        except Exception:
            pass

    @Slot()
    def _on_hotkey_triggered(self):
        threading.Thread(target=self._capture_thread, daemon=True).start()

    def _capture_thread(self):
        time.sleep(0.3)
        release_modifiers()
        time.sleep(0.1)
        self.signals.status_message.emit("Capturing URL from browser...")
        url = get_current_tab_url()
        if url:
            if add_to_queue(url):
                self.signals.status_message.emit(f"Added: {url[:70]}")
                self.signals.queue_changed.emit()
            else:
                self.signals.status_message.emit(f"Already in queue: {url[:50]}")
        else:
            self.signals.status_message.emit("Could not capture URL. Copy URL manually and press Enter.")

    @Slot()
    def capture_url_from_browser(self):
        threading.Thread(target=self._capture_thread, daemon=True).start()

    def add_manual_url(self):
        url = self.url_input.text().strip()
        if url:
            platform = detect_platform(url)
            if platform == "unknown":
                self.show_status("Unrecognized URL")
                return
            if add_to_queue(url):
                self.show_status(f"Added ({platform}): {url[:70]}")
                self.url_input.clear()
                self.queue_list.clear()
            else:
                self.show_status("Already in queue")

    def toggle_pause(self):
        self.is_paused = not self.is_paused
        if self.is_paused:
            pause_event.clear()
            self.pause_btn.setText("RESUME ALL")
            self.show_status("Downloads paused")
        else:
            pause_event.set()
            self.pause_btn.setText("PAUSE ALL")
            self.show_status("Downloads resumed")

    def cancel_single_download(self, download_id):
        with active_lock:
            if download_id in cancel_events:
                evt = cancel_events[download_id]
                if evt.is_set():
                    return
                evt.set()
                log(f"Cancel requested: {download_id}")
        self.show_status("Cancelling download...")

    def cancel_all_downloads(self):
        with active_lock:
            count = len(cancel_events)
            for evt in cancel_events.values():
                evt.set()
        if count:
            self.show_status(f"Cancelling {count} downloads...")
            log(f"Cancel all: {count} downloads")
        else:
            self.show_status("No active downloads to cancel")

    def clear_queue(self):
        cleared = 0
        with snapshot_lock:
            for url in queue_snapshot:
                with queued_lock:
                    queued_urls.discard(url)
                cleared += 1
            queue_snapshot.clear()
        while not DOWNLOAD_QUEUE.empty():
            try:
                DOWNLOAD_QUEUE.get_nowait()
                DOWNLOAD_QUEUE.task_done()
            except queue.Empty:
                break
        save_queue_state()
        self.queue_list.clear()
        self.show_status(f"Cleared {cleared} items from queue")

    def clear_history(self):
        self.history_list.clear()
        with completed_lock:
            self.completed_count = 0
        self.update_stats()

    def open_download_folder(self):
        try:
            os.startfile(str(OUTPUT_DIR))
        except Exception:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(OUTPUT_DIR)))

    def open_log_window(self):
        if self.log_window and self.log_window.isVisible():
            self.log_window.raise_()
            self.log_window.activateWindow()
        else:
            self.log_window = LogViewerWindow(self)
            self.log_window.show()

    def show_settings(self):
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.Accepted:
            self.show_status(
                f"Saved | Speed: {config.speed_limit or 'unlimited'} | "
                f"Segments: {config.segments_concurrent} | "
                f"Browser: {config.browser_for_cookies or 'none'}"
            )

    @Slot(str)
    def show_status(self, msg):
        self.status_label.setText(msg)

    def _tick(self):
        with active_lock:
            items = dict(active_downloads)

        # Remove stale items
        for did in list(self.active_items.keys()):
            if did not in items:
                item = self.active_items.pop(did, None)
                self.item_widgets.pop(did, None)
                if item:
                    row = self.downloads_list.row(item)
                    if row >= 0:
                        self.downloads_list.takeItem(row)

        # Sync history for completed downloads
        with completed_lock:
            done_count = self.completed_count

        # Add/update active downloads
        for did, info in items.items():
            url = info.get("url", "")
            progress = info.get("progress", 0)
            pct = float(progress)
            status = info.get("status", "")
            wid = info.get("worker_id", "?")
            tag = f"[worker{wid}]"
            display = f"{tag} {_short_url(url)}"

            if did not in self.active_items:
                item = QListWidgetItem()
                item.setSizeHint(QSize(0, 42))
                widget = DownloadItemWidget(did, url)
                widget.cancel_btn.clicked.connect(
                    lambda checked, d=did: self.cancel_single_download(d)
                )
                self.downloads_list.addItem(item)
                self.downloads_list.setItemWidget(item, widget)
                self.active_items[did] = item
                self.item_widgets[did] = widget

            widget = self.item_widgets.get(did)
            if not widget:
                continue

            if status.startswith("Complete") or status == "Complete":
                widget.update_text(f"[DONE] {display}", "#66bb6a")
                widget.cancel_btn.setEnabled(False)
                widget.cancel_btn.setText("+")
                if did not in self._completed_logged:
                    self._completed_logged.add(did)
                    with completed_lock:
                        self.completed_count += 1
                    timestamp = datetime.now().strftime('%H:%M:%S')
                    self.history_list.insertItem(0, f"[{timestamp}] [OK] {display}")
                    while self.history_list.count() > 200:
                        self.history_list.takeItem(self.history_list.count() - 1)
            elif "Fail" in status or "fail" in status or "Error" in status or pct < 0:
                widget.update_text(f"[FAIL] {display}", "#ff5252")
                widget.cancel_btn.setEnabled(False)
                widget.cancel_btn.setText("-")
                if did not in self._fail_logged:
                    self._fail_logged.add(did)
                    with completed_lock:
                        self.error_count += 1
                    timestamp = datetime.now().strftime('%H:%M:%S')
                    self.history_list.insertItem(0, f"[{timestamp}] [FAIL] {display}")
                    while self.history_list.count() > 200:
                        self.history_list.takeItem(self.history_list.count() - 1)
            elif "Cancelled" in status:
                widget.update_text(f"[CANCELLED] {display}", "#ffab40")
                widget.cancel_btn.setEnabled(False)
                widget.cancel_btn.setText("-")
            else:
                widget.update_text(f"[{pct:5.1f}%] {display} - {status}", "#e0e0e0")

        # Update stats
        with snapshot_lock:
            qs = len(queue_snapshot)
        self.queue_count_label.setText(f"QUEUE: {qs}")
        self.active_count_label.setText(f"ACTIVE: {len(items)}")
        self.completed_label.setText(f"DONE: {done_count}")
        self.error_count_label.setText(f"ERRORS: {self.error_count}")

        # Update pending queue tab
        self._update_queue_display(items)

    def _update_queue_display(self, active_items_dict):
        self.queue_list.clear()
        active_urls = {info.get("url", "") for info in active_items_dict.values()}
        with snapshot_lock:
            for url in queue_snapshot:
                tag = "[ACTIVE]" if url in active_urls else "[PENDING]"
                color = "#42a5f5" if url in active_urls else "#888888"
                item = QListWidgetItem(f"{tag} {url[:88]}")
                item.setForeground(QColor(color))
                self.queue_list.addItem(item)

    def closeEvent(self, event):
        log("Shutting down...")
        self.cancel_all_downloads()
        try:
            self.floating_button.hide()
            self.floating_button.deleteLater()
        except Exception:
            pass
        try:
            while not DOWNLOAD_QUEUE.empty():
                DOWNLOAD_QUEUE.get_nowait()
                DOWNLOAD_QUEUE.task_done()
        except queue.Empty:
            pass
        save_queue_state()
        save_config(config)
        event.accept()
        QApplication.instance().quit()

PREMIUM_STYLE = """
    QMainWindow { background-color: #050505; }
    QWidget { background-color: #050505; }
    QLabel { color: #e0e0e0; font-size: 13px; }
    QPushButton {
        background-color: #0d47a1;
        color: #ffffff;
        border: none;
        border-radius: 4px;
        padding: 10px 18px;
        font-size: 13px;
        font-weight: bold;
        min-height: 20px;
    }
    QPushButton:hover { background-color: #1565c0; }
    QPushButton:pressed { background-color: #0a3470; }
    QPushButton#pauseBtn { background-color: #b71c1c; }
    QPushButton#pauseBtn:hover { background-color: #d32f2f; }
    QPushButton#pauseBtn:pressed { background-color: #8a1515; }
    QPushButton#dangerBtn {
        background-color: #1a1a1a; color: #d32f2f; border: 1px solid #2a0a0a;
    }
    QPushButton#dangerBtn:hover { background-color: #2a0a0a; color: #ff5252; }
    QLineEdit {
        background-color: #0a0a0a; color: #e0e0e0;
        border: 1px solid #1a1a1a; border-radius: 4px;
        padding: 10px; font-size: 14px;
    }
    QLineEdit:focus { border-color: #0d47a1; }
    QListWidget {
        background-color: #0a0a0a; color: #e0e0e0;
        border: 1px solid #1a1a1a; border-radius: 4px;
        font-size: 12px; padding: 5px;
    }
    QListWidget::item { padding: 6px; border-bottom: 1px solid #0f0f0f; }
    QListWidget::item:selected { background-color: #0d47a1; }
    QGroupBox {
        color: #e0e0e0; border: 1px solid #1a1a1a;
        border-radius: 4px; margin-top: 12px; padding-top: 15px; font-weight: bold;
    }
    QGroupBox::title {
        subcontrol-origin: margin; left: 12px; padding: 0 8px;
        background-color: #050505; color: #42a5f5;
    }
    QTabWidget::pane {
        background-color: #050505; border: 1px solid #1a1a1a; border-radius: 4px;
    }
    QTabBar::tab {
        background-color: #0a0a0a; color: #666666;
        padding: 10px 20px; margin-right: 2px;
        border-top-left-radius: 4px; border-top-right-radius: 4px;
        border-bottom: 1px solid #1a1a1a;
    }
    QTabBar::tab:selected {
        background-color: #050505; color: #42a5f5;
        border-bottom: 2px solid #42a5f5;
    }
    QPlainTextEdit {
        background-color: #000000; color: #c0c0c0;
        border: 1px solid #1a1a1a; border-radius: 4px;
        font-family: 'Consolas', 'Courier New', monospace;
        font-size: 11px; padding: 5px;
    }
    QComboBox {
        background-color: #0a0a0a; color: #e0e0e0;
        border: 1px solid #1a1a1a; border-radius: 4px;
        padding: 6px 10px;
    }
    QComboBox::drop-down { border: none; }
    QComboBox QAbstractItemView {
        background-color: #0a0a0a; color: #e0e0e0;
        selection-background-color: #0d47a1;
    }
    QSpinBox {
        background-color: #0a0a0a; color: #e0e0e0;
        border: 1px solid #1a1a1a; border-radius: 4px;
        padding: 6px 10px;
    }
    QCheckBox { color: #e0e0e0; spacing: 8px; }
    QCheckBox::indicator {
        width: 16px; height: 16px;
        border: 1px solid #1a1a1a; border-radius: 3px;
        background-color: #0a0a0a;
    }
    QCheckBox::indicator:checked {
        background-color: #0d47a1; border-color: #42a5f5;
    }
    QProgressBar {
        background-color: #0a0a0a; border: 1px solid #1a1a1a;
        border-radius: 4px; text-align: center; color: #e0e0e0;
        height: 22px; font-size: 12px;
    }
    QProgressBar::chunk {
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
            stop:0 #0d47a1, stop:1 #42a5f5);
        border-radius: 3px;
    }
    QScrollBar:vertical {
        background: #0a0a0a; width: 10px; border: none;
    }
    QScrollBar::handle:vertical {
        background: #1a1a1a; border-radius: 5px; min-height: 20px;
    }
    QScrollBar::handle:vertical:hover { background: #333; }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""

def _check_single_instance(app):
    try:
        MUTEX_NAME = "Global\\UniversalDownloader_SingleInstance"
        kernel32 = ctypes.windll.kernel32
        mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if kernel32.GetLastError() == 183:
            msg = QMessageBox(app.activeWindow() if app.activeWindow() else None)
            msg.setWindowTitle("Already Running")
            msg.setText("Universal Downloader is already running.")
            msg.setInformativeText("Cancel = keep current instance\nAnyway = close current & start new")
            cancel_btn = msg.addButton("Cancel", QMessageBox.RejectRole)
            anyway_btn = msg.addButton("Anyway", QMessageBox.AcceptRole)
            msg.setDefaultButton(cancel_btn)
            msg.setIcon(QMessageBox.Warning)
            msg.exec()
            if msg.clickedButton() == cancel_btn:
                return False
            kernel32.CloseHandle(mutex)
        return True
    except Exception:
        return True

def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(PREMIUM_STYLE)

    if not _check_single_instance(app):
        sys.exit(0)

    missing = []
    if not INSTALLED.get("yt_dlp"):
        missing.append("yt-dlp")
    if not INSTALLED.get("pytubefix"):
        missing.append("pytubefix")
    if not INSTALLED.get("instaloader"):
        missing.append("instaloader")
    if missing:
        print(f"Missing libraries: {', '.join(missing)}. Some features may not work.")
    if not FFMPEG_AVAILABLE:
        print("ffmpeg not found — formats requiring merging (video+audio) will fallback to single-stream mp4.")

    win = MainWindow()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
