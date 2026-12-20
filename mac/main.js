// Shrink Studio for Mac: one window showing the Shrink page, served by the Shrink helper that comes inside the app.
//
// - The helper (helper.py, with its own Python, yt-dlp, Deno and ffmpeg) runs while the app is open, on
//   http://127.0.0.1:8130, exactly like the separate Mac helper. If that helper is already running on this Mac,
//   the app simply uses it.
// - The page and the helper keep themselves up to date from the Shrink website (no clicks). The app itself
//   checks GitHub Releases and swaps in a new copy when it quits.
// - Half size resizes this window directly (never AppleScript, so no macOS Automation prompt).
// - The app never sends Apple events to other apps.
// - Finder: Open With › Shrink Studio (and dropping files on the Dock icon), plus a "Shrink with Shrink Studio"
//   Quick Action in ~/Library/Services. Opened files land in the matching tab, waiting for Go.
const { app, BrowserWindow, Menu, ipcMain, shell, session, net, screen, protocol, dialog } = require('electron');
const crypto = require('crypto');
const { pathToFileURL } = require('url');
const { spawn, execFile, execFileSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { Readable } = require('stream');
const { pipeline } = require('stream/promises');

const PORT = 8130;
const ORIGIN = `http://127.0.0.1:${PORT}`;
const REPO = 'voodoovid/shrink';
const SMOKE = process.env.SHRINK_SMOKE || ''; // CI: open, run the checks, write results here, quit
const HOME = process.env.SHRINK_APP_HOME || path.join(app.getPath('appData'), 'ShrinkStudio'); // no spaces: friendlier to the engine's tools
const HELPER_HOME = path.join(HOME, 'helper'); // the helper's SHRINK_HOME: settings, page copy, work files, engine
const ENGINE = path.join(HELPER_HOME, 'engine');
const RES = app.isPackaged ? process.resourcesPath : __dirname;
const LOG = path.join(HELPER_HOME, 'log.txt');
// this code's own version: the app's, or a newer one boot.js loaded from CODE (see updating, below)
const APP_VERSION = JSON.parse(fs.readFileSync(path.join(__dirname, 'package.json'), 'utf8')).version;
const CODE = path.join(HOME, 'app');

let win = null, helper = null, quitting = false, ownHelper = false, staged = '';

const exists = p => { try { fs.accessSync(p); return true; } catch (e) { return false; } };
const read = p => { try { return fs.readFileSync(p, 'utf8'); } catch (e) { return ''; } };
const ver = s => String(s || '0').split('.').map(n => parseInt(n, 10) || 0);
const newer = (a, b) => { const x = ver(a), y = ver(b); for (let i = 0; i < Math.max(x.length, y.length); i++) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); } return false; };
const log = (...a) => { try { fs.mkdirSync(HELPER_HOME, { recursive: true }); fs.appendFileSync(LOG, `[app ${new Date().toISOString()}] ${a.join(' ')}\n`); } catch (e) {} };

protocol.registerSchemesAsPrivileged([{ scheme: 'shrinkfile', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true, bypassCSP: true } }]);

// ---------- files opened from Finder (Open With, the Dock icon, the Quick Action) ----------
// Each file gets a one-time shrinkfile:// address; the page fetches it and the file arrives as if dropped on the
// window, so it lands in the matching tab and waits for Go (unless "Start at once" is on). Only files the person
// opened are served, once each.
const MIME = { pdf: 'application/pdf', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp', heic: 'image/heic', heif: 'image/heif',
  mp4: 'video/mp4', m4v: 'video/x-m4v', mov: 'video/quicktime', mkv: 'video/x-matroska', webm: 'video/webm', avi: 'video/x-msvideo',
  mp3: 'audio/mpeg', m4a: 'audio/mp4', m4b: 'audio/mp4', aac: 'audio/aac', wav: 'audio/wav', aif: 'audio/aiff', aiff: 'audio/aiff', flac: 'audio/flac', ogg: 'audio/ogg', oga: 'audio/ogg', opus: 'audio/opus' };
