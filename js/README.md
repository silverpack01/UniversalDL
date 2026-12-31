# JavaScript runtime

UniversalDL bundles [QuickJS-ng](https://github.com/quickjs-ng/quickjs) as
`qjs.exe`. yt-dlp uses it to solve YouTube's JavaScript challenges, so the app
works on a clean Windows install without Node.js, Deno or Bun.

The binary is not committed to git. Fetch it with:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/fetch_qjs.ps1
```

QuickJS-ng is MIT licensed. The file is a separate executable and can be
replaced with a compatible build.
