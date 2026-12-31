# Security Policy

## Supported versions

Only the latest release receives security fixes.

## Reporting a vulnerability

Please do not open a public issue for security problems.
Email: support@universaldl.app

Include the version, Windows version and steps to reproduce. You will get a
reply as soon as possible.

## Design notes

- The local UI server binds to `127.0.0.1` only.
- On startup the app creates a random session token. The UI receives it once
  through a one-time URL and keeps it in a `SameSite=Strict`, `HttpOnly`
  cookie. API requests without the token are rejected.
- The API only opens files inside the configured download folder.
- The app does not include telemetry, remote code loading or an auto-updater
  that runs silently.
- yt-dlp is updated through normal releases; keep the app updated for site
  changes.

## Scope

Reports about the bundled FFmpeg, Qt or yt-dlp should also be sent to those
projects when the issue is in their code.