const mimeOf = p => MIME[path.extname(p).slice(1).toLowerCase()] || '';
const opened = new Map(); // token -> path
const pendingOpen = [];
let openTimer = 0, pageUp = false;
function openPaths(ps) {
  pendingOpen.push(...ps);
  clearTimeout(openTimer); openTimer = setTimeout(deliverOpen, 250); // Finder sends several files one by one
}
app.on('open-file', (e, p) => { e.preventDefault(); openPaths([p]); });
// runs in the page: fetch each file and hand them over the way a drop does
async function pageOpen(list) {
  for (let i = 0; i < 300 && !window.shrinkReady; i++) await new Promise(r => setTimeout(r, 100));
  const files = [];
  for (const f of list) {
    try { const b = await (await fetch(f.url)).blob(); files.push(new File([b], f.name, { type: f.type || b.type, lastModified: f.mod })); }
    catch (e) { console.error('Shrink: could not open', f.name, e); }
  }
  if (!files.length) return 0;
  const dt = new DataTransfer();
  for (const f of files) dt.items.add(f);
  window.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }));
  return files.length;
}
async function deliverOpen() {
  if (!win || !pageUp || !pendingOpen.length) return; // openShrink calls again once the page is up
  const list = [];
  for (const p of pendingOpen.splice(0)) {
    let st; try { st = fs.statSync(p); } catch (e) { log('open: not found', p); continue; }
    if (!st.isFile()) continue;
    const t = crypto.randomUUID(); opened.set(t, p);
    list.push({ url: 'shrinkfile://open/' + t, name: path.basename(p), type: mimeOf(p), mod: st.mtimeMs });
  }
  if (!list.length) return;
  if (win.isMinimized()) win.restore();
  win.show(); win.focus();
  try { return await win.webContents.executeJavaScript(`(${pageOpen})(${JSON.stringify(list)})`); }
  catch (e) { log('open:', e.message); return 0; }
}
function serveOpened() {
  protocol.handle('shrinkfile', async req => {
    const t = new URL(req.url).pathname.slice(1), p = opened.get(t);
    if (!p) return new Response('Not found', { status: 404, headers: { 'Access-Control-Allow-Origin': ORIGIN } });
    opened.delete(t);
    const r = await net.fetch(pathToFileURL(p).toString());
    return new Response(r.body, { status: r.status, headers: { 'Content-Type': mimeOf(p) || 'application/octet-stream', 'Access-Control-Allow-Origin': ORIGIN } });
  });
}

// the Quick Action: a small Automator file in ~/Library/Services that runs `open -b <Shrink Studio> <files>`,
// the same as Open With. Put there once (if the person removes it, it stays removed; the menu puts it back).
const SERVICES = path.join(os.homedir(), 'Library', 'Services');
const QA = 'Shrink with Shrink Studio.workflow';
function addQuickAction(force) {
  const flag = path.join(HOME, 'quick-action-added');
  if (!force && exists(flag)) return;
  try {
    const src = path.join(RES, 'quick-action', QA), dst = path.join(SERVICES, QA);
    if (!exists(src)) return;
    fs.mkdirSync(SERVICES, { recursive: true });
    fs.rmSync(dst, { recursive: true, force: true });
    fs.cpSync(src, dst, { recursive: true });
    fs.mkdirSync(HOME, { recursive: true }); fs.writeFileSync(flag, APP_VERSION);
    execFile('/System/Library/CoreServices/pbs', ['-update'], () => {}); // Finder sees it right away
    log('Quick Action added to', SERVICES);
    if (force) shell.showItemInFolder(dst);
  } catch (e) { log('Quick Action:', e.message); }
}

if (!app.requestSingleInstanceLock()) app.exit(0);
app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });

