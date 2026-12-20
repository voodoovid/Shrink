// Shrink Studio starts here. It runs the newest copy of the app's own code: the one inside the app, or a newer one
// the app downloaded into ~/Library/Application Support/ShrinkStudio/app/<version>. Updating that way never touches
// the app in Applications, so macOS asks for no permission (an unsigned app may not replace itself there).
// The downloaded code is used only if it was made for this same Electron, and is skipped after 3 starts in a row
// that never got the Shrink page working (main.js resets the count once the page works).
const { app } = require('electron');
const fs = require('fs');
const path = require('path');

const HOME = process.env.SHRINK_APP_HOME || path.join(app.getPath('appData'), 'ShrinkStudio');
const CODE = path.join(HOME, 'app');
const read = p => { try { return JSON.parse(fs.readFileSync(p, 'utf8')); } catch (e) { return null; } };
const ver = s => String(s || '0').split('.').map(n => parseInt(n, 10) || 0);
const newer = (a, b) => { const x = ver(a), y = ver(b); for (let i = 0; i < Math.max(x.length, y.length); i++) { if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); } return false; };
const major = s => String(s || '').replace(/^[^\d]*/, '').split('.')[0];

const bundled = read(path.join(__dirname, 'package.json')) || {};
let use = __dirname;
try {
  const cur = read(path.join(CODE, 'current.json')); // {"version": "1.2.1"}
  const dir = cur && /^[\d.]+$/.test(cur.version || '') ? path.join(CODE, cur.version) : '';
  const pkg = dir && read(path.join(dir, 'package.json'));
  const tries = (read(path.join(CODE, 'starts.json')) || {}).count || 0;
  if (pkg && pkg.version === cur.version && newer(pkg.version, bundled.version) && fs.existsSync(path.join(dir, 'main.js'))
      && major((pkg.devDependencies || {}).electron) === major(process.versions.electron) && tries < 3) {
    fs.writeFileSync(path.join(CODE, 'starts.json'), JSON.stringify({ count: tries + 1 }));
    use = dir;
  }
} catch (e) {}

global.shrinkBoot = { dir: use, bundled: bundled.version, codeHome: CODE };
if (use !== __dirname) {
  try { require(path.join(use, 'main.js')); }
  catch (e) { // the downloaded code is broken: the one inside the app
    try { fs.writeFileSync(path.join(CODE, 'starts.json'), JSON.stringify({ count: 99, error: String(e && e.stack || e).slice(0, 500) })); } catch (x) {}
    global.shrinkBoot.dir = __dirname;
    require('./main.js');
  }
} else require('./main.js');
