"""Shrink helper: runs on this Mac only and gives Shrink its "YouTube to MP3" row.

It listens on 127.0.0.1 (this computer only, never the network), shows the same Shrink
page that is on the web, and does the one thing a web page can't: fetch the sound of a
YouTube video. Installed by helper.sh into ~/ShrinkHelper.
"""
import json, os, re, shutil, subprocess, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HELPER_VERSION = '1.1'
PORT = 8130
SITE = os.environ.get('SHRINK_SITE', 'https://voodoovid.github.io/Shrink/')
APP = Path(os.environ.get('SHRINK_HOME', Path.home() / 'ShrinkHelper'))
WEB, WORK, BIN = APP / 'web', APP / 'work', APP / 'bin'
WATCH = 'https://www.youtube.com/watch?v='
TEST_ID = 'jNQXAC9IVRw'  # "Me at the zoo", 19 seconds
PAGES = {'index.html': 'text/html; charset=utf-8', 'version.json': 'application/json', 'manifest.json': 'application/json',
         'apple-touch-icon.png': 'image/png', 'favicon-32.png': 'image/png', 'icon-192.png': 'image/png', 'icon-512.png': 'image/png'}
KBPS = {'128', '192', '320'}
ID = re.compile(r'[\w-]{11}', re.A)

lock = threading.RLock()
videos = {}     # id -> what we know about a video: stage, pct, title, error...
mp3s = {}       # (id, kbps) -> {'pct', 'error', 'file'}
running = {}    # id -> the program working on it, so it can be cancelled
busy = 0        # how many jobs or tests are under way (no restarts meanwhile)


class Busy:
    def __enter__(self):
        global busy
        with lock: busy += 1
    def __exit__(self, *a):
        global busy
        with lock: busy -= 1


def env():
    e = dict(os.environ, PYTHONUTF8='1')
    e['PATH'] = os.pathsep.join([str(BIN), '/usr/bin', '/bin', e.get('PATH', '')])
    return e


def deno():
    return Path(sys.executable).parent / 'deno'


def link_ffmpeg():
    import imageio_ffmpeg
    BIN.mkdir(parents=True, exist_ok=True)
    real, link = imageio_ffmpeg.get_ffmpeg_exe(), BIN / 'ffmpeg'
    if not link.exists() or os.path.realpath(link) != os.path.realpath(real):
        link.unlink(missing_ok=True)
        link.symlink_to(real)


def ytdlp(*args):
    return [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist', '--no-warnings', '--color', 'never',
            '--ffmpeg-location', str(BIN), '--js-runtimes', f'deno:{deno()}', *args]


def plain(err):
    """Turn the engine's error into something readable."""
    e = err.lower()
    for words, msg in [
        (('not a bot', 'confirm you'), 'YouTube is asking for a sign-in check right now. Try again later'),
        (('confirm your age', 'age-restricted', 'inappropriate for some'), 'This video is age-restricted, so it can’t be fetched'),
        (('members-only', 'join this channel'), 'This video is for channel members only'),
        (('private video',), 'This video is private'),
        (('live event', 'premieres in', 'is_live', 'does not pass filter'), 'Live or upcoming videos can’t be converted until they finish'),
        (('not available in your country', 'in your country'), 'This video isn’t available in your country'),
        (('drm',), 'This video is copy-protected'),
        (('video unavailable', 'has been removed', 'not available', 'incomplete youtube id'), 'This video isn’t available'),
        (('resolve host', 'failed to resolve', 'timed out', 'urlopen error', 'network is', 'unable to connect', 'proxy'), 'Couldn’t reach YouTube. Check the internet connection'),
        (('403', 'signature', 'nsig', 'challenge', 'requested format'), 'YouTube changed something. Open the YouTube test and press Update engine'),
    ]:
        if any(w in e for w in words): return msg
    last = [x for x in err.strip().splitlines() if x.strip()]
    return 'Couldn’t get this video' + (': ' + re.sub(r'^ERROR:\s*(\[[^\]]*\]\s*[\w-]*:?\s*)?', '', last[-1])[:160] if last else '')