// ---------- putting the built-in helper in place (in ~/Library/Application Support/ShrinkStudio) ----------
function install() {
  fs.mkdirSync(path.join(HELPER_HOME, 'bin'), { recursive: true });
  // the engine: copied out of the app once per app version, so the daily yt-dlp update never touches the app itself
  const src = path.join(RES, 'engine');
  const stamp = read(path.join(src, 'stamp')).trim();
  if (stamp && read(path.join(ENGINE, 'stamp')).trim() !== stamp) {
    log('installing engine', stamp);
    fs.rmSync(ENGINE, { recursive: true, force: true });
    try { execFileSync('/bin/cp', ['-Rc', src, ENGINE]); } // a clone on APFS: instant, no extra space until it changes
    catch (e) { fs.rmSync(ENGINE, { recursive: true, force: true }); execFileSync('/bin/cp', ['-R', src, ENGINE]); }
    try { execFileSync('/usr/bin/xattr', ['-dr', 'com.apple.quarantine', ENGINE]); } catch (e) {} // our own copy: no download warnings for its tools
    fs.writeFileSync(path.join(HELPER_HOME, 'engine-checked'), String(Date.now() / 1000)); // fresh engine: the daily update can wait a day
  }
  const uv = path.join(HELPER_HOME, 'bin', 'uv'); // the helper updates its engine with bin/uv
  try { fs.rmSync(uv, { force: true }); fs.symlinkSync(path.join(ENGINE, 'uv'), uv); } catch (e) { log('uv link:', e.message); }
  // the helper: ours if the one here is older (the helper replaces itself with newer ones from the website)
  const hv = s => (s.match(/HELPER_VERSION = '([\d.]+)'/) || [])[1];
  const mine = read(path.join(RES, 'helper.py')), have = read(path.join(HELPER_HOME, 'helper.py'));
  if (mine && (!hv(have) || newer(hv(mine), hv(have)))) fs.writeFileSync(path.join(HELPER_HOME, 'helper.py'), mine);
  // the page: so the first start works without internet (the helper fetches newer ones by itself)
  const pv = d => { try { return JSON.parse(read(path.join(d, 'version.json'))).version; } catch (e) { return ''; } };
  const web = path.join(HELPER_HOME, 'web'), webSrc = path.join(RES, 'web');
  if (exists(webSrc) && (!pv(web) || newer(pv(webSrc), pv(web)))) {
    fs.mkdirSync(web, { recursive: true });
    for (const f of fs.readdirSync(webSrc)) fs.copyFileSync(path.join(webSrc, f), path.join(web, f));
  }
}

function hello() {
  return new Promise(res => {
    const r = http.get({ host: '127.0.0.1', port: PORT, path: '/api/hello', headers: { 'X-Shrink': '1' }, timeout: 1500 }, a => {
      let b = ''; a.on('data', d => b += d); a.on('end', () => { try { res(JSON.parse(b).helper || null); } catch (e) { res(null); } });
    });
    r.on('error', () => res(null)); r.on('timeout', () => { r.destroy(); res(null); });
  });
}

let starts = [], starting = false;
async function startHelper() {
  if (quitting || helper || starting) return;
  starting = true;
  try { await spawnHelper(); } finally { starting = false; }
}
async function spawnHelper() {
  if (await hello()) { if (!ownHelper) log('using the Shrink helper already running on this Mac'); return; }
  const py = path.join(ENGINE, 'python', 'bin', 'python3');
  if (!exists(py)) { log('no engine at', py); return; }
  const out = fs.openSync(LOG, 'a');
  helper = spawn(py, [path.join(HELPER_HOME, 'helper.py')], {
    cwd: HELPER_HOME, stdio: ['ignore', out, out],
    env: { ...process.env, SHRINK_HOME: HELPER_HOME, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1',
      UV_PYTHON_INSTALL_DIR: path.join(HELPER_HOME, 'python'), UV_CACHE_DIR: path.join(HELPER_HOME, 'cache') },
  });
  fs.closeSync(out);
  ownHelper = true;
  starts = [...starts.filter(t => Date.now() - t < 60000), Date.now()];
  helper.on('exit', (code, sig) => {
    helper = null;
    if (quitting) return;
    log('helper stopped', code, sig || '', '(it restarts after updating itself)');
    setTimeout(startHelper, starts.length > 5 ? 10000 : 500); // the helper exits to restart after an update
  });
}

async function waitForHelper(secs) {
  for (let i = 0; i < secs * 4; i++) { if (await hello()) return true; if (!helper && i % 8 === 7) startHelper(); await new Promise(r => setTimeout(r, 250)); }
  return false;
}

