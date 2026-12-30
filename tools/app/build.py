"""Build the Shrink Studio Mac app (a Claude artifact installed as an app) from this repo's index.html.

Run:  python3 tools/app/build.py      ->  writes app-build/ (not committed)
Then publish app-build/ to the "Shrink Studio" artifact (see tools/app/README.md).

The app is the same page as the web version, plus bridge.html: inside the installed app the bridge
sends Shrink's helper calls (/api/...) to the Shrink helper on this Mac and saves with the app's own
file access. In a browser the bridge does nothing and the page is the online Shrink.
"""
import re, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'app-build'
src = (ROOT / 'index.html').read_text(encoding='utf-8')
bridge = (Path(__file__).parent / 'bridge.html').read_text(encoding='utf-8')


def swap(s, old, new):
    if s.count(old) != 1: sys.exit(f'build.py: expected exactly one of:\n{old[:120]}\nindex.html changed shape; update build.py')
    return s.replace(old, new)


version = re.search(r"const VERSION = '([\d.]+)'", src).group(1)
# what's new must describe THIS version (Thomas, 2026-12-30: the update pop-up kept showing old notes)
import json
vj = json.loads((ROOT / 'version.json').read_text(encoding='utf-8'))
if vj.get('version') != version: sys.exit(f'build.py: version.json says {vj.get("version")}, index.html says {version}')
if not re.search(r"const NOTES = \[[^\n]*\];", src) or any(n.replace("'", "\\'") not in src.split('const NOTES = ', 1)[1].split('\n', 1)[0] for n in vj.get('notes', [])):
    sys.exit('build.py: NOTES in index.html must match version.json notes (what is new in this version)')
# 1. the bridge goes just before Shrink's main script, which then waits for it
s = swap(src, "<script>\n{\nconst VERSION", bridge + "<script type=\"text/x-shrink\" id=\"shrinkMain\">\n{\nconst VERSION")
# 2. in the app, Shrink behaves as the Mac version (helper features on)
s = swap(s, "const LOCAL = ['127.0.0.1', 'localhost'].includes(location.hostname) && location.port === '8130';",
         "const LOCAL = window.SHRINK_APP === true || (['127.0.0.1', 'localhost'].includes(location.hostname) && location.port === '8130');")
# 3. saving with no folder chosen: the app writes into Downloads (a web page uses a download link)
s = swap(s, "  const a = document.createElement('a');\n  a.href = URL.createObjectURL(it.out); a.download = it.outName;",
         "  if (window.SHRINK_SAVE_DL) { // the Mac app: straight into Downloads\n"
         "    try { const n = await window.SHRINK_SAVE_DL(it.out, it.outName); it.btn.textContent = 'Saved ✓'; it.btn.title = 'Saved in Downloads as ' + n; it.saved = n; hSaved(it); return true; }\n"
         "    catch (e) { console.error(e); it.btn.textContent = 'Couldn’t save'; it.btn.title = 'Couldn’t save into Downloads. If macOS asked about the Downloads folder, allow it and try again.'; return false; }\n"
         "  }\n  const a = document.createElement('a');\n  a.href = URL.createObjectURL(it.out); a.download = it.outName;")
# 4. a search description for Claude's artifact list
s = swap(s, '<title>Shrink Studio</title>', '<title>Shrink Studio</title>\n<meta name="claude:search" content="Shrink Studio makes PDFs, images and videos smaller and fetches YouTube and social videos, in one window with tabs. Drop files, press Go, then save. Installed as a Mac app it uses the Shrink helper on the Mac for hardware video, downloads and saving to any folder.">')

shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir()
(OUT / 'index.html').write_text(s, encoding='utf-8')
for f in ('icon-512.png', 'icon-192.png', 'favicon-32.png', 'apple-touch-icon.png', 'manifest.json'):
    shutil.copy(ROOT / f, OUT / f)
print(f'Shrink {version} app built in {OUT}')