# ---------- fetching and converting ----------
def fetch(vid, v):
    d = WORK / vid
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    cmd = ytdlp('--progress', '--newline', '--no-simulate', '-f', 'ba/b', '--match-filters', '!is_live & live_status!=?is_upcoming',
                '--write-thumbnail', '--no-mtime', '--retries', '5',
                '--progress-template', 'download:PCT %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s',
                '--print', 'before_dl:META %(.{title,channel,uploader,duration})j',
                '-o', str(d / 'sound.%(ext)s'), '--', WATCH + vid)
    with open(d / 'err.txt', 'w+', encoding='utf-8') as ef:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef, text=True, encoding='utf-8', errors='replace', env=env())
        running[vid] = p
        out = ''
        for line in p.stdout:
            if line.startswith('META '):
                m = json.loads(line[5:])
                v.update(title=m.get('title') or vid, artist=m.get('channel') or m.get('uploader') or '', duration=m.get('duration') or 0, stage='download')
            elif line.startswith('PCT '):
                n = [float(x) if x.replace('.', '', 1).isdigit() else 0 for x in line.split()[1:4]]
                total = n[1] or n[2]
                if total: v['pct'] = min(1, n[0] / total)
            else: out += line
        p.wait()
        running.pop(vid, None)
        ef.seek(0)
        err = ef.read()
    if v.get('cancel'): raise RuntimeError('Cancelled')
    pics = {'.jpg', '.jpeg', '.png', '.webp'}
    files = [f for f in d.glob('sound.*') if f.suffix not in ('.part', '.ytdl', '.mp3')]
    sound = [f for f in files if f.suffix.lower() not in pics]
    if p.returncode or not sound:
        if not err.strip() and not sound and 'title' not in v: err = out + ' does not pass filter'
        print(vid, err, out, file=sys.stderr, flush=True)
        raise RuntimeError(plain(err or out))
    v.update(sound=str(sound[0]), pic=next((str(f) for f in files if f.suffix.lower() in pics), ''), stage='ready', pct=1)


def convert(vid, v, kbps, m):
    part, out = WORK / vid / f'{kbps}.part.mp3', WORK / vid / f'{kbps}.mp3'
    def go(pic):
        cmd = [str(BIN / 'ffmpeg'), '-nostdin', '-y', '-v', 'error', '-progress', 'pipe:1', '-i', v['sound']]
        if pic: cmd += ['-i', pic, '-map', '0:a:0', '-map', '1:v:0', '-c:v', 'mjpeg', '-pix_fmt', 'yuvj420p', '-disposition:v', 'attached_pic']
        else: cmd += ['-map', '0:a:0']
        cmd += ['-map_metadata', '-1', '-c:a', 'libmp3lame', '-b:a', kbps + 'k', '-id3v2_version', '3',
                '-metadata', 'title=' + v['title'], '-metadata', 'artist=' + v['artist'], str(part)]
        with open(WORK / vid / 'err.txt', 'w+', encoding='utf-8') as ef:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef, text=True, env=env())
            running[vid] = p
            for line in p.stdout:
                if line.startswith('out_time_us=') and v['duration']:
                    try: m['pct'] = max(0, min(1, int(line[12:]) / 1e6 / v['duration']))
                    except ValueError: pass
            p.wait()
            running.pop(vid, None)
            ef.seek(0)
            if p.returncode: print(vid, ef.read(), file=sys.stderr, flush=True)
        return p.returncode == 0
    if not go(v['pic']) and not v.get('cancel'):
        if not (v['pic'] and go('')): raise RuntimeError('Couldn’t convert this video’s sound')
    if v.get('cancel'): raise RuntimeError('Cancelled')
    part.replace(out)
    m.update(file=str(out), pct=1)


def work_video(vid, v):
    with Busy():
        try: fetch(vid, v)
        except Exception as e: v['error'] = str(e) or 'Couldn’t get this video'


def work_mp3(vid, v, kbps, m):
    with Busy():
        try: convert(vid, v, kbps, m)
        except Exception as e: m['error'] = str(e)