// ---------- the window ----------
const BOUNDS = path.join(HOME, 'window.json');
function makeWindow() {
  let b = {}; try { b = JSON.parse(read(BOUNDS)) || {}; } catch (e) {}
  const area = screen.getDisplayMatching({ x: b.x || 0, y: b.y || 0, width: b.width || 100, height: b.height || 100 }).workArea;
  const ok = b.width && b.x >= area.x - 50 && b.y >= area.y - 50 && b.x < area.x + area.width - 100 && b.y < area.y + area.height - 100;
  win = new BrowserWindow({
    ...(ok ? { x: b.x, y: b.y, width: b.width, height: b.height } : { width: Math.min(1200, area.width), height: Math.min(860, area.height) }),
    minWidth: 600, minHeight: 400, title: 'Shrink Studio', show: false, backgroundColor: '#f6f6f4',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true, spellcheck: false },
  });
  win.once('ready-to-show', () => { if (!SMOKE) win.show(); });
  const save = () => { if (win && !win.isMinimized() && !win.isFullScreen()) try { fs.writeFileSync(BOUNDS, JSON.stringify(win.getBounds())); } catch (e) {} };
  win.on('close', save);
  win.on('closed', () => { win = null; pageUp = false; });
  const wc = win.webContents;
  wc.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('blob:' + ORIGIN) || url.startsWith(ORIGIN)) return { action: 'allow', overrideBrowserWindowOptions: { autoHideMenuBar: true } }; // Open in a new tab (a file preview)
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  wc.on('will-navigate', (e, url) => { if (!url.startsWith(ORIGIN) && !url.startsWith('http://localhost:' + PORT)) { e.preventDefault(); if (/^https?:/.test(url)) shell.openExternal(url); } });
  win.loadFile(path.join(__dirname, 'starting.html'));
  // a page that freezes or doesn't start (a broken update): fetch the newest page, else go back to the last good one
  win.on('unresponsive', () => setTimeout(() => { if (win && !wc.isCrashed()) recover('froze', true); }, 3000));
  wc.on('render-process-gone', (e, d) => { if (d.reason !== 'clean-exit' && !crashing) recover('stopped: ' + d.reason, false); });
  wc.on('did-finish-load', () => { if (wc.getURL().startsWith(ORIGIN)) checkStarted(wc); });
  return win;
}

// ---------- keeping the page working ----------
const GOOD = path.join(HOME, 'web-good'), WEB = path.join(HELPER_HOME, 'web');
const pageVer = d => { try { return JSON.parse(read(path.join(d, 'version.json'))).version || ''; } catch (e) { return ''; } };
const copyDir = (a, b) => { fs.mkdirSync(b, { recursive: true }); for (const f of fs.readdirSync(a)) if (!f.endsWith('.new')) fs.copyFileSync(path.join(a, f), path.join(b, f)); };
let checkT = 0;
function checkStarted(wc) { // the page's script ran to the end (it marks the Half size button last)
  clearTimeout(checkT);
  checkT = setTimeout(async () => {
    if (!win || wc.isDestroyed() || !wc.getURL().startsWith(ORIGIN)) return;
    const ok = await Promise.race([wc.executeJavaScript(`!!document.getElementById('winB') && document.getElementById('winB').hasAttribute('aria-pressed')`).catch(() => false), new Promise(r => setTimeout(() => r(false), 5000))]);
    if (!ok) return recover('didn’t start', false);
    try { fs.rmSync(path.join(CODE, 'starts.json'), { force: true }); } catch (e) {} // this code works (boot.js counts failed starts)
    const v = pageVer(WEB); // this page works: keep a copy to fall back on
    if (v && v !== pageVer(GOOD)) try { copyDir(WEB, GOOD); log('page', v, 'works; kept as the fallback'); } catch (e) {}
  }, 10000);
}
let fixes = [], crashing = false;
function api(p, secs) {
  return new Promise(res => { const r = http.get({ host: '127.0.0.1', port: PORT, path: p, headers: { 'X-Shrink': '1' }, timeout: secs * 1000 }, a => { a.resume(); a.on('end', () => res(true)); }); r.on('error', () => res(false)); r.on('timeout', () => { r.destroy(); res(false); }); });
}
async function recover(why, frozen) {
  fixes = fixes.filter(t => Date.now() - t < 120000);
  if (!win || fixes.length >= 3) return log('page', why, '- not trying again for now');
  fixes.push(Date.now());
  const bad = pageVer(WEB);
  log('page', bad, why, '- fetching the newest page');
  if (frozen) { crashing = true; try { win.webContents.forcefullyCrashRenderer(); } catch (e) {} setTimeout(() => { crashing = false; }, 3000); }
  await api('/api/refresh', 30); // the helper fetches the newest page from the website
  if (pageVer(WEB) === bad) { // nothing newer yet: the last page that worked, else the one inside the app
    const back = exists(path.join(GOOD, 'index.html')) && pageVer(GOOD) !== bad ? GOOD : path.join(RES, 'web');
    if (pageVer(back) && pageVer(back) !== bad) { try { copyDir(back, WEB); log('page: back to', pageVer(back)); } catch (e) { log('page fallback:', e.message); } }
  }
  if (win) win.loadURL(ORIGIN + '/').catch(e => log('load:', e.message));
}

