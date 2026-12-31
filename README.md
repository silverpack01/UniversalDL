# UniversalDL 2.1

A Windows desktop video downloader with a native window and a local HTML/JS
interface. It downloads from YouTube, Instagram, generic pages, direct files
and HLS links, then **remuxes every result to a normal MP4 and verifies that
it decodes**.

## Why this app exists

Older downloaders saved PornHub/HLS downloads as raw `.ts` (MPEG-TS) files.
Those files are valid, but Windows Media Player, Movies & TV and many other
players refuse to open them. UniversalDL fixes that:

- downloads through a single yt-dlp pipeline, with a Hanime path and a PornHub
  page fallback;
- for YouTube, probes the available formats **without browser cookies** and
  downloads the exact 720p/1080p video+audio pair (logged-in accounts often
  only expose 360p through cookies);
- re-adding a link replaces the older file instead of reporting it as
  "already downloaded";
- remuxes to `.mp4` with `-movflags +faststart` (stream copy, no quality loss);
- decodes the first seconds with ffmpeg to prove the file plays;
- repairs a broken MP4 instead of deleting data, and keeps the original only
  if conversion truly fails.

## Install

Download the latest release:

- **Installer** — per-user install, no administrator rights required.
- **Portable ZIP** — extract and run `UniversalDL.exe`.

Windows 10/11, 64-bit. No Python, Node.js or separate ffmpeg install is
needed.

## Features

- Native PySide6 window (QtWebEngine); `--browser` opens the same UI in your
  normal browser.
- Queue with pause/resume, cancel, progress, speed, ETA and size.
- History (last 200) with **Play** and **Show in folder**.
- Live logs with level filter, copy and clear.
- Capture the current browser tab with one click or a hotkey
  (`ctrl+alt+d` by default). Works with Chrome, Firefox, Edge, Brave, Opera,
  Vivaldi and other Chromium browsers.
- Cookies from your browser, or an exported `cookies.txt` when automatic
  extraction fails (common with new Chrome versions).
- Quality cap and H.264/AAC preference for maximum compatibility.
- Optional adult sources (Hanime, PornHub), **off by default** and gated
  behind an 18+ confirmation.
- No telemetry, no account, no ads.

## Where your data lives

| Item | Location |
|---|---|
| Settings | `%LOCALAPPDATA%\UniversalDL\config.json` |
| History | `%LOCALAPPDATA%\UniversalDL\history.json` |
| Queue backup | `%LOCALAPPDATA%\UniversalDL\queue_backup.json` |
| Logs | `%LOCALAPPDATA%\UniversalDL\universaldl.log` |
| Downloads | `Downloads\UniversalDL` by default (changeable) |

Portable mode: create an empty `portable.txt` next to `UniversalDL.exe` and
all data stays in the app folder.

Uninstalling keeps your settings and history. Delete
`%LOCALAPPDATA%\UniversalDL` to reset everything.

## Adult sources (18+)

Hanime and PornHub support is disabled on first run. Enabling it in Settings
asks you to confirm that you are at least 18 years old. The choice is stored
locally. See `ADULT_CONTENT.txt`.

## Privacy and security

- The local UI server binds to `127.0.0.1` only.
- Each run creates a random session token, delivered once through the launch
  URL and stored in a `SameSite=Strict`, `HttpOnly` cookie. API calls without
  it are rejected.
- File-open endpoints only accept paths inside the download folder.
- No analytics, no telemetry, no remote code loading.

See `PRIVACY.md` and `SECURITY.md`.

## Run from source (development)

```powershell
D:\python\.venv\Scripts\python.exe -m pip install -r requirements.txt
D:\python\.venv\Scripts\python.exe UniversalDL.py
```

Add `--browser` to open the UI in your default browser instead of the desktop window.

The development checkout uses `ffmpeg\bin\ffmpeg.exe`,
`ffmpeg\bin\ffprobe.exe` and `js\qjs.exe`. If they are missing:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/fetch_ffmpeg.ps1
powershell -ExecutionPolicy Bypass -File scripts/fetch_qjs.ps1
```

## Build the release

```powershell
powershell -ExecutionPolicy Bypass -File scripts/fetch_ffmpeg.ps1
powershell -ExecutionPolicy Bypass -File scripts/fetch_qjs.ps1
powershell -ExecutionPolicy Bypass -File build.ps1
```

Outputs:

- `dist\UniversalDL\UniversalDL.exe` — portable app folder;
- `release\UniversalDL-2.1.5-portable.zip`;
- `release\UniversalDL-2.1.5-setup.exe` (requires Inno Setup 6);
- `release\SHA256SUMS.txt`.

The build uses a **one-folder** PyInstaller layout so Qt and FFmpeg DLLs stay
replaceable (LGPL compliance). It does not bundle `config.json`, history or
logs.

## Project layout

```
UniversalDL.py          launcher (single instance, Qt or browser mode)
app/                    config, API, manager, downloader, ffmpeg helpers,
                        hotkey, capture, shell
ui/                     HTML/CSS/JS interface
ffmpeg/bin/             LGPL ffmpeg.exe + ffprobe.exe + DLLs (not in git)
js/                     bundled QuickJS runtime for YouTube (not in git)
assets/                 app icon
installer/              Inno Setup script
packaging/              Windows version info for the executable
scripts/                fetch_ffmpeg.ps1, fetch_qjs.ps1, prune_build.ps1
```

## Troubleshooting

- **A site stopped working** — update the app; yt-dlp fixes site changes
  almost weekly. YouTube works without Node.js because QuickJS is bundled.
- **Instagram stories say "log in"** — stories always need cookies from a
  logged-in browser. Pick that browser in Settings → Cookies from browser (or
  select a `cookies.txt`); the app reads the story data from the story page
  itself, so it works with a valid session.
- **YouTube asks for a PO token / bot check** — select the browser you are
  logged into, or export `cookies.txt` and pick it in Settings.
- **Chrome cookies fail with DPAPI** — export `cookies.txt` with a browser
  extension, or use Firefox in Settings.
- **`ffprobe not found`** — older builds shipped only `ffmpeg.exe`. Current
  builds bundle both in `ffmpeg\bin`.
- **SmartScreen warning** — compare the SHA-256 checksum from the release
  page. Signed builds are planned.
- **Video does not play** — check the log; the app already verifies decoding
  and keeps a repaired copy instead of deleting data.

## License

UniversalDL is proprietary software. See `LICENSE.txt`. Third-party
components and their licenses are listed in `THIRD_PARTY_NOTICES.txt`.
The bundled FFmpeg and Qt libraries are LGPL and remain replaceable.