def job(vid, kbps, fresh):
    """Start, or report on, one video at one quality. Safe to call again and again."""
    with lock:
        v = videos.get(vid)
        if v and fresh and (v.get('error') or any(k[0] == vid and m.get('error') for k, m in mp3s.items())):
            videos.pop(vid)
            for k in [k for k in mp3s if k[0] == vid]: mp3s.pop(k)
            v = None
        if not v:
            v = videos[vid] = {'stage': 'look', 'pct': 0, 'at': time.time()}
            threading.Thread(target=work_video, args=(vid, v), daemon=True).start()
        v['at'] = time.time()
        r = {'stage': v['stage'], 'pct': v['pct'], 'title': v.get('title', ''), 'error': v.get('error')}
        if v['stage'] == 'ready' and not r['error']:
            m = mp3s.get((vid, kbps))
            if not m:
                m = mp3s[vid, kbps] = {'pct': 0}
                threading.Thread(target=work_mp3, args=(vid, v, kbps, m), daemon=True).start()
            r.update(stage='done' if m.get('file') else 'mp3', pct=m['pct'], error=m.get('error'))
        return r


def cancel(vid):
    with lock:
        v, p = videos.get(vid), running.get(vid)
        if v and (p or v['stage'] != 'ready'):
            v['cancel'], v['error'] = True, 'Cancelled'
            if p: p.terminate()


# ---------- the green/red test ----------
def run(cmd, secs=90):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=secs, env=env())
    if r.returncode: raise RuntimeError(r.stderr.strip() or r.stdout.strip() or 'It stopped with an error')
    return r.stdout.strip()


def test(name):
    with Busy():
        try:
            if name == 'engine':
                d = run([str(deno()), '--version'], 60).split()[1]
                return True, f'yt-dlp {run(ytdlp("--version"))} · Deno {d}'
            if name == 'mp3':
                WORK.mkdir(parents=True, exist_ok=True)
                f = WORK / 'test.mp3'
                run([str(BIN / 'ffmpeg'), '-nostdin', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'sine=440:duration=2', '-b:a', '192k', str(f)])
                n = f.stat().st_size
                f.unlink()
                return n > 20000, f'Made a 2-second test MP3 ({n // 1024} KB)'
            if name == 'youtube':
                return True, 'Found “' + run(ytdlp('--print', 'title', '--', WATCH + TEST_ID)) + '”'
            if name == 'full':
                with lock:  # always a fresh download, so the light means something
                    if TEST_ID not in running:
                        videos.pop(TEST_ID, None)
                        for k in [k for k in mp3s if k[0] == TEST_ID]: mp3s.pop(k)
                job(TEST_ID, '192', True)
                end = time.time() + 150
                while time.time() < end:
                    r = job(TEST_ID, '192', False)
                    if r['error']: return False, r['error']
                    if r['stage'] == 'done':
                        return True, f'Downloaded a 19-second video and made an MP3 ({os.path.getsize(mp3s[TEST_ID, "192"]["file"]) // 1024} KB)'
                    time.sleep(.3)
                return False, 'Took too long'
            return False, 'Unknown test'
        except subprocess.TimeoutExpired: return False, 'Took too long'
        except Exception as e:
            print('test', name, e, file=sys.stderr, flush=True)
            return False, plain(str(e)) if name == 'youtube' else str(e)[:200]


# ---------- keeping everything up to date ----------
def update_engine():
    with Busy():
        run([str(BIN / 'uv'), 'pip', 'install', '-q', '--python', sys.executable, '-U', 'yt-dlp[default]', 'deno', 'imageio-ffmpeg'], 600)
        link_ffmpeg()
        (APP / 'engine-checked').write_text(str(time.time()))
        return run(ytdlp('--version'))


def get(name):
    import certifi, ssl
    ctx = ssl.create_default_context(cafile=os.environ.get('SSL_CERT_FILE') or certifi.where())
    with urllib.request.urlopen(f'{SITE}{name}?t={int(time.time())}', timeout=20, context=ctx) as r: return r.read()


web_lock, web_at = threading.Lock(), 0