async function openShrink() {
  if (!win) makeWindow();
  if (await waitForHelper(45)) {
    if (win) await win.loadURL(ORIGIN + '/').catch(e => log('load:', e.message));
    pageUp = !!win; deliverOpen(); // files opened from Finder while Shrink was starting
    return true;
  }
  if (win) win.loadFile(path.join(__dirname, 'starting.html'), { query: { failed: '1', log: LOG } });
  return false;
}

// Half size: the page asks for a size; this window takes it (only Shrink's own window, never another app's)
ipcMain.handle('shrink-window', (e, q) => {
  const w = BrowserWindow.fromWebContents(e.sender);
  if (!w || w !== win) return { error: 'Not the Shrink window' };
  if (!w.isFocused()) return { skip: true, error: 'Shrink wasn’t the window in front, so nothing was resized. Click the Shrink window and press the button again.' };
  if (w.isFullScreen()) w.setFullScreen(false);
  const n = k => Math.round(Number(q[k]));
  const r = { x: n('x'), y: n('y'), width: n('w'), height: n('h') };
  if (![r.x, r.y, r.width, r.height].every(Number.isFinite)) return { error: 'Bad size' };
  w.setBounds(r);
  return { ok: true };
});
ipcMain.on('shrink-app-info', e => { e.returnValue = { version: APP_VERSION, arch: process.arch, own: ownHelper }; });

// ---------- updating the app itself (the page and helper update themselves) ----------
// An unsigned app may not replace itself in Applications (macOS blocks it, or asks for App Management), so the app
// in Applications never changes: new versions of its own code (main.js, preload.js, starting.html, package.json,
// ~100 KB, Shrink-Studio-code-<v>.zip on GitHub Releases) go into CODE/<v>, and boot.js runs the newest next time
// Shrink opens. A release made for another Electron needs a fresh download: Shrink says so once.
async function checkAppUpdate() {
  if (!app.isPackaged || SMOKE || staged) return;
  try {
    const r = await net.fetch(`https://api.github.com/repos/${REPO}/releases?per_page=30`, { headers: { 'User-Agent': 'ShrinkStudio', Accept: 'application/vnd.github+json' } });
    if (!r.ok) return log('update check: GitHub said', r.status);
    const best = (await r.json()).filter(x => !x.draft && !x.prerelease && /^app-v[\d.]+$/.test(x.tag_name))
      .sort((a, c) => newer(a.tag_name.slice(5), c.tag_name.slice(5)) ? -1 : 1)[0];
    if (!best || !newer(best.tag_name.slice(5), APP_VERSION)) return;
    const v = best.tag_name.slice(5), dest = path.join(CODE, v);
    const asset = best.assets.find(a => a.name === `Shrink-Studio-code-${v}.zip`);
    const ready = () => { const p = (() => { try { return JSON.parse(read(path.join(dest, 'package.json'))); } catch (e) { return null; } })();
      return p && p.version === v ? p : null; };
    let pkg = ready();
    if (!pkg && asset) {
      const tmp = dest + '.part'; fs.rmSync(tmp, { recursive: true, force: true }); fs.mkdirSync(tmp, { recursive: true });
      const zip = path.join(tmp, 'code.zip');
      const d = await net.fetch(asset.browser_download_url, { headers: { 'User-Agent': 'ShrinkStudio' } });
      if (!d.ok) return log('update: download said', d.status);
      await pipeline(Readable.fromWeb(d.body), fs.createWriteStream(zip));
      if (fs.statSync(zip).size !== asset.size) throw new Error('download incomplete');
      await new Promise((ok, no) => execFile('/usr/bin/ditto', ['-x', '-k', zip, tmp], e => e ? no(e) : ok()));
      fs.rmSync(zip, { force: true });
      for (const f of ['main.js', 'preload.js', 'starting.html', 'package.json']) if (!exists(path.join(tmp, f))) throw new Error('update is missing ' + f);
      fs.rmSync(dest, { recursive: true, force: true }); fs.renameSync(tmp, dest);
      pkg = ready();
    }
    const em = s => String(s || '').replace(/^[^\d]*/, '').split('.')[0];
    if (!pkg || em((pkg.devDependencies || {}).electron) !== em(process.versions.electron)) return needsDownload(v, best.html_url);
    fs.writeFileSync(path.join(CODE, 'current.json'), JSON.stringify({ version: v }));
    try { fs.rmSync(path.join(CODE, 'starts.json'), { force: true }); } catch (e) {}
    for (const old of fs.readdirSync(CODE)) { // keep this version and the one running now
      if (/^[\d.]+(\.part)?$/.test(old) && old !== v && old !== APP_VERSION) fs.rmSync(path.join(CODE, old), { recursive: true, force: true });
    }
    staged = v;
    log('update: Shrink Studio', v, 'is ready and starts the next time Shrink opens');
  } catch (e) { log('update check:', e.message); }
}
function needsDownload(v, url) { // rare: a new Electron inside. Asked once per version
  const flag = path.join(HOME, 'asked-download');
  if (read(flag).trim() === v) return;
  try { fs.mkdirSync(HOME, { recursive: true }); fs.writeFileSync(flag, v); } catch (e) {}
  staged = v;
  log('update:', v, 'needs a fresh download');
  dialog.showMessageBox(win, { type: 'info', message: `Shrink Studio ${v} is ready to download`, detail: 'This version can’t update itself in place. Download it, open the .dmg and drag Shrink Studio to Applications, replacing the old one.', buttons: ['Download', 'Later'], defaultId: 0, cancelId: 1 })
    .then(r => { if (r.response === 0) shell.openExternal(url); }).catch(() => {});
}

