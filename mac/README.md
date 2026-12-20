# Shrink Studio for Mac (standalone app)

A Mac app anyone can use, without Claude and without installing the helper separately. It is an Electron
(Chrome engine) window showing the Shrink page, served by the Shrink helper that comes inside the app.

- `main.js`: copies the built-in engine (Python, yt-dlp, Deno, ffmpeg with VideoToolbox, uv) and `helper.py`
  into `~/Library/Application Support/ShrinkStudio/helper` (the helper's `SHRINK_HOME`), runs the helper on
  127.0.0.1:8130 while the app is open (or uses the separate helper if it is already running), restarts it when it
  updates itself, and opens the page. Half size resizes the app's own window (no AppleScript, no macOS prompts).
- Updates: the page and helper update themselves from the website as always. The app never replaces itself in
  Applications (an unsigned app isn't allowed to: macOS blocks it or asks for App Management). Instead `boot.js`
  runs the newest copy of the app's own code: the bundled one, or `~/Library/Application Support/ShrinkStudio/app/<v>`,
  which `main.js` fetches from the release's `Shrink-Studio-code-<v>.zip` (main.js, preload.js, starting.html,
  package.json) and uses next launch. Downloaded code is only used with the same Electron major, and is skipped
  after 3 starts that never got the page working. A release with a new Electron asks once for a fresh download.
- Finder: the app registers as an *alternate* opener (never the default) for PDFs, photos (JPEG, PNG, WebP, HEIC),
  videos and audio, so they get **Open With › Shrink Studio** and can be dropped on the Dock icon. On first launch it
  also puts `quick-action/Shrink with Shrink Studio.workflow` in `~/Library/Services` (right-click › Quick Actions);
  it only runs `open -b com.voodoovid.shrinkstudio <files>`. The app menu's "Add … to Finder" puts it back.
  Opened files get one-time `shrinkfile://` addresses; the page fetches them and they arrive as a drop, so they land
  in the matching tab and wait for Go. No Apple events, no extra macOS permission.
- `scripts/prepare.sh` gathers `engine/`, `web/` and `helper.py` (on a Mac); CI does it.
- Unsigned (ad-hoc signature): the first launch needs System Settings › Privacy & Security › Open Anyway.

## Releasing

Only needed when something in `mac/` changes (page and helper changes reach the app by themselves):

1. Bump `version` in `mac/package.json`, merge.
2. Run the **Mac app** workflow with **release** ticked (Actions tab, or
   `gh api -X POST repos/voodoovid/shrink/actions/workflows/mac-app.yml/dispatches -f ref=main -f inputs[release]=true`).
3. It builds Apple Silicon and Intel, checks each one opens and its helper works, and publishes `app-v<version>`.