def refresh_web(force=False):
    """Copy the newest Shrink page from the web, so this copy never falls behind."""
    global web_at
    if not web_lock.acquire(blocking=force): return
    try:
        if not force and time.time() - web_at < 30: return
        web_at = time.time()
        WEB.mkdir(parents=True, exist_ok=True)
        ver = get('version.json')
        have = WEB / 'version.json'
        if not have.exists() or have.read_bytes() != ver or not all((WEB / n).exists() for n in PAGES):
            new = {n: get(n) for n in PAGES if n != 'version.json'}
            if f"VERSION = '{json.loads(ver)['version']}'".encode() not in new['index.html']: return  # site is mid-update: next time
            new['version.json'] = ver  # last, so the page is already in place when it's announced
            for n, data in new.items():
                (WEB / (n + '.new')).write_bytes(data)
                (WEB / (n + '.new')).replace(WEB / n)
        me, code = Path(__file__).resolve(), get('helper.py')
        if code != me.read_bytes() and b"HELPER_VERSION = '" in code:
            compile(code, 'helper.py', 'exec')  # never swap in a broken copy
            with lock:
                if busy: return
                tmp = me.with_suffix('.new')
                tmp.write_bytes(code)
                tmp.replace(me)
                print('helper updated, restarting', flush=True)
                os._exit(0)  # macOS starts it again straight away
    except Exception as e: print('refresh:', e, file=sys.stderr, flush=True)
    finally: web_lock.release()


def caretaker():
    while True:
        try:
            refresh_web()
            for vid, v in list(videos.items()):  # MP3s are handed to Shrink; leftovers go after a day
                if time.time() - v['at'] > 86400 and vid not in running:
                    with lock:
                        videos.pop(vid, None)
                        for k in [k for k in mp3s if k[0] == vid]: mp3s.pop(k)
                    shutil.rmtree(WORK / vid, ignore_errors=True)
            mark = APP / 'engine-checked'
            if not busy and (not mark.exists() or time.time() - mark.stat().st_mtime > 86400): update_engine()
        except Exception as e: print('caretaker:', e, file=sys.stderr, flush=True)
        time.sleep(600)


# ---------- saving into a folder the user picks (any browser can use this) ----------
SETTINGS = APP / 'settings.json'


def settings():
    try: return json.loads(SETTINGS.read_text())
    except Exception: return {}


def save_dir():
    d = settings().get('save_dir')
    return Path(d) if d and Path(d).is_dir() else None


def pick_dir(reset=False):
    s = settings()
    if reset: s.pop('save_dir', None)
    else:
        start = save_dir() or Path.home() / 'Downloads'
        script = ('activate\n'
                  f'POSIX path of (choose folder with prompt "Where should Shrink save files?" default location POSIX file {json.dumps(str(start))})')
        r = subprocess.run(['osascript', '-e', script], capture_output=True, text=True, timeout=600)
        if r.returncode: return {}  # cancelled
        s['save_dir'] = r.stdout.strip().rstrip('/') or '/'
    SETTINGS.write_text(json.dumps(s))
    return dir_info()


def dir_info():
    d = save_dir()
    return {'path': str(d), 'name': d.name or str(d)} if d else {}


def clean_name(name):
    name = re.sub(r'[\x00-\x1f/\\:]+', '-', name).strip().lstrip('.')[:200]
    return name or 'Shrink file'


def unique(d, name):
    p = d / name
    stem, ext = os.path.splitext(name)
    n = 2
    while p.exists():
        p = d / f'{stem} {n}{ext}'
        n += 1
    return p