// ---------- the CI check: does it open, does the helper answer, do Half size and the engine work ----------
async function smoke() {
  const out = {}, get = p => new Promise(res => { http.get({ host: '127.0.0.1', port: PORT, path: p, headers: { 'X-Shrink': '1' }, timeout: 180000 }, a => { let b = ''; a.on('data', d => b += d); a.on('end', () => { try { res(JSON.parse(b)); } catch (e) { res(b.slice(0, 300)); } }); }).on('error', e => res(String(e))); });
  out.jsErrors = []; // uncaught errors in the page fail the check
  const onConsole = (e, ...a) => { const lvl = e.level !== undefined ? e.level : a[0], msg = e.message !== undefined ? e.message : a[1];
    if ((lvl === 'error' || lvl === 3) && /Uncaught|Error/.test(String(msg))) out.jsErrors.push(String(msg).slice(0, 300)); };
  try {
    out.appVersion = APP_VERSION; out.codeDir = __dirname;
    out.helperReady = await openShrink();
    win.webContents.on('console-message', onConsole);
    const loaded = new Promise(r => win.webContents.once('did-finish-load', r)); win.webContents.reload(); await loaded; // again, now listening for page errors
    for (let i = 0; i < 40 && !(out.hello && out.hello.helper); i++) { out.hello = await get('/api/hello'); if (!(out.hello && out.hello.helper)) await new Promise(r => setTimeout(r, 500)); } // it may be restarting after updating itself
    await new Promise(r => setTimeout(r, 4000));
    out.title = win.getTitle();
    out.page = await win.webContents.executeJavaScript(`({version: (document.body.innerText.match(/Shrink (\\d+\\.\\d+)/) || [])[1] || null, local: !!document.querySelector('#ytLive:not([hidden])'), hasApp: !!window.shrinkApp})`);
    win.show(); win.focus(); await new Promise(r => setTimeout(r, 800));
    out.halfSize = await win.webContents.executeJavaScript(`fetch('/api/window?' + new URLSearchParams({x: 40, y: 60, w: 760, h: 520}), {headers: {'X-Shrink': '1'}}).then(r => r.json())`);
    out.boundsAfter = win.getBounds();
    for (const t of ['engine', 'mp3', 'ocr']) out['test_' + t] = await get('/api/test?name=' + t);
    const ff = path.join(HELPER_HOME, 'bin', 'ffmpeg');
    out.videotoolbox = await new Promise(r => execFile(ff, ['-hide_banner', '-encoders'], (e, so) => r(/h264_videotoolbox/.test(so || ''))));
    out.vtEncode = await new Promise(r => execFile(ff, ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=640x360:rate=30:duration=2', '-c:v', 'h264_videotoolbox', '-b:v', '1M', '-f', 'null', '-'], e => r(e ? String(e.message).slice(0, 300) : 'ok')));
    await new Promise(r => setTimeout(r, 11000)); out.goodPage = pageVer(GOOD); // the page started, so it's kept as the fallback
    // Open With: a PDF opened while the Images tab shows lands in the PDF tab, waiting for Go
    await win.webContents.executeJavaScript(`setTab('img')`);
    fs.mkdirSync(SMOKE, { recursive: true });
    const pdf = path.join(SMOKE, 'open-with-test.pdf');
    fs.writeFileSync(pdf, '%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj 3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n');
    clearTimeout(openTimer); pendingOpen.push(pdf);
    out.openFiles = await deliverOpen();
    await new Promise(r => setTimeout(r, 1000));
    out.openWith = await win.webContents.executeJavaScript(`({tab: document.documentElement.dataset.tab, listed: [...document.querySelectorAll('.row .nm')].some(e => e.textContent.includes('open-with-test'))})`);
    out.openWith.other = await win.webContents.executeJavaScript(`fetch('shrinkfile://open/nope').then(r => r.status, () => 'error')`); // only opened files are served
    win.setBounds({ x: 40, y: 40, width: 1200, height: 820 }); await new Promise(r => setTimeout(r, 1200));
    fs.mkdirSync(SMOKE, { recursive: true });
    fs.writeFileSync(path.join(SMOKE, 'window.png'), (await win.webContents.capturePage()).toPNG());
  } catch (e) { out.error = String(e && e.stack || e); }
  fs.mkdirSync(SMOKE, { recursive: true });
  fs.writeFileSync(path.join(SMOKE, 'smoke.json'), JSON.stringify(out, null, 2));
  app.quit();
}

// About: the Shrink version people know (the page's, e.g. 2.34) first, the app's own version under it
async function about() {
  let v = '';
  try { const r = await net.fetch(ORIGIN + '/version.json', { cache: 'no-store' }); v = (await r.json()).version || ''; } catch (e) {}
  if (!v) try { v = JSON.parse(read(path.join(HELPER_HOME, 'web', 'version.json'))).version || ''; } catch (e) {}
  app.setAboutPanelOptions({ applicationName: 'Shrink Studio', applicationVersion: v ? 'Shrink ' + v : 'Shrink', version: 'Mac app ' + APP_VERSION });
  app.showAboutPanel();
}

// ---------- start ----------
function menu() {
  const t = [
    { label: app.name, submenu: [
      { label: 'About Shrink Studio', click: about }, { type: 'separator' },
      { label: 'Add “Shrink with Shrink Studio” to Finder', click: () => addQuickAction(true) },
      { type: 'separator' }, { role: 'services' }, { type: 'separator' },
      { role: 'hide' }, { role: 'hideOthers' }, { role: 'unhide' }, { type: 'separator' }, { role: 'quit' },
    ] },
    { label: 'File', submenu: [{ role: 'close' }] },
    { role: 'editMenu' },
    { label: 'View', submenu: [{ role: 'reload' }, { role: 'forceReload' }, { type: 'separator' }, { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' }, { type: 'separator' }, { role: 'toggleDevTools' }] },
    { role: 'windowMenu' },
    { role: 'help', submenu: [
      { label: 'Shrink Studio on GitHub', click: () => shell.openExternal(`https://github.com/${REPO}/releases`) },
      { label: 'Load the newest Shrink page', click: () => recover('reloaded from the menu', true) },
      { label: 'Show the helper’s log', click: () => shell.showItemInFolder(LOG) },
    ] },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(t));
}

app.whenReady().then(async () => {
  menu();
  session.defaultSession.setPermissionRequestHandler((wc, perm, cb, d) => cb(String(d && d.requestingUrl || wc.getURL()).startsWith(ORIGIN) && ['clipboard-read', 'clipboard-sanitized-write', 'fullscreen'].includes(perm)));
  serveOpened();
  try { install(); } catch (e) { log('install:', e.stack || e); }
  startHelper();
  if (SMOKE) return smoke();
  addQuickAction(false);
  await openShrink();
  setInterval(() => { if (!helper && !quitting) startHelper(); }, 5000); // a helper left by an earlier run may stop (to update itself): start ours
  setTimeout(checkAppUpdate, 20000);
  setInterval(checkAppUpdate, 6 * 3600 * 1000);
});
app.on('activate', () => { if (!win) openShrink(); });
app.on('window-all-closed', () => app.quit());
app.on('before-quit', () => { quitting = true; });
app.on('will-quit', () => {
  if (helper) { try { helper.kill('SIGTERM'); } catch (e) {} }
});
