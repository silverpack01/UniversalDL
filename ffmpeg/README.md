# FFmpeg / FFprobe

UniversalDL uses an **LGPL shared** FFmpeg build so the application can stay
closed source. The binaries are not committed to git.

Fetch them with:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/fetch_ffmpeg.ps1
```

The script downloads the latest `win64-lgpl-shared` build from
[BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) and puts
`ffmpeg.exe`, `ffprobe.exe`, their DLLs and `LICENSE.txt` into `ffmpeg\bin`.

Do not replace this with a GPL build (for example one with libx264) unless you
are also publishing the whole application under the GPL.
