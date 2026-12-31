# Changelog

## 2.1.5 — 2026-12-31

- **DooPlay/AJAX video players (hentaimama.io and similar themes) download
  again.** Their player iframes are loaded through `admin-ajax.php`
  (`get_player_contents`) instead of being written into the page. The app now
  queries the mirror boxes, reads the returned player URLs and downloads the
  real episode instead of reporting "Unsupported URL" or picking a random
  related video from the sidebar.
- Pages that publish the video in schema.org JSON-LD (`contentUrl`) or load
  the player lazily are resolved directly, so hentaisea.com-style pages no
  longer depend on a page-wide media scan.
- Embed page fetches and AJAX player requests retry and fall back to a browser
  TLS fingerprint (curl_cffi) when a site resets plain connections.
- Embedded-player downloads are named after the page title (with HTML entities
  decoded) instead of generic names such as `480p.h264` or `video`.
- History marks cancelled downloads as "Stopped" and failures without an error
  text as "Failed".
- Clearer error message when a page's video player cannot be found
  (`Unsupported URL`).

## 2.1.4 — 2026-12-27

- **Closing the window really exits the app now.** Closing while HLS/DASH
  fragments (PornHub and similar sites) were still downloading could leave
  `UniversalDL.exe` running in the background for 30 seconds or more, because
  yt-dlp's parallel fragment threads were waited for during Python shutdown.
  The app now saves its queue and history after the window closes and then ends
  the process immediately, so it also launches again right away.
- Helper processes are tied to the app with a Windows Job Object, so an ffmpeg
  merge or conversion still running at exit cannot continue in the background.
- Added shutdown regression tests (stuck thread pool, helper cleanup and the
  main exit path).

## 2.1.3 — 2026-12-26

- Restored the original dark theme; the light theme was rejected. The header
  version badge and the Settings "Components" section stay removed, and the
  window title stays simply **UniversalDL**.
- Keeps the 2.1.2 installer improvements (in-place upgrade of an existing
  installation, single "Apps & features" entry, per-user only).

## 2.1.2 — 2026-12-26

UI and installer update release (superseded in 2.1.3: the dark theme was
restored).

- Replaced the dark theme with a light theme; the header version badge and the
  Settings "Components" section were removed.
- The window title is now simply **UniversalDL** (no version suffix and no
  duplicated app name).
- **Installer now updates in place**: a newer setup with the same AppId
  reuses the existing installation folder, shortcuts and the single
  "Apps & features" entry instead of installing another copy. Running
  UniversalDL is closed during the update, and the new version is launched
  afterwards. Setup is always per-user to prevent an administrator copy from
  being created beside an existing per-user install.

## 2.1.1 — 2026-12-26

Fixes and reliability release.

- **Instagram Stories download again.** Instagram now answers the old
  `/api/v1/feed/reels_media/` endpoint with HTTP 500, which made yt-dlp report
  "You need to log in" even with valid cookies. The app now reads the story
  data embedded in the story page itself (and falls back to yt-dlp's own
  extractor), so all stories of an account, single stories and highlights work.
  A logged-in browser (or `cookies.txt`) is still required.
- Clearer message when a site needs a logged-in session, and the `cookies.txt`
  file is now also used for the YouTube quality probes.
- YouTube quality selection: when every stream is above the chosen quality cap
  (for example 360p requested but only 720p/1080p exist), the smallest stream
  is picked instead of the largest.
- Closing the app no longer freezes: the window only signals cancel and
  `DownloadManager.stop()` is idempotent with one shared join deadline.
  Links added while the app is closing are rejected cleanly.
- `--browser` mode now registers the global capture hotkey too.
- Settings are type-coerced (`"false"`, `"0"`, `"720"` from config files or API
  calls) and invalid values fall back safely.
- MP4 conversion can be cancelled: ffmpeg is stopped immediately, partial
  temp files are removed and the original file is kept. Cancelled downloads
  are no longer reported as complete.
- Fixed platform detection for lookalike hosts (`notyoutube.com`,
  `youtube.com.evil.example`), URLs with ports or uppercase hosts.
- Restored the missing "Components" box in Settings and the version badge in
  the header. Missing pages and static files now return HTTP 404 instead of 500.
- Hotkey registration now reads the real Windows last-error value.
- Added an automated `unittest` suite:
  `python -m unittest discover -s tests -t .`.

## 2.1.0 — 2026-11-20

Public-release preparation.

- Bundled **LGPL** FFmpeg/FFprobe (shared build) instead of the GPL build, so
  the app can be distributed as closed source. The binaries live in
  `ffmpeg\bin` and remain replaceable.
- User data moved out of the program folder: config, history, queue and logs
  now live in `%LOCALAPPDATA%\UniversalDL` (portable mode still uses the app
  folder when `portable.txt` exists).
- Default output folder is now `Downloads\UniversalDL`.
- Adult sources (Hanime, PornHub) are **off by default** and require an 18+
  confirmation before they can be enabled.
- Added a per-run session token for the local API. The token is delivered once
  through the launch URL and stored in a `SameSite=Strict`, `HttpOnly` cookie.
- Added CSP / frame and MIME-sniffing headers to the local UI.
- Generic sites whose player is an iframe now get a fallback: the app finds
  the embedded player (for example Dailymotion), cleans the URL and downloads
  it. This fixes `'NoneType' object is not subscriptable` failures on sites
  like donghuastream.
- Clearer error message when an embedded player cannot be read.
- Bundled **QuickJS-ng** (`js\qjs.exe`, MIT) so YouTube works on a clean
  Windows install without Node.js, Deno or Bun. Node.js is no longer needed.
- `browser_cookie3` was replaced with yt-dlp's own cookie loader (fewer
  dependencies, cleaner licensing).
- Added proprietary EULA, third-party notices, privacy policy, terms,
  security policy and 18+ notice.
- Added PyInstaller spec, portable build script and Inno Setup installer.
- Added GitHub release workflow, winget manifests and a landing page.
- Hotkey values are normalised; a modifier-only hotkey falls back to
  `ctrl+alt+d` instead of silently disabling capture.
- Settings show a warning box for invalid hotkeys and keep the dialog open.

## 2.0.1 — 2026-11-20

- Bundled `ffprobe.exe`, removing the "Unable to extract metadata" warning.
- Fixed modifier-only hotkey values.
- Settings dialog shows a clear warning for invalid hotkeys.

## 2.0.0

- Complete rewrite with PySide6 window, Flask API and HTML/JS UI.
- Single yt-dlp pipeline, Hanime path, PornHub fallback.
- Every download remuxed to a playable MP4 and decode-verified.
- YouTube no-cookie quality probe (720p/1080p).
- Queue, history, live logs, capture hotkey, cookies support.