# ---------- the local web server ----------
class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass

    def send(self, code, body, kind='application/json'):
        if not isinstance(body, bytes): body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try: self.route()
        except (BrokenPipeError, ConnectionResetError): pass

    def do_POST(self):
        try: self.route_post()
        except (BrokenPipeError, ConnectionResetError): pass

    def route_post(self):
        port = self.server.server_address[1]
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'): return self.send(403, {'error': 'This computer only'})
        if self.headers.get('X-Shrink') != '1': return self.send(403, {'error': 'Shrink only'})
        u = urlsplit(self.path)
        q = {k: x[0] for k, x in parse_qs(u.query).items()}
        if u.path != '/api/save': return self.send(404, {'error': 'Not found'})
        d = save_dir()
        if not d: return self.send(400, {'error': 'Choose a folder first'})
        try: left = int(self.headers.get('Content-Length', ''))
        except ValueError: return self.send(411, {'error': 'No file was sent'})
        dest = unique(d, clean_name(q.get('name', '')))
        part = dest.with_name('.' + dest.name + '.part')
        try:
            with open(part, 'wb') as f:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk: raise ConnectionError('cut off')
                    f.write(chunk)
                    left -= len(chunk)
            dest = unique(d, dest.name)  # in case another save took the name meanwhile
            part.replace(dest)
        except Exception as e:
            part.unlink(missing_ok=True)
            print('save:', e, file=sys.stderr, flush=True)
            self.close_connection = True
            return self.send(500, {'error': 'Couldn’t save into ' + d.name})
        return self.send(200, {'name': dest.name})

    def route(self):
        port = self.server.server_address[1]
        if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'): return self.send(403, {'error': 'This computer only'})
        u = urlsplit(self.path)
        q = {k: x[0] for k, x in parse_qs(u.query).items()}
        if not u.path.startswith('/api/'):
            name = u.path.lstrip('/') or 'index.html'
            if name not in PAGES: return self.send(404, {'error': 'Not found'})
            if name in ('index.html', 'version.json'): threading.Thread(target=refresh_web, daemon=True).start()
            if not (WEB / name).exists(): refresh_web(True)
            if not (WEB / name).exists(): return self.send(503, 'Shrink needs the internet the first time it opens. Connect, then reload.'.encode(), 'text/plain; charset=utf-8')
            return self.send(200, (WEB / name).read_bytes(), PAGES[name])
        # only Shrink's own page may use these: other websites can't send this header here
        if self.headers.get('X-Shrink') != '1': return self.send(403, {'error': 'Shrink only'})
        what = u.path[5:]
        if what == 'hello': return self.send(200, {'helper': HELPER_VERSION})
        if what == 'savedir': return self.send(200, dir_info())
        if what == 'pickdir':
            try: return self.send(200, pick_dir(q.get('reset') == '1'))
            except subprocess.TimeoutExpired: return self.send(200, {})
            except Exception as e: return self.send(200, {'error': 'Couldn’t open the folder picker: ' + str(e)[:120]})
        if what == 'test':
            ok, txt = test(q.get('name', ''))
            return self.send(200, {'ok': ok, 'text': txt})
        if what == 'update':
            try: return self.send(200, {'ok': True, 'text': 'Engine is up to date: yt-dlp ' + update_engine()})
            except Exception as e: return self.send(200, {'ok': False, 'text': 'Couldn’t update the engine: ' + str(e)[:160]})
        vid, kbps = q.get('id', ''), q.get('kbps', '')
        if not ID.fullmatch(vid) or kbps not in KBPS: return self.send(400, {'error': 'That isn’t a YouTube video link'})
        if what == 'job': return self.send(200, job(vid, kbps, q.get('fresh') == '1'))
        if what == 'cancel':
            cancel(vid)
            return self.send(200, {'ok': True})
        if what == 'file':
            f = (mp3s.get((vid, kbps)) or {}).get('file')
            if not f or not os.path.exists(f): return self.send(404, {'error': 'Not ready'})
            self.send_response(200)
            self.send_header('Content-Type', 'audio/mpeg')
            self.send_header('Content-Length', str(os.path.getsize(f)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            with open(f, 'rb') as s: shutil.copyfileobj(s, self.wfile, 1 << 20)
            return
        self.send(404, {'error': 'Not found'})


def main():
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    link_ffmpeg()
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.daemon_threads = True
    threading.Thread(target=caretaker, daemon=True).start()
    print(f'Shrink helper {HELPER_VERSION} on http://127.0.0.1:{PORT}', flush=True)
    srv.serve_forever()


if __name__ == '__main__': main()
