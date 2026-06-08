
# Universal Downloader

Universal Downloader is a friendly, lightweight GUI application for downloading videos and HLS streams from a variety of websites (YouTube, Instagram, Pornhub, Hanime, and more). It bundles a PySide6-based interface with powerful backend engines such as `yt-dlp`, `pytubefix`, and `instaloader` to provide a convenient, queue-driven downloader with customizable settings.

Why you might like it
- Clean, dark-themed GUI for easy queue and download management.
- Automatic handling of HLS segment downloads and merging when needed.
- Multiple download strategies (yt-dlp, aria2c, pytubefix) and cookie support for authenticated content.
- Configurable concurrency, retry logic, and speed limiting.

Key features
- Support for YouTube, Instagram, Pornhub (page scraping + HLS), Hanime, and generic URLs handled by `yt-dlp`.
- Queue with persistence, worker threads, and per-download cancelation.
- Optional use of `aria2c` and `ffmpeg` when available for faster or higher-fidelity downloads.
- Floating capture button and hotkey to grab the current browser tab URL.

Requirements
- Python 3.8 or later
- PySide6
- yt-dlp (recommended)
- pytubefix (optional fallback for YouTube)
- instaloader (for Instagram posts/profiles)
- requests, platformdirs and other standard Python libraries
- Optional system tools: `ffmpeg`, `aria2c` for advanced download strategies

Quick install
```bash
python -m pip install --upgrade pip
pip install PySide6 yt-dlp instaloader requests platformdirs
```
If you prefer a single file with pinned dependencies, I can generate a `requirements.txt` for you.

Run the app
```bash
python UniversalDL.py
```
The GUI will open. Paste a URL and press Enter or click "ADD URL", or use "Capture URL" / the floating button to grab the current browser tab.

Configuration
- Settings are stored in a `config.json` next to the application (created automatically).
- Change output folder, max concurrent downloads, default quality, browser-for-cookies, hotkey, speed limit, and concurrent segment count from the Settings dialog.
- When `queue_persistence` is enabled, pending items are stored in `queue_backup.json` in the output folder.

Troubleshooting tips
- Missing libraries: The app will warn in the console if `yt-dlp`, `pytubefix`, or `instaloader` are not installed. Install the missing package(s) to enable full functionality.
- ffmpeg/aria2c absent: Downloads will fall back to single-stream MP4 or alternate methods; installing those tools improves merging and segmented downloads.
- Browser capture not working: The floating capture tool uses keyboard automation and OS window activation — ensure the app has the required permissions and your browser is a supported one (Firefox, Chrome, Edge, Brave, etc.).
- Check detailed runtime messages in the GUI via "VIEW LOGS" or view the console where you launched the app.

Files in this folder
- `UniversalDL.py` — main application source code (GUI + download logic)
- `config.json` — saved settings (created at runtime)
- `queue_backup.json` — saved pending queue when persistence is enabled

Development notes
- The app uses `yt-dlp` for most generic downloads and falls back to `pytubefix` for an alternate YouTube download path. Instagram downloads use `instaloader`. HLS streams are fetched and reassembled when needed.
- The downloader tries several strategies (aria2c, impersonation, different client args) to maximize success when sites present challenges.

License & responsibility
This repository provides tooling to download online content. You are responsible for ensuring compliance with site terms of service, copyright, and local laws. No explicit license is included — add a `LICENSE` file to state usage terms.

Want more?
- I can create a `requirements.txt`, an English README with examples, or a short user guide with screenshots. Tell me which you prefer.

