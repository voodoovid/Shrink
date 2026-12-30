# Shrink Studio Mac app

The Mac app is a Claude artifact ("Shrink Studio", https://claude.ai/artifact/JsxYUcwvGNy4zJYjyVx3Bv)
that Thomas installs from the Claude desktop app (it lands in /Applications/Claude Apps). It is built from
this repo's `index.html`, so **every Shrink release updates both the web version and the app**:

0. Before merging: bump `VERSION` in index.html and `version` in version.json, write what's new in **this** version in both
   `NOTES` (index.html) and `notes` (version.json), and move the previous version's line into `OLDER`. build.py refuses to build if they differ.
1. Merge the release PR (GitHub Pages updates the web version).
2. `python3 tools/app/build.py` (writes `app-build/`, not committed).
3. Publish `app-build/` to the artifact: `publish_files` with slug `90c8c66e-4eb2-40e9-9919-68733848e719`,
   the artifact's live version as `base_version`, mode `replace`, files `index.html`, the icons and `manifest.json`.
   Its declaration stays `{"desktop": {}}`.
4. Tell Thomas both are live. Each new app version makes Claude ask once more for Full access: he clicks Allow.

What the bridge does in the app: `/api/...` calls go to the Shrink helper at 127.0.0.1:8130 through `curl`
(bodies and answers pass through files in `~/ShrinkHelper/app-io`), Half size resizes the app's own window
(never AppleScript), saving with no folder chosen writes into `~/Downloads` (macOS may ask once whether
Claude may use Downloads), and the update check is off because Claude updates the app.
