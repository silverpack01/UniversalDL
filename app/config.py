"""Application configuration: load, validate, migrate and save."""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from platformdirs import user_downloads_dir


def _base_dir() -> Path:
    """Directory that holds config.json, ui/ and the bundled ffmpeg."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _data_dir(base: Path) -> Path:
    """Where user data lives. Portable builds keep everything next to the exe."""
    if (base / "portable.txt").exists():
        return base
    if not getattr(sys, "frozen", False):
        return base  # development checkout
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / "AppData" / "Local"
    return root / "UniversalDL"


BASE_DIR = _base_dir()
DATA_DIR = _data_dir(BASE_DIR)
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    DATA_DIR = BASE_DIR

RESOURCE_DIR = Path(sys._MEIPASS) if getattr(sys, "_MEIPASS", None) else BASE_DIR

CONFIG_PATH = DATA_DIR / "config.json"
HISTORY_PATH = DATA_DIR / "history.json"
LOG_PATH = DATA_DIR / "universaldl.log"

_ui_candidates = []
if getattr(sys, "_MEIPASS", None):
    _ui_candidates.append(Path(sys._MEIPASS) / "ui")
_ui_candidates.append(BASE_DIR / "ui")
UI_DIR = next((p for p in _ui_candidates if p.is_dir()), _ui_candidates[0])
SUPPORTED_BROWSERS = [
    "firefox",
    "chrome",
    "edge",
    "brave",
    "opera",
    "chromium",
    "vivaldi",
    "whale",
]

# Browsers -> yt-dlp impersonation target (only used when curl_cffi is installed)
IMPERSONATE_MAP = {
    "firefox": "firefox",
    "chrome": "chrome",
    "edge": "edge",
    "brave": "chrome",
    "opera": "chrome",
    "chromium": "chrome",
    "vivaldi": "chrome",
    "whale": "chrome",
}

QUALITY_CHOICES = (2160, 1440, 1080, 720, 480, 360)

# Accepted spellings for hotkey modifiers (normalised to keyboard's names)
_HOTKEY_ALIASES = {
    "control": "ctrl",
    "option": "alt",
    "cmd": "windows",
    "win": "windows",
    "meta": "windows",
}
_HOTKEY_MODIFIERS = {"ctrl", "shift", "alt", "windows"}


def normalize_hotkey(value: str | None) -> str:
    parts = []
    for part in (value or "").lower().split("+"):
        part = part.strip()
        if part:
            parts.append(_HOTKEY_ALIASES.get(part, part))
    return "+".join(parts)


def hotkey_needs_key(combo: str) -> bool:
    parts = [part for part in combo.split("+") if part]
    return bool(parts) and all(part in _HOTKEY_MODIFIERS for part in parts)


def default_output_dir() -> Path:
    downloads = Path(user_downloads_dir() or (Path.home() / "Downloads"))
    return downloads / "UniversalDL"


# Fields whose values may arrive from JSON, config.json or the web API as
# strings (for example "false", "0" or "720") and must be coerced properly.
_BOOL_FIELDS = frozenset(
    {
        "enable_adult",
        "adult_confirmed",
        "queue_persistence",
        "prefer_h264",
        "autoplay",
        "keep_original_format",
    }
)
_INT_FIELDS = frozenset(
    {"max_concurrent", "default_quality", "retry_attempts", "segments_concurrent"}
)


def _coerce_bool(value, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "y"):
            return True
        if text in ("0", "false", "no", "off", "n", ""):
            return False
    return fallback


def _coerce_int(value, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == value and abs(value) != float("inf") else fallback
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except Exception:
            try:
                number = float(text)
                if number == number and abs(number) != float("inf"):
                    return int(number)
            except Exception:
                pass
    return fallback


def _coerce_str(value, fallback: str) -> str:
    if value is None:
        return fallback
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _coerce_field(key: str, value, fallback):
    if key in _BOOL_FIELDS:
        return _coerce_bool(value, bool(fallback))
    if key in _INT_FIELDS:
        return _coerce_int(value, fallback if isinstance(fallback, int) else 0)
    return _coerce_str(value, fallback if isinstance(fallback, str) else "")


@dataclass
class Config:
    output_dir: str = ""
    max_concurrent: int = 2
    default_quality: int = 1080
    retry_attempts: int = 3
    browser_for_cookies: str = ""
    cookies_file: str = ""
    enable_adult: bool = False
    adult_confirmed: bool = False
    queue_persistence: bool = True
    speed_limit: str = ""
    segments_concurrent: int = 4
    prefer_h264: bool = True
    autoplay: bool = False
    hotkey: str = "ctrl+alt+d"
    keep_original_format: bool = False
    _warnings: list = field(default_factory=list, repr=False, compare=False)

    # ------------------------------------------------------------------ paths
    @property
    def output_path(self) -> Path:
        return Path(self.output_dir)

    @property
    def queue_backup_path(self) -> Path:
        # Kept next to the app so the download folder only holds videos.
        return DATA_DIR / "queue_backup.json"

    @property
    def impersonate_target(self) -> str | None:
        return IMPERSONATE_MAP.get(self.browser_for_cookies)

    # -------------------------------------------------------------- validate
    def validate(self) -> list[str]:
        """Clamp values into sane ranges. Returns a list of warnings."""
        warnings: list[str] = []

        for name in _BOOL_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, bool):
                setattr(self, name, _coerce_bool(value, False))

        try:
            self.max_concurrent = max(1, min(int(self.max_concurrent), 8))
        except Exception:
            self.max_concurrent = 2

        try:
            self.segments_concurrent = max(1, min(int(self.segments_concurrent), 16))
        except Exception:
            self.segments_concurrent = 4

        try:
            q = int(self.default_quality)
            self.default_quality = q if q in QUALITY_CHOICES else 1080
        except Exception:
            self.default_quality = 1080

        try:
            self.retry_attempts = max(1, min(int(self.retry_attempts), 10))
        except Exception:
            self.retry_attempts = 3

        if self.browser_for_cookies not in SUPPORTED_BROWSERS:
            self.browser_for_cookies = ""

        self.speed_limit = (self.speed_limit or "").strip()
        self.hotkey = normalize_hotkey(self.hotkey)
        if hotkey_needs_key(self.hotkey):
            # A modifier-only combo can never be registered; fall back to the
            # default here so a bad value in config.json can't disable capture.
            self.hotkey = "ctrl+alt+d"
        if not self.adult_confirmed:
            self.enable_adult = False
        self.cookies_file = (self.cookies_file or "").strip()
        if self.cookies_file and not Path(self.cookies_file).exists():
            warnings.append(
                f"cookies.txt file '{self.cookies_file}' does not exist. "
                "Pick it again in Settings or leave it empty."
            )

        if not self.output_dir:
            self.output_dir = str(default_output_dir())
        out = Path(self.output_dir)
        try:
            out.mkdir(parents=True, exist_ok=True)
            probe = out / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except Exception as exc:
            fallback = default_output_dir()
            try:
                fallback.mkdir(parents=True, exist_ok=True)
            except Exception:
                fallback = BASE_DIR / "downloads"
                fallback.mkdir(parents=True, exist_ok=True)
            warnings.append(
                f"Output folder '{out}' is not writable ({exc}). Using '{fallback}'."
            )
            self.output_dir = str(fallback)

        if (
            shutil.which("ffmpeg") is None
            and not (RESOURCE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe").exists()
            and not (BASE_DIR / "ffmpeg" / "bin" / "ffmpeg.exe").exists()
        ):
            warnings.append(
                "ffmpeg was not found. Videos that need merging or MP4 conversion may fail."
            )

        self._warnings = warnings
        return warnings

    # ------------------------------------------------------------------ dict
    @classmethod
    def from_dict(cls, data: dict) -> "Config":
        cfg = cls()
        data = dict(data or {})
        if "enable_hanime" in data:
            old_value = data.pop("enable_hanime")
            data.setdefault("enable_adult", old_value)
            if old_value and "adult_confirmed" not in data:
                # Users who already had the adult sources enabled keep them on.
                data["adult_confirmed"] = True
        fields = cls.__dataclass_fields__
        defaults = cls()
        for key, value in data.items():
            if key not in fields or key.startswith("_"):
                continue
            try:
                fallback = getattr(defaults, key)
                setattr(cfg, key, _coerce_field(key, value, fallback))
            except Exception:
                pass
        cfg.validate()
        return cfg

    def as_dict(self) -> dict:
        data = asdict(self)
        data.pop("_warnings", None)
        return data

    def save(self) -> None:
        try:
            CONFIG_PATH.write_text(
                json.dumps(self.as_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def update(self, data: dict) -> list[str]:
        """Update from an API payload, validate, persist. Returns warnings."""
        fields = self.__dataclass_fields__
        bad_hotkey = False
        for key, value in (data or {}).items():
            if key not in fields or key.startswith("_"):
                continue
            if key == "hotkey":
                bad_hotkey = hotkey_needs_key(normalize_hotkey(str(value or "")))
            try:
                fallback = getattr(self, key)
                setattr(self, key, _coerce_field(key, value, fallback))
            except Exception:
                pass
        warnings = self.validate()
        if bad_hotkey:
            warnings.append(
                "The hotkey needs a normal key too (for example ctrl+alt+d). "
                "It was reset to ctrl+alt+d."
            )
        self.save()
        return warnings


def load_config() -> Config:
    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
    cfg = Config.from_dict(data)
    cfg.save()
    return cfg
