"""Shrink helper: gives Shrink its YouTube and Social video tabs.

It listens on 127.0.0.1 (this computer only), shows the same Shrink page that is on the
web, and does the one thing a web page can't: fetch the sound of a YouTube video.
Installed by helper.sh into ~/ShrinkHelper.

Home network (off unless turned on in Settings › Mac helper on this Mac): the helper also
answers iPhones and iPads on the same home network, only from private addresses, and only
for the fetching jobs, after they enter this Mac's pairing code. Saving, Finder, window and
folder actions stay this-Mac-only.
"""
import base64, hashlib, hmac, importlib, importlib.util, ipaddress, json, secrets, socket, os, re, shutil, subprocess, sys, threading, time, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HELPER_VERSION = '1.31'
PORT = 8130
SITE = os.environ.get('SHRINK_SITE', 'https://voodoovid.github.io/Shrink/')
APP = Path(os.environ.get('SHRINK_HOME', Path.home() / 'ShrinkHelper'))
WEB, WORK, BIN = APP / 'web', APP / 'work', APP / 'bin'
WATCH = 'https://www.youtube.com/watch?v='
TEST_ID = 'jNQXAC9IVRw'  # "Me at the zoo", 19 seconds
PAGES = {'index.html': 'text/html; charset=utf-8', 'version.json': 'application/json', 'manifest.json': 'application/json',
         'apple-touch-icon.png': 'image/png', 'favicon-32.png': 'image/png', 'icon-192.png': 'image/png', 'icon-512.png': 'image/png'}
KBPS = {'128', '192', '320'}
HEIGHTS = {'360', '480', '720', '1080', '2160'}
LIST = re.compile(r'[\w-]{10,64}', re.A)
ID = re.compile(r'[\w-]{11}', re.A)

lock = threading.RLock()
videos = {}     # id -> what we know about a video: stage, pct, title, error...
mp3s = {}       # (id, kbps) -> {'pct', 'error', 'file'}
mp4s = {}       # (id, height) -> {'stage', 'pct', 'title', 'error', 'file', 'at'}
webs = {}      # key -> one Social video link: {'url', 'kind', 'stage', 'pct', 'title', 'error', 'file', 'at'}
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


def private_on():
    return bool(settings().get('private'))


def elog(*a):
    """An error note for log.txt, unless downloads are private (then nothing names what was fetched)."""
    if not private_on(): print(*a, file=sys.stderr, flush=True)


# ---------- 1.27 (Thomas): private downloads: work files live on a memory disk and go as soon as Shrink has them ----------
RAM = APP / 'ram'
RAM_DEV = APP / 'ram.dev'
ram_state = {'ok': False, 'why': ''}


def _ram_detach():
    dev = RAM_DEV.read_text().strip() if RAM_DEV.exists() else ''
    if re.fullmatch(r'/dev/disk\d+', dev):
        subprocess.run(['/usr/bin/hdiutil', 'detach', '-force', dev], capture_output=True, timeout=60)
    RAM_DEV.unlink(missing_ok=True)


def ram_on():
    """A 4 GB memory disk at ~/ShrinkHelper/ram (memory is only used as files are written; hidden from Finder; never indexed)."""
    global WORK
    if ram_state['ok'] and os.path.ismount(RAM): WORK = RAM / 'work'; WORK.mkdir(exist_ok=True); return True
    _ram_detach()
    dev = ''
    try:
        out = subprocess.run(['/usr/bin/hdiutil', 'attach', '-nomount', 'ram://8388608'], capture_output=True, text=True, timeout=60).stdout.strip()
        dev = out.split()[0] if out else ''
        if not re.fullmatch(r'/dev/disk\d+', dev): raise RuntimeError('no memory disk')
        RAM_DEV.write_text(dev)
        if subprocess.run(['/sbin/newfs_hfs', '-v', 'Shrink Private', dev], capture_output=True, timeout=120).returncode: raise RuntimeError('format failed')
        RAM.mkdir(exist_ok=True)
        subprocess.run(['/usr/sbin/diskutil', 'mount', '-mountOptions', 'nobrowse', '-mountPoint', str(RAM), dev], capture_output=True, timeout=60)
        if not os.path.ismount(RAM): raise RuntimeError('mount failed')
        (RAM / '.metadata_never_index').touch()  # Spotlight stays out
        (RAM / 'work').mkdir(exist_ok=True)
        WORK = RAM / 'work'
        ram_state.update(ok=True, why='')
        return True
    except Exception as e:
        _ram_detach()
        ram_state.update(ok=False, why=str(e)[:200])
        WORK = APP / 'work'; WORK.mkdir(parents=True, exist_ok=True)
        return False


def ram_off():
    global WORK
    WORK = APP / 'work'; WORK.mkdir(parents=True, exist_ok=True)
    _ram_detach()
    ram_state.update(ok=False, why='')


def set_private(on):
    with lock:
        s = settings(); s['private'] = bool(on); SETTINGS.write_text(json.dumps(s))
        work_purge()  # what was downloaded before goes either way
        if on: ram_on()
        else: ram_off()
    return private_info()


def private_info():
    return {'on': private_on(), 'memory': bool(ram_state['ok'] and os.path.ismount(RAM))}


def forget_after_send(kind, key):
    """Private: once Shrink has the file, the helper keeps nothing of it."""
    if not private_on(): return
    with lock:
        if kind == 'w': webs.pop(key, None); shutil.rmtree(WORK / ('w' + key), ignore_errors=True)
        else:
            videos.pop(key, None)
            for dct in (mp3s, mp4s):
                for k in [k for k in dct if k[0] == key]: dct.pop(k)
            shutil.rmtree(WORK / key, ignore_errors=True)


def ytdlp(*args):
    px = proxy_url()  # Settings › Proxy: every fetch goes through it, or fails (never quietly around it)
    via = ['--proxy', px, '--downloader', 'm3u8:native', '--socket-timeout', '15', '--extractor-retries', '1'] if px else []  # 1.30: a VPN place that doesn't answer fails in seconds, not minutes  # native: ffmpeg would ignore a SOCKS proxy
    return [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist', '--no-warnings', '--color', 'never',
            '--ffmpeg-location', str(BIN), '--js-runtimes', f'deno:{deno()}', *(['--no-cache-dir'] if private_on() else []), *via, *args]


def plain(err):
    """Turn the engine's error into something readable."""
    e, px = err.lower(), proxy_url()
    for words, msg in [
        # through a VPN, YouTube often blocks the VPN's address (429 Too Many Requests, or a bot check): say so, and what to do
        *([(('429', 'too many requests', 'not a bot', 'confirm you’re', "confirm you're"), 'YouTube is blocking this VPN place right now. Pick another place in Settings › VPN, or turn the VPN off')] if px else []),
        (('not a bot', 'confirm you’re', "confirm you're"), 'YouTube is asking for a sign-in check right now. Try again later'),
        (('confirm your age', 'age-restricted', 'inappropriate for some'), 'This video is age-restricted, so it can’t be fetched'),
        (('members-only', 'join this channel'), 'This video is for channel members only'),
        (('private video',), 'This video is private'),
        (('live event', 'premieres in', 'is_live', 'does not pass filter'), 'Live or upcoming videos can’t be converted until they finish'),
        (('not available in your country', 'in your country'), 'This video isn’t available in your country'),
        (('drm',), 'This video is copy-protected'),
        (('video unavailable', 'has been removed', 'not available', 'incomplete youtube id'), 'This video isn’t available'),
        *([(('authentication failed', 'auth failed', 'rejected', '407 proxy authentication'), 'The VPN didn’t accept the user name and password. Check Settings › VPN')] if px else []),
        *([(('407', 'socks', 'proxy', 'tunnel failed', 'tunnel connection failed'), 'The VPN didn’t work. Check Settings › VPN, or turn it off')] if px else []),
        (('resolve host', 'failed to resolve', 'timed out', 'urlopen error', 'network is', 'unable to connect', 'proxy', 'tunnel failed', 'could not resolve', 'connection refused'),
         'Couldn’t reach YouTube. Check the internet connection' + (', or Settings › VPN' if px else '')),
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
        elog(vid, err, out)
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
            if p.returncode: elog(vid, ef.read())
        return p.returncode == 0
    if not go(v['pic']) and not v.get('cancel'):
        if not (v['pic'] and go('')): raise RuntimeError('Couldn’t convert this video’s sound')
    if v.get('cancel'): raise RuntimeError('Cancelled')
    part.replace(out)
    m.update(file=str(out), pct=1)


# ---------- VPN failover: a VPN city that fails is swapped for another in the same country (never for no VPN) ----------
NORD_PLACES = {'us': ['us', 'atlanta.us', 'chicago.us', 'dallas.us', 'los-angeles.us', 'new-york.us', 'phoenix.us'],
               'nl': ['nl', 'amsterdam.nl'], 'se': ['se', 'stockholm.se']}
COUNTRY = {'us': 'United States', 'nl': 'Netherlands', 'se': 'Sweden'}
# 1.22: TorGuard's proxy is only in Canada (torguard.net/socksproxyserverstatus.php): any city, one Montreal and one Toronto server
TG_PLACES = {'proxy.torguard.org': 'Canada (any city)', '146.70.27.218': 'Montreal', '68.71.244.10': 'Toronto'}
NORD_HOST = re.compile(r'(?:([a-z-]+)\.)?([a-z]{2})\.socks\.nordhold\.net', re.A)
vpn_bad = {}     # host -> when it last failed
vpn_lock = threading.Lock()
vpn_note = {}    # the last switch: {'t', 'text'}


def place_name(host):
    if host in TG_PLACES: return TG_PLACES[host]
    m = NORD_HOST.fullmatch(host)
    if not m: return host
    return m.group(1).replace('-', ' ').title() if m.group(1) else COUNTRY.get(m.group(2), m.group(2).upper())


def vpn_trouble(msg):
    """Did this fail because of the VPN place (blocked, refused, timed out), rather than the video itself?
    A refused login isn't the place's fault: switching would only fail again (and log in to more places)."""
    return 'VPN' in (msg or '') and 'user name and password' not in msg


SERVICE_NAME = {'nord': 'Nord', 'torguard': 'TorGuard', 'windscribe': 'Windscribe', 'other': 'your other VPN'}


_job = threading.local()  # 1.28: each download keeps its own VPN choice, so a YouTube and an Instagram download never switch each other's
gate_at = {}  # proxy url -> when it last answered (for vpn_gate)


login_ok = {}     # 1.31: (user, password) -> when the VPN last let it in
login_pause = {}  # (user, password) -> until when it's left alone: Nord pauses a login for a few minutes after a burst


def _lkey(p): return (p.get('user', ''), hashlib.sha256(p.get('pass', '').encode()).hexdigest()[:16])


def login_good(p):
    if p.get('user'): login_ok[_lkey(p)] = time.time()


def login_refused(p, msg):
    """Thomas, 2026-12-30: Nord refused a login that worked minutes before, then let it in again later. A login that has worked
    today isn't wrong: say the VPN is pausing it, and leave it alone for 5 minutes, rather than send him to retype it."""
    k = _lkey(p)
    if time.time() - login_ok.get(k, 0) < 24 * 3600:
        login_pause[k] = time.time() + 300
        return f'{SERVICE_NAME.get(p.get("service"), "The VPN")} is pausing logins after many tries. Wait a few minutes, then try again'
    return msg


def paused(p): return time.time() < login_pause.get(_lkey(p), 0)


def _usable(v):
    return bool(v.get('host')) and not (v.get('user') and not v.get('pass'))


def _places(svc, host):
    m = NORD_HOST.fullmatch(host or '')
    if m: return [f'{k}.socks.nordhold.net' for k in NORD_PLACES.get(m.group(2), [])]
    if svc == 'torguard' or host in TG_PLACES: return list(TG_PLACES)
    return [host]


def vpn_plan_all(site):
    p = settings().get('proxy') or {}; logins = saved_logins()
    return [dict(v, service=k, on=True) for k, v in logins.items() if _usable(v)] if p.get('on') else []


def vpn_plan(site):
    """The VPN settings to try for one download, in order: the service that works for this site (YouTube: TorGuard),
    then a second place of it, then the other saved service (two places at most each, so a site never sees a burst)."""
    s = settings(); p = s.get('proxy') or {}
    if not p.get('on'): return []
    logins = saved_logins(s)
    want = (s.get('vpn_site') or {}).get(site) or ('torguard' if site == 'YouTube' else None)
    plan, seen = [], set()
    for svc in [want, p.get('service'), *logins]:
        if not svc or svc in seen or svc not in logins or not _usable(logins[svc]): continue
        seen.add(svc); v = logins[svc]
        hosts = [v['host']] + [h for h in _places(svc, v['host']) if h != v['host']]
        good = [h for h in hosts if time.time() - vpn_bad.get(h, 0) >= 900] or hosts[:1]  # all failed lately: still try the saved one
        plan += [dict(v, service=svc, host=h, on=True) for h in good[:1 if svc == 'nord' else 2]]  # 1.31: Nord pauses logins after a burst: one place
    plan = [c for c in plan if not paused(c)] or plan[:0]
    return plan


def vpn_gate():
    """1.21 (Thomas): with the VPN on, check it works before downloading. If it doesn't, stop with a warning; never go around it."""
    p = getattr(_job, 'px', None) or settings().get('proxy') or {}
    if not p.get('on'): return
    px = proxy_url()
    if not px: raise RuntimeError('The VPN is on but not set up, so Shrink didn’t download. Finish it in Settings › VPN, or turn the VPN off')
    if time.time() - gate_at.get(px, 0) < 900: return  # answered within the last 15 minutes
    if paused(p): raise RuntimeError(login_refused(p, ''))
    try:
        _ipinfo(px); gate_at[px] = time.time(); login_good(p); return
    except Exception as e:
        if 'user name and password' in str(e): raise RuntimeError(login_refused(p, str(e)))
    if p.get('kind') == 'socks5':  # the address check may be down on its own: ask the VPN itself
        try: r = _socks_try(p['host'], int(p.get('port') or 1080), p.get('user', ''), p.get('pass', ''))
        except Exception: r = 'down'
        if r == 'ok': gate_at[px] = time.time(); login_good(p); return
        if r == 'login': raise RuntimeError(login_refused(p, f'{SERVICE_NAME.get(p.get("service"), "The VPN")} ({place_name(p["host"])}) didn’t accept the user name and password, so Shrink didn’t download. Press Test in Settings › VPN to check it'))
    raise RuntimeError('The VPN isn’t working right now, so Shrink didn’t download (nothing went around it). Pick another place in Settings › VPN, or turn the VPN off')


def vpn_worked(site, conf):
    """Remember what worked: this site's service, and that service's place."""
    with vpn_lock:
        s = settings(); changed = False
        if site and (s.get('vpn_site') or {}).get(site) != conf['service']: s.setdefault('vpn_site', {})[site] = conf['service']; changed = True
        lg = (s.get('proxies') or {}).get(conf['service'])
        if lg is not None and lg.get('host') != conf['host']: lg['host'] = conf['host']; changed = True
        if changed: SETTINGS.write_text(json.dumps(s))


def with_failover(do, m, site='YouTube'):
    """Run one download through the VPN; if a place fails, try the next one in vpn_plan (2 s apart)."""
    if not (settings().get('proxy') or {}).get('on'): return do()
    plan = vpn_plan(site)
    if not plan and any(paused(c) for c in vpn_plan_all(site)): raise RuntimeError(login_refused(next(c for c in vpn_plan_all(site) if paused(c)), ''))
    if not plan: raise RuntimeError('The VPN is on but not set up, so Shrink didn’t download. Finish it in Settings › VPN, or turn the VPN off')
    tried, last = [], None
    try:
        for i, conf in enumerate(plan):
            _job.px = conf; tried.append(conf['service'])
            try:
                vpn_gate(); r = do()
                vpn_worked(site, conf); login_good(conf)
                return r
            except Exception as e:
                if 'user name and password' in str(e) and not str(e).startswith('The VPN didn’t accept the user name and password, so'): e = RuntimeError(login_refused(conf, str(e)))
                login = 'user name and password' in str(e) or 'pausing logins' in str(e)
                print(f'VPN try {i + 1}/{len(plan)}: {conf["service"]} {conf["host"]} for {site}: {e}', flush=True)
                # 1.29: a refused login stops only this service; the other saved VPN still gets its turn
                if login and any(c['service'] != conf['service'] for c in plan[i + 1:]):
                    plan[i + 1:] = [c for c in plan[i + 1:] if c['service'] != conf['service']]
                elif m.get('cancel') or not vpn_trouble(str(e)): raise e
                vpn_bad[conf['host']] = time.time(); last = e
                if i + 1 < len(plan):
                    nxt = plan[i + 1]
                    text = (f'VPN: {place_name(conf["host"])} didn’t work, so Shrink switched to {place_name(nxt["host"])}' if nxt['service'] == conf['service']
                            else f'VPN: {SERVICE_NAME.get(conf["service"], "That VPN")} ' + ('didn’t accept the login' if login else 'was blocked') + f', so Shrink switched to {SERVICE_NAME.get(nxt["service"], nxt["service"])} ({place_name(nxt["host"])})')
                    m['vpn'] = text; vpn_note.update(t=time.time(), text=text); print(text, flush=True)
                    m.update(stage='look', pct=0)
                    time.sleep(2)
    finally:
        _job.px = None
    e, svcs = str(last), sorted(set(tried))
    if 'blocking' in e:
        who = e.split(' is blocking')[0]
        if len(svcs) > 1: raise RuntimeError(who + ' is blocking every VPN Shrink tried (' + ' and '.join(SERVICE_NAME.get(t, t) for t in svcs) + ') right now. Turn Shrink’s VPN off for this one, or try again later')
        if svcs == ['nord']: raise RuntimeError(who + ' is blocking Nord’s places right now. Try TorGuard in Settings › VPN. Or turn Shrink’s VPN off and connect the NordVPN app for the whole Mac')
    if 'pausing logins' in e: raise RuntimeError(e)
    raise RuntimeError(e + '. No other VPN places left to try')


def work_video(vid, v):
    with Busy():
        try: with_failover(lambda: fetch(vid, v), v)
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
        r = {'stage': v['stage'], 'pct': v['pct'], 'title': v.get('title', ''), 'error': v.get('error'), 'vpn': v.get('vpn')}
        if v['stage'] == 'ready' and not r['error']:
            m = mp3s.get((vid, kbps))
            if not m:
                m = mp3s[vid, kbps] = {'pct': 0}
                threading.Thread(target=work_mp3, args=(vid, v, kbps, m), daemon=True).start()
            r.update(stage='done' if m.get('file') else 'mp3', pct=m['pct'], error=m.get('error'))
        return r


# ---------- whole videos as MP4 ----------
# Photos and QuickTime take H.264 or HEVC (tagged hvc1) with AAC sound. AV1 and VP9 play on newer iPhones and in browsers,
# but not in Photos on many Macs. So: H.264 is fetched whenever the site has it at about the chosen size; anything
# else is fetched as it is and then made into HEVC with the Mac's own hardware (mac_friendly).
def video_pick(h):
    near = int(h) * 9 // 10  # H.264 a touch smaller (1078 lines, say) beats AV1 at exactly the size; both sides, for upright videos
    return ['-f', f"bv*[vcodec~='^(avc|h264)'][height>={near}][width>={near}]+ba/bv*+ba/b",
            '-S', f'res:{h},hdr:sdr,vcodec:h264,acodec:aac,ext:mp4:m4a', '--merge-output-format', 'mp4']


def media_info(f):
    """What's inside a video, read from ffmpeg's own description (there is no ffprobe here)."""
    t = subprocess.run([str(BIN / 'ffmpeg'), '-nostdin', '-hide_banner', '-i', str(f)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60, env=env()).stderr
    v, a = re.search(r'Stream #.*?: Video: (.*)', t), re.search(r'Stream #.*?: Audio: (.*)', t)
    d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', t)
    rate = lambda m: int(x[1]) * 1000 if m and (x := re.search(r'(\d+) kb/s', m[1])) else 0
    return {'v': v[1].split()[0].strip(',') if v else '', 'a': a[1].split()[0].strip(',') if a else '',
            'hvc1': bool(v and 'hvc1' in v[1]), 'pix': x[1] if v and (x := re.search(r'\b(yuvj?4\d\dp\w*)', v[1])) else '',
            'len': int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0, 'vb': rate(v), 'ab': rate(a)}


def mac_friendly(f, key, m):
    """Make a fetched video one that Photos and QuickTime open. Never bigger than what was fetched."""
    i = media_info(f)
    if not i['v']: return
    keep_v = i['v'] == 'h264' and i['pix'] in ('', 'yuv420p', 'yuvj420p') or i['v'] == 'hevc' and i['pix'] in ('', 'yuv420p', 'yuv420p10le')
    keep_a = i['a'] in ('', 'aac', 'mp3', 'alac', 'ac3', 'eac3')
    if keep_v and keep_a and (i['v'] != 'hevc' or i['hvc1']): return
    m.update(stage='fix', pct=0)
    size, out = f.stat().st_size, f.with_name(f.stem + '.fix.mp4')
    total = size * 8 / i['len'] if i['len'] else 0
    ab = max(48_000, min(160_000, i['ab'] or 128_000))
    vb = int(max(100_000, min(i['vb'] or 1e12, total - (i['ab'] or ab) if total else 1e12, 60_000_000) * .97))

    def go(enc, vb):
        cmd = [str(BIN / 'ffmpeg'), '-nostdin', '-y', '-v', 'error', '-progress', 'pipe:1', '-i', str(f), '-map', '0:v:0', '-map', '0:a:0?']
        if keep_v: cmd += ['-c:v', 'copy'] + (['-tag:v', 'hvc1'] if i['v'] == 'hevc' else [])
        else: cmd += ['-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p', '-b:v', str(vb), '-maxrate', str(vb * 3 // 2), '-bufsize', str(vb * 2), *enc]
        cmd += ['-c:a', 'copy'] if keep_a else ['-c:a', 'aac', '-b:a', str(ab)]
        with open(f.with_name(f.stem + '.fix.txt'), 'w+', encoding='utf-8') as ef:
            p = subprocess.Popen(cmd + ['-sn', '-dn', '-movflags', '+faststart', str(out)], stdout=subprocess.PIPE, stderr=ef, text=True, env=env())
            running[key] = p
            if m.get('cancel'): p.terminate()  # pressed between the download and this
            for line in p.stdout:
                if line.startswith('out_time_us=') and i['len']:
                    try: m['pct'] = max(0, min(.99, int(line[12:]) / 1e6 / i['len']))
                    except ValueError: pass
            p.wait()
            running.pop(key, None)
            ef.seek(0)
            if p.returncode and not m.get('cancel'): elog('mac_friendly', key, enc[1], ef.read()[-2000:])
        if m.get('cancel'): raise RuntimeError('Cancelled')
        return p.returncode == 0

    encs = [['-c:v', 'hevc_videotoolbox', '-tag:v', 'hvc1'], ['-c:v', 'h264_videotoolbox', '-allow_sw', '1', '-profile:v', 'high'],
            ['-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'high']]
    try:
        enc = next((e for e in (encs[:1] if keep_v else encs) if go(e, vb)), None)
        if not enc: raise RuntimeError('This video came in a format Photos can’t open, and the Mac couldn’t convert it')
        for n in range(4):  # an encoder that overshoots goes again with that much less; the software one keeps to its number best, so it goes last
            if keep_v or (now := out.stat().st_size) <= size: break
            vb = max(50_000, int(vb * size / now * .93))
            if n >= 2: enc = encs[-1]
            m['pct'] = 0
            if not go(enc, vb): raise RuntimeError('The Mac couldn’t convert this video')
        out.replace(f)
    finally: out.unlink(missing_ok=True)


def fetch_mp4(vid, h, m):
    d = WORK / vid
    d.mkdir(parents=True, exist_ok=True)
    key = f'{vid}:{h}'
    cmd = ytdlp('--progress', '--newline', '--no-simulate', *video_pick(h), '--match-filters', '!is_live & live_status!=?is_upcoming', '--no-mtime', '--retries', '5',
                '--progress-template', 'download:PCT %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s %(info.format_id)s',
                '--print', 'before_dl:META %(.{title,height})j', '-o', str(d / f'm{h}.%(ext)s'), '--', WATCH + vid)
    with open(d / f'err{h}.txt', 'w+', encoding='utf-8') as ef:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef, text=True, encoding='utf-8', errors='replace', env=env())
        running[key] = p
        out, parts, last = '', 0, -1
        for line in p.stdout:
            if line.startswith('META '):
                meta = json.loads(line[5:])
                m.update(title=meta.get('title') or vid, height=meta.get('height') or 0, stage='download')
            elif line.startswith('PCT '):
                x = line.split()
                n = [float(v) if v.replace('.', '', 1).isdigit() else 0 for v in x[1:4]]
                total = n[1] or n[2]
                if total:
                    f = min(1, n[0] / total)
                    if f < last - .5: parts += 1  # the sound starts after the picture: two downloads in a row
                    last = f
                    m['pct'] = min(.99, (parts + f) / 2) if '+' in (x[4] if len(x) > 4 else '') else f
            else: out += line
        p.wait()
        running.pop(key, None)
        ef.seek(0)
        err = ef.read()
    if m.get('cancel'): raise RuntimeError('Cancelled')
    f = d / f'm{h}.mp4'
    if p.returncode or not f.exists():
        elog(vid, err, out)
        raise RuntimeError(plain(err or out))
    mac_friendly(f, key, m)
    m.update(file=str(f), stage='done', pct=1)


def work_mp4(vid, h, m):
    with Busy():
        try: with_failover(lambda: fetch_mp4(vid, h, m), m)
        except Exception as e: m['error'] = str(e) or 'Couldn’t get this video'


def vjob(vid, h, fresh):
    with lock:
        m = mp4s.get((vid, h))
        if m and fresh and m.get('error'): m = None
        if not m:
            m = mp4s[vid, h] = {'stage': 'look', 'pct': 0, 'at': time.time()}
            threading.Thread(target=work_mp4, args=(vid, h, m), daemon=True).start()
        m['at'] = time.time()
        return {'stage': m['stage'], 'pct': m['pct'], 'title': m.get('title', ''), 'height': m.get('height', 0), 'error': m.get('error'), 'vpn': m.get('vpn')}


def vcancel(vid, h):
    with lock:
        m, p = mp4s.get((vid, h)), running.get(f'{vid}:{h}')
        if m and not m.get('file'):
            m['cancel'], m['error'] = True, 'Cancelled'
            if p: p.terminate()


def playlist(lid):
    out = run(ytdlp('--flat-playlist', '--yes-playlist', '--print', '%(id)s\t%(title)s', '--playlist-end', '200',
                    '--', 'https://www.youtube.com/playlist?list=' + lid), 120)
    items = []
    for line in out.splitlines():
        vid, _, title = line.partition('\t')
        if ID.fullmatch(vid): items.append({'id': vid, 'title': title})
    return items


def cancel(vid):
    with lock:
        v, p = videos.get(vid), running.get(vid)
        if v and (p or v['stage'] != 'ready'):
            v['cancel'], v['error'] = True, 'Cancelled'
            if p: p.terminate()


# ---------- Social video: public posts on Instagram, Facebook, TikTok and similar sites ----------
# Only these sites, so the helper never fetches anything else (such as addresses on the home network).
SITES = {'instagram.com': 'Instagram', 'facebook.com': 'Facebook', 'fb.watch': 'Facebook', 'fb.com': 'Facebook',
         'tiktok.com': 'TikTok', 'x.com': 'X', 'twitter.com': 'X', 'threads.net': 'Threads', 'threads.com': 'Threads',
         'vimeo.com': 'Vimeo', 'reddit.com': 'Reddit', 'redd.it': 'Reddit', 'dailymotion.com': 'Dailymotion', 'dai.ly': 'Dailymotion',
         'twitch.tv': 'Twitch', 'pinterest.com': 'Pinterest', 'pin.it': 'Pinterest', 'bsky.app': 'Bluesky', 'linkedin.com': 'LinkedIn',
         'snapchat.com': 'Snapchat', 'tumblr.com': 'Tumblr', 'soundcloud.com': 'SoundCloud', 'bilibili.com': 'Bilibili'}
WEB_KINDS = {'mp4', 'mp3'}


def site_of(url):
    """A short name for the site if this is a link to a public website, else ''.
    Addresses on this Mac or the home network (router, printer...) are refused, so a link can't reach them."""
    try:
        u = urlsplit(url)
        if u.scheme not in ('http', 'https') or u.username or u.password or u.port not in (None, 80, 443) or len(url) > 2000: return ''
    except ValueError: return ''
    h = (u.hostname or '').lower().rstrip('.')
    for d, name in SITES.items():
        if h == d or h.endswith('.' + d): return name
    if not h or '.' not in h or h.endswith(('.local', '.lan', '.home', '.internal', '.localhost', '.arpa')): return ''
    try: addrs = {a[4][0] for a in socket.getaddrinfo(h, None, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError): return h.removeprefix('www.')  # can't look it up now: the engine will say it can't reach it
    for a in addrs:
        if not ipaddress.ip_address(a.split('%')[0]).is_global: return ''
    return h.removeprefix('www.')


def web_plain(err, site):
    err = re.sub(r'(?is);?\s*please report this issue.*', '', err)  # the engine's "report a bug" footer says "confirm you are on the latest version"
    e = err.lower()
    if proxy_url() and any(w in e for w in ('429', 'too many requests', 'rate-limit', 'rate limit', 'login required')):  # Instagram says "rate-limit reached or login required" to VPN addresses
        return f'{site} is blocking this VPN place right now. Pick another place in Settings › VPN, or turn the VPN off'
    if any(w in e for w in ('resolve host', 'failed to resolve', 'timed out', 'tunnel failed', 'proxy', 'unable to connect', 'connection refused', 'network is')):
        return f'Couldn’t reach {site}. Check the internet connection' + (', or Settings › VPN' if proxy_url() else '')
    for words, msg in [
        (('login', 'log in', 'sign in', 'cookies', 'authentication', 'not logged', 'requires account', 'private', 'restricted'),
         f'{site} wants a sign-in for this post, so Shrink can’t fetch it. Only public posts work'),
        (('rate-limit', 'rate limit', 'too many requests', '429'), f'{site} is limiting downloads right now. Try again in a while'),
        (('no video', 'no media', 'there is no video', 'unsupported url', 'no formats', 'no suitable', 'not a valid url'), 'Couldn’t find a video on that page'),
        (('blocked', 'ip address', 'geo'), f'{site} isn’t letting this Mac fetch that post'),
    ]:
        if any(w in e for w in words): return msg
    return plain(err).replace('YouTube', site).replace('Couldn’t get this video', 'Couldn’t get this post')


def fetch_web(key, m):
    d = WORK / ('w' + key)
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    if m['kind'] == 'mp3':
        how = ['-f', 'ba/b', '-x', '--audio-format', 'mp3', '--audio-quality', '192K']
    else: how = video_pick(1080)
    cmd = ytdlp('--progress', '--newline', '--no-simulate', *how, '--playlist-items', '1', '--no-mtime', '--retries', '5',
                '--match-filters', '!is_live', '--restrict-filenames',
                '--progress-template', 'download:PCT %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s %(info.format_id)s',
                '--print', 'before_dl:META %(.{title,description,uploader,height})j', '-o', str(d / 'media.%(ext)s'), '--', m['url'])
    with open(d / 'err.txt', 'w+', encoding='utf-8') as ef:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef, text=True, encoding='utf-8', errors='replace', env=env())
        running['w' + key] = p
        out, parts, last = '', 0, -1
        for line in p.stdout:
            if line.startswith('META '):
                meta = json.loads(line[5:])
                t = meta.get('title') or ''
                if not t or re.fullmatch(r'(Video|Post) by .*|[\w.-]+', t):  # Instagram and TikTok titles are often just the account: use the caption
                    t = (meta.get('description') or '').strip().split('\n')[0][:80] or t
                m.update(title=t or m['site'] + ' video', height=meta.get('height') or 0, stage='download')
            elif line.startswith('PCT '):
                x = line.split()
                n = [float(v) if v.replace('.', '', 1).isdigit() else 0 for v in x[1:4]]
                total = n[1] or n[2]
                if total:
                    f = min(1, n[0] / total)
                    if f < last - .5: parts += 1  # picture then sound: two downloads in a row
                    last = f
                    m['pct'] = min(.99, (parts + f) / 2) if '+' in (x[4] if len(x) > 4 else '') else min(.99, f)
            else:
                out += line
                if '[ExtractAudio]' in line or '[Merger]' in line: m['stage'] = 'convert'
        p.wait()
        running.pop('w' + key, None)
        ef.seek(0)
        err = ef.read()
    if m.get('cancel'): raise RuntimeError('Cancelled')
    f = d / ('media.' + m['kind'])
    if p.returncode or not f.exists():
        elog('web', m['url'], err, out)
        raise RuntimeError(web_plain(err or out, m['site']))
    if m['kind'] == 'mp4': mac_friendly(f, 'w' + key, m)
    m.update(file=str(f), stage='done', pct=1)


def work_web(key, m):
    with Busy():
        try: with_failover(lambda: fetch_web(key, m), m, m.get('site') or 'web')
        except Exception as e: m['error'] = str(e) or 'Couldn’t get this post'


def web_key(url, kind):
    return hashlib.sha256(f'{kind} {url}'.encode()).hexdigest()[:20]


def wjob(url, kind, fresh):
    key = web_key(url, kind)
    with lock:
        m = webs.get(key)
        if m and fresh and m.get('error'): m = None
        if not m:
            m = webs[key] = {'url': url, 'kind': kind, 'site': site_of(url), 'stage': 'look', 'pct': 0, 'at': time.time()}
            threading.Thread(target=work_web, args=(key, m), daemon=True).start()
        m['at'] = time.time()
        return {'stage': m['stage'], 'pct': m['pct'], 'title': m.get('title', ''), 'height': m.get('height', 0), 'site': m['site'], 'error': m.get('error'), 'vpn': m.get('vpn')}


def wcancel(url, kind):
    key = web_key(url, kind)
    with lock:
        m, p = webs.get(key), running.get('w' + key)
        if m and not m.get('file'):
            m['cancel'], m['error'] = True, 'Cancelled'
            if p: p.terminate()


# ---------- Video tab on this Mac: ffmpeg with the Mac's own H.264 hardware (VideoToolbox), much faster than a browser ----------
convs = {}      # id -> {'pct', 'error', 'file', 'at', 'hw'}
CONV_ID = re.compile(r'[0-9a-f]{16}')


def conv_cmd(src, out, o, hw):
    cmd = [str(BIN / 'ffmpeg'), '-nostdin', '-y', '-v', 'error', '-progress', 'pipe:1']
    if o['ss'] > 0: cmd += ['-ss', f"{o['ss']:.3f}"]
    if o['t'] > 0: cmd += ['-t', f"{o['t']:.3f}"]
    cmd += ['-i', str(src), '-map', '0:v:0']
    if not o['mute']: cmd += ['-map', '0:a:0?']
    if o.get('copy'):  # trim or mute only: the picture and sound copied as they are (an edit list hides the frames before the start)
        return cmd + (['-an'] if o['mute'] else []) + ['-c', 'copy', '-sn', '-dn', '-movflags', '+faststart', str(out)]
    vf = [f"scale={o['w']}:{o['h']}:flags=bicubic"] + (['fps=30'] if o['fps30'] else []) + ['format=yuv420p']
    cmd += ['-vf', ','.join(vf)]
    vb = str(o['vb'])
    if hw: cmd += ['-c:v', 'h264_videotoolbox', '-b:v', vb, '-profile:v', 'high', '-allow_sw', '1']
    else: cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-b:v', vb, '-maxrate', str(o['vb'] * 3 // 2), '-bufsize', str(o['vb'] * 2), '-profile:v', 'high']
    cmd += ['-an'] if o['mute'] else ['-c:a', 'aac', '-b:a', str(o['ab'])]
    return cmd + ['-sn', '-dn', '-tag:v', 'avc1', '-movflags', '+faststart', str(out)]


def conv_run(cid, c, o):
    d = WORK / ('c' + cid)
    src, part, out = d / 'in', d / 'out.part.mp4', d / 'out.mp4'
    def go(hw):
        with open(d / 'err.txt', 'w+', encoding='utf-8') as ef:
            p = subprocess.Popen(conv_cmd(src, part, o, hw), stdout=subprocess.PIPE, stderr=ef, text=True, env=env())
            running['c' + cid] = p
            for line in p.stdout:
                if line.startswith('out_time_us=') and o['len'] > 0:
                    try: c['pct'] = max(0, min(.99, int(line[12:]) / 1e6 / o['len']))
                    except ValueError: pass
            p.wait()
            running.pop('c' + cid, None)
            ef.seek(0)
            if p.returncode and not c.get('cancel'): elog('convert', cid, 'hw' if hw else 'sw', ef.read()[-2000:])
        return p.returncode == 0
    with Busy():
        try:
            ok = go(True)
            if not ok and not c.get('cancel') and not o.get('copy'):  # no hardware encoder for this video: the slower software one
                c.update(pct=0, hw=False)
                ok = go(False)
            if c.get('cancel'): raise RuntimeError('Cancelled')
            if not ok: raise RuntimeError('The Mac couldn’t convert this video')
            part.replace(out)
            src.unlink(missing_ok=True)
            c.update(file=str(out), pct=1)
        except Exception as e:
            c['error'] = str(e) or 'The Mac couldn’t convert this video'
            shutil.rmtree(d, ignore_errors=True)


def conv_opts(q, copy=False):
    if copy: q = dict(q, w='2', h='2', vb='50000', ab='128000')
    try:
        o = {'w': int(q['w']), 'h': int(q['h']), 'vb': int(q['vb']), 'ab': int(q.get('ab', '128000')),
             'ss': float(q.get('ss', '0')), 't': float(q.get('t', '0')), 'len': float(q['len']),
             'mute': q.get('mute') == '1', 'fps30': q.get('fps') == '30'}
    except (KeyError, ValueError): return None
    if not (2 <= o['w'] <= 8192 and 2 <= o['h'] <= 8192 and o['w'] % 2 == 0 and o['h'] % 2 == 0): return None
    if not (50_000 <= o['vb'] <= 200_000_000 and o['ab'] in (64000, 128000)): return None
    if not all(0 <= o[k] < 1e6 for k in ('ss', 't', 'len')): return None
    o['copy'] = copy
    return o


def conv_cancel(cid):
    with lock:
        c, p = convs.get(cid), running.get('c' + cid)
        if c and not c.get('file'):
            c['cancel'], c['error'] = True, 'Cancelled'
            if p: p.terminate()
    if c and c.get('file'): shutil.rmtree(WORK / ('c' + cid), ignore_errors=True)


# ---------- reading text in pictures (OCR) with the Mac's own text recognition ----------
# A scanned PDF page comes in as a picture; the lines of text come back with where they are on the page
# (x, y, w, h as fractions of the page, measured from the bottom left, as macOS gives them).
OCR_JXA = r"""
ObjC.import('Foundation'); ObjC.import('CoreGraphics'); ObjC.import('Vision');
function run(argv) {
  var req = $.VNRecognizeTextRequest.alloc.init;
  var handler = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[0]), $({}));
  if (!handler.performRequestsError($.NSArray.arrayWithObject(req), $())) throw new Error('macOS could not read the picture');
  var res = req.results, out = [];
  for (var i = 0; i < res.count; i++) {
    var o = res.objectAtIndex(i), c = o.topCandidates(1);
    if (!c.count) continue;
    var b = o.boundingBox;
    out.push({t: ObjC.unwrap(c.objectAtIndex(0).string), c: c.objectAtIndex(0).confidence, x: b.origin.x, y: b.origin.y, w: b.size.width, h: b.size.height});
  }
  return JSON.stringify(out);
}
"""
OCR_TEST = 'iVBORw0KGgoAAAANSUhEUgAAAggAAAB4AQAAAAC/OjcmAAADG0lEQVR42u2WMXIbNxSGP4AYEZ7RhCjZBUdQ6cKOkFQ5hs7gyoVtQR5PkiqjI+Qo0MRF0uUIy4wLlauMCsgD4rnYpWiSayeOqmSwxXKx2P3wv7f/e6ASHnhoGqERGqERGqERGqERGuG/ThCzPV/F3WdW8aEaur/XsH5QLCIiidM6FxEZzkl2j3H862a82JnVAIk//sFaabPmYRQSyRUAlf/1tyhTi+2N34zD6g4IdTZK+HzCNhflUEMxR2C399SXR2EV8Jp3d0/d6qUb7l6uULDy3DnFlYc/78LKi0X/tNohmOHnZ+S8fvuy0L27BdHw7OYFIfkZ17dImAGEX64povc1ikheiGTLaQrPFykoUWUuolTPoqIkKVVQIolXKJmVOerQDwB5NG8SKBagJ1eEJJQhjRWhFjuVh9txEHAAOjtQdE8oc4iQ58DjxYt5JGbXfXNAMGtAdRCBBdB7qKTvCssoKmsepwhkG6LgJx3l4MjB1xFOInQBeMUFmYA2ML7mPKEPEwTNX2RrSWeZFIJwFREVL+DYUw0MbNd74AzCAUEhkY1VI/B6MztL+y3EpzgVRRqtP07ODKDlozeH0u3ClGE1wAkdZIZ4E++HqbUCFYrFcANkuPA4vd+yNMCCHj/g1Y5Z74Zr+9EHMNPV3eUefKQnoioFhmK9RkHFcL35HtbeB7tDWH6+x+ptRedPdJhdaWMkMynpHByoOEg6l9jnT3b70KMhaCJHFbAYIA6LPgd6iNAdtDANvN/bNWzcUVMs823HK1MafqTSwSl0Arogm1YWN+x75kX9kj1rHRHo84gLcIk+8JQGiHvSBuOXcknFAj9sHP9MzPmUhnD5myV2GIhGwBHBUUEK5B4hjt6v0zsON2EiBiXfu/gI7rwLTwHe+t91sWFbhFuCB5egQqpjAZIhJg/rNwBvNYDLJrtJRzk42+bb5PtshDBMewxgLLb3Pk1oOEbtWn14xBO9iRrPkiU4DK4L+w0GDcziV+PuqKCCH+phOWe5DComjjiDY2Z0KbruZD9f7d9gIzRCIzRCIzRCIzRCIzTC/4HwASWcXDJXtg2LAAAAAElFTkSuQmCC'  # a small picture that says "Shrink reads text"


def ocr(path):
    r = subprocess.run(['/usr/bin/osascript', '-l', 'JavaScript', '-e', OCR_JXA, str(path)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    if r.returncode: raise RuntimeError(r.stderr.strip()[-300:] or 'The text reader stopped with an error')
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v == v
    return [{k: l[k] for k in 'tcxywh'} for l in json.loads(r.stdout)
            if isinstance(l, dict) and isinstance(l.get('t'), str) and all(num(l.get(k)) for k in 'cxywh')]


def ocr_bytes(data, ext='.jpg'):
    d = WORK / 'ocr'
    d.mkdir(parents=True, exist_ok=True)
    f = d / (uuid.uuid4().hex + ext)
    try:
        f.write_bytes(data)
        return ocr(f)
    finally: f.unlink(missing_ok=True)


# ---------- sizing Shrink's window ----------
# A web page can't resize its own window, so the helper asks macOS to. The button was just pressed, so Shrink's
# window is the front one. First the app itself is asked (Safari and Chrome understand this); if it can't,
# System Events moves the window, which needs the Accessibility permission.
# Only ever a browser window that is showing Shrink. The app in front must be a known browser, and its front window must
# carry the page's title or sit exactly where the page says its own window is; anything else is left alone ("skip").
# No Apple event is sent to an app that is not on this list, so macOS never asks to let the helper control another app.
BROWSERS = ['com.apple.Safari', 'com.apple.SafariTechnologyPreview', 'com.google.Chrome', 'org.chromium.Chromium', 'com.brave.Browser',
            'com.microsoft.edgemac', 'company.thebrowser.Browser', 'com.vivaldi.Vivaldi', 'com.operasoftware.Opera', 'org.mozilla.firefox',
            'com.kagi.kagimacOS', 'app.zen-browser.zen', 'com.duckduckgo.macos.browser']
WINDOW_SCRIPT = """
on closeTo(p1, p2)
  return (p1 - p2) < 13 and (p2 - p1) < 13
end closeTo

-- (no parameter may be an AppleScript word: 2.8 named one "by", which stopped the whole script from compiling)
on isShrink(nm, t, wx, wy, ww, wh, ox, oy, ow, oh)
  if t is "" and ow < 0 then return true
  if t is not "" and nm is not missing value and (nm as text) contains t then return true
  if ow < 0 then return false
  return my closeTo(wx, ox) and my closeTo(wy, oy) and my closeTo(ww, ow) and my closeTo(wh, oh)
end isShrink

on run argv
  set x to (item 1 of argv) as integer
  set y to (item 2 of argv) as integer
  set w to (item 3 of argv) as integer
  set h to (item 4 of argv) as integer
  set t to item 5 of argv
  set ox to (item 6 of argv) as integer
  set oy to (item 7 of argv) as integer
  set ow to (item 8 of argv) as integer
  set oh to (item 9 of argv) as integer
  set AppleScript's text item delimiters to ","
  set known to text items of (item 10 of argv)
  set AppleScript's text item delimiters to ""
  tell application "System Events" to set bid to bundle identifier of (first application process whose frontmost is true)
  if bid is missing value then return "skip"
  set bid to bid as text
  set good to false
  repeat with k in known
    set kt to k as text
    if bid is kt or bid starts with (kt & ".") then set good to true
  end repeat
  if not good then return "skip"
  try
    tell application id bid
      set nm to name of front window
      set bb to bounds of front window
    end tell
    if not (my isShrink(nm, t, item 1 of bb, item 2 of bb, (item 3 of bb) - (item 1 of bb), (item 4 of bb) - (item 2 of bb), ox, oy, ow, oh)) then return "skip"
    tell application id bid to set bounds of front window to {x, y, x + w, y + h}
  on error
    tell application "System Events"
      tell (first application process whose bundle identifier is bid)
        set nm to name of front window
        set pos to position of front window
        set sz to size of front window
        if not (my isShrink(nm, t, item 1 of pos, item 2 of pos, item 1 of sz, item 2 of sz, ox, oy, ow, oh)) then return "skip"
        set position of front window to {x, y}
        set size of front window to {w, h}
      end tell
    end tell
  end try
  return "ok"
end run
"""


def size_window(x, y, w, h, title='', at=(-1, -1, -1, -1)):
    args = [str(x), str(y), str(w), str(h), title[:80], *map(str, at), ','.join(BROWSERS)]
    r = subprocess.run(['/usr/bin/osascript', '-e', WINDOW_SCRIPT, *args], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
    if not r.returncode:
        if r.stdout.strip() == 'skip': return {'skip': True, 'error': 'Shrink wasn’t the window in front, so nothing was resized. Click the Shrink window and press the button again.'}
        return {'ok': True}
    err = r.stderr.strip()
    print('window:', err, file=sys.stderr, flush=True)
    if re.search(r'assistive|-1719|-25211', err):
        return {'error': 'macOS needs your OK first. Open System Settings › Privacy & Security › Accessibility, switch on the Shrink helper (it may be listed as python), then press the button again.'}
    if re.search(r'-1743|not authori[sz]ed', err, re.I):
        return {'error': 'macOS needs your OK first. Open System Settings › Privacy & Security › Automation and let the Shrink helper (it may be listed as python) control your browser, then press the button again.'}
    return {'error': 'macOS wouldn’t resize the window.'}


# ---------- the green/red test ----------
def run(cmd, secs=90):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=secs, env=env())
    if r.returncode: raise RuntimeError(r.stderr.strip() or r.stdout.strip() or 'It stopped with an error')
    return r.stdout.strip()


def test(name):
    with Busy():
        try:
            if name == 'ocr':
                lines = ocr_bytes(base64.b64decode(OCR_TEST), '.png')
                said = ' '.join(l['t'] for l in lines)
                good = 'shrink' in said.lower() and all(0 <= l['x'] <= 1 and 0 < l['w'] <= 1 and 0 < l['h'] <= 1 for l in lines)
                return good, f'Read “{said}” from a test picture' if good else f'Read “{said}” instead of the test words'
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
        run([str(BIN / 'uv'), 'pip', 'install', '-q', '--python', sys.executable, '-U', 'yt-dlp[default,curl-cffi]', 'deno', 'imageio-ffmpeg'], 600)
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


def work_busy(name):
    """Is something still downloading or converting into WORK/name?"""
    if name in running or any(k.startswith(name + ':') for k in running): return True
    undone = lambda m: m and not (m.get('error') or m.get('file') or m.get('stage') == 'done')
    if name.startswith('w'): return bool(undone(webs.get(name[1:])))
    if name.startswith('c'): return bool(undone(convs.get(name[1:])))
    return bool(undone(videos.get(name)) or any(k[0] == name and undone(m) for d in (mp3s, mp4s) for k, m in d.items()))


def work_size():
    """1.26 (Thomas): what the work folder holds: downloads and conversions waiting to be collected (cleared after a day anyway)."""
    n = b = 0
    for f in (WORK.rglob('*') if WORK.exists() else []):
        try:
            if f.is_file(): n += 1; b += f.stat().st_size
        except OSError: pass
    return {'bytes': b, 'files': n}


def work_purge():
    """Empty the work folder, except what is being made right now. Saved files are elsewhere and never touched."""
    before, busy = work_size()['bytes'], 0
    with lock:
        for d in (list(WORK.iterdir()) if WORK.exists() else []):
            name = d.name
            if work_busy(name): busy += 1; continue
            if d.is_dir(): shutil.rmtree(d, ignore_errors=True)
            else: d.unlink(missing_ok=True)
            if name.startswith('w'): webs.pop(name[1:], None)
            elif name.startswith('c'): convs.pop(name[1:], None)
            else:
                videos.pop(name, None)
                for dct in (mp3s, mp4s):
                    for k in [k for k in dct if k[0] == name]: dct.pop(k)
    left = work_size()
    return dict(left, freed=max(0, before - left['bytes']), busy=busy)


def caretaker():
    while True:
        try:
            refresh_web()
            for vid, v in list(videos.items()):  # MP3s are handed to Shrink; leftovers go after a day
                if time.time() - v['at'] > 86400 and vid not in running:
                    with lock:
                        videos.pop(vid, None)
                        for k in [k for k in mp3s if k[0] == vid]: mp3s.pop(k)
                    if not any(k[0] == vid and time.time() - m['at'] < 86400 for k, m in mp4s.items()):
                        shutil.rmtree(WORK / vid, ignore_errors=True)
            for k, m in list(mp4s.items()):
                if time.time() - m['at'] > 86400 and f'{k[0]}:{k[1]}' not in running:
                    with lock: mp4s.pop(k, None)
                    if k[0] not in videos: shutil.rmtree(WORK / k[0], ignore_errors=True)
            for k, m in list(webs.items()):
                if time.time() - m['at'] > 86400 and 'w' + k not in running:
                    with lock: webs.pop(k, None)
                    shutil.rmtree(WORK / ('w' + k), ignore_errors=True)
            for cid, c in list(convs.items()):  # conversions the page never collected
                if time.time() - c['at'] > 3600 and 'c' + cid not in running:
                    with lock: convs.pop(cid, None)
                    shutil.rmtree(WORK / ('c' + cid), ignore_errors=True)
            mark = APP / 'engine-checked'
            importlib.invalidate_caches()
            if not busy and (not mark.exists() or time.time() - mark.stat().st_mtime > 86400 or not importlib.util.find_spec('curl_cffi')): update_engine()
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


# ---------- Download through proxy (Settings › Proxy, this Mac only) ----------
# Only the helper's fetching (yt-dlp) uses it; the rest of the Mac is untouched. The password stays in
# settings.json on this Mac (owner-only) and is never sent back to the page.
PROXY_KINDS = {'socks5': 'socks5h', 'http': 'http'}  # socks5h: names are looked up by the proxy too
PROXY_SERVICES = {'nord', 'torguard', 'windscribe', 'other'}
PROXY_HOST = re.compile(r'(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9-]{1,63})*', re.A)
IP_URL = os.environ.get('SHRINK_IPINFO', 'https://ipinfo.io/json')
PROXY_TEXT = re.compile(r'[^\x00-\x1f\x7f]{0,200}')


def proxy_url(p=None):
    """The proxy for yt-dlp and curl, or '' when it's off. p: test these settings even if off."""
    if p is None:
        p = getattr(_job, 'px', None) or settings().get('proxy') or {}  # a download's own choice first (1.28)
        if not p.get('on'): return ''
    if not p.get('host') or p.get('kind') not in PROXY_KINDS: return ''
    return f"{PROXY_KINDS[p['kind']]}://{_proxy_auth(p)}{p['host']}:{int(p.get('port') or 1080)}"


def _proxy_auth(p):
    from urllib.parse import quote
    if not p.get('user'): return ''
    return quote(p['user'], safe='') + (':' + quote(p.get('pass', ''), safe='') if p.get('pass') else '') + '@'


def saved_logins(s=None):
    """1.22 (Thomas): each VPN service keeps its own address, place and login, so switching services loses nothing."""
    s = s or settings(); p = s.get('proxy') or {}
    out = dict(s.get('proxies') or {})
    if p.get('service') and p.get('host'): out[p['service']] = {k: p[k] for k in ('kind', 'host', 'port', 'user', 'pass') if k in p}
    return out


def proxy_info():
    s = settings(); p = s.get('proxy') or {}
    return {'on': bool(p.get('on') and p.get('host')), 'service': p.get('service', 'torguard'), 'kind': p.get('kind', 'socks5'),
            'host': p.get('host', ''), 'port': p.get('port', ''), 'user': p.get('user', ''), 'pass': bool(p.get('pass')),
            'saved': {k: {'kind': v.get('kind', 'socks5'), 'host': v.get('host', ''), 'port': v.get('port', ''), 'user': v.get('user', ''), 'pass': bool(v.get('pass'))}
                      for k, v in saved_logins(s).items()}}  # never the passwords themselves


def set_proxy(j):
    """Save what the page sent. An empty password keeps the saved one (the page never sees it)."""
    s = settings()
    old = s.get('proxy') or {}
    logins = saved_logins(s)
    p = {'service': j.get('service') if j.get('service') in PROXY_SERVICES else 'other',
         'kind': j.get('kind') if j.get('kind') in PROXY_KINDS else 'socks5',
         'host': str(j.get('host', '')).strip().lower(), 'user': str(j.get('user', '')).strip(), 'on': bool(j.get('on'))}
    if p['host'] and not PROXY_HOST.fullmatch(p['host']): return {'error': 'That address doesn’t look right. Use a name like us.socks.nordhold.net or an IP address.'}
    try: p['port'] = int(j.get('port') or (1080 if p['kind'] == 'socks5' else 8080))
    except (TypeError, ValueError): return {'error': 'The port is a number, like 1080'}
    if not 1 <= p['port'] <= 65535: return {'error': 'The port is a number from 1 to 65535'}
    pw = j.get('pass')
    if not all(isinstance(x, str) and PROXY_TEXT.fullmatch(x) for x in (p['user'], pw if pw is not None else '')): return {'error': 'The user name or password has a character that can’t be used'}
    if pw: p['pass'] = pw
    elif j.get('clearpass') or not p['user']: pass
    else:
        was = logins.get(p['service']) or {}  # this service's own saved login
        if was.get('pass') and was.get('user') == p['user']: p['pass'] = was['pass']
    if p['on'] and not p['host']: return {'error': 'Type the VPN’s address first'}
    s['proxy'] = p
    if p['host']: logins[p['service']] = {k: p[k] for k in ('kind', 'host', 'port', 'user', 'pass') if k in p}
    s['proxies'] = logins
    if p.get('user') != old.get('user') or j.get('pass'): checked.clear()  # a new login: check the places again
    SETTINGS.write_text(json.dumps(s))
    try: os.chmod(SETTINGS, 0o600)
    except OSError: pass
    return proxy_info()


def _ipinfo(px):
    """Where the internet sees us: through the proxy (px) or directly. curl, so SOCKS needs nothing extra."""
    def q(v): return '"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"'
    conf = ['silent', 'show-error', 'fail', 'max-time = 20', 'url = ' + q(IP_URL)]
    if px:
        u = urlsplit(px)
        conf.append('proxy = ' + q(f'{u.scheme}://{u.hostname}:{u.port}'))
        conf.append('noproxy = ""')  # a NO_PROXY setting must not send the test around it
        if u.username is not None:
            from urllib.parse import unquote
            conf.append('proxy-user = ' + q(unquote(u.username) + ':' + unquote(u.password or '')))
    else: conf.append('noproxy = "*"')
    r = subprocess.run(['/usr/bin/curl', '-K', '-'], input='\n'.join(conf) + '\n', capture_output=True, text=True, timeout=30)
    if r.returncode:
        e = (r.stderr or '').lower()
        # 1.19: only a real login refusal is called a login problem; curl's 97 covers every kind of proxy trouble
        if '407' in e or 'rejected' in e or 'authentication failed' in e or 'auth failed' in e: raise RuntimeError('The VPN didn’t accept the user name and password')
        if px and 'connection to proxy closed' in e: raise RuntimeError('This VPN place closed the connection. It may be busy: try another place, or wait a few minutes')
        if px and r.returncode == 97: raise RuntimeError('This VPN place didn’t connect (' + (r.stderr.strip().splitlines() or [''])[-1].replace('curl: ', '')[:120] + ')')
        if px and ('resolve proxy' in e or r.returncode in (5, 6)): raise RuntimeError('Couldn’t find the VPN at that address')
        if r.returncode in (7, 28) or 'connect' in e: raise RuntimeError('The VPN isn’t answering at that address and port')
        raise RuntimeError('It didn’t work: ' + (r.stderr.strip().splitlines() or ['curl error ' + str(r.returncode)])[-1][:140])
    try: j = json.loads(r.stdout)
    except ValueError: raise RuntimeError('The address checker sent back something odd. Try again in a minute')
    where = ', '.join(x for x in (j.get('city'), j.get('country')) if x)
    org = re.sub(r'^AS\d+\s*', '', j.get('org') or '')
    return {'ip': j.get('ip', '?'), 'where': where, 'org': org, 'city': j.get('city') or '', 'country': j.get('country') or ''}


# Settings › Proxy lists Nord's and TorGuard's places: check them here, on the Mac, so the list shows only ones that answer
CHECKABLE = re.compile(r'(?:[a-z-]{2,30}\.)?[a-z]{2}\.socks\.nordhold\.net|proxy\.torguard\.org|146\.70\.27\.218|68\.71\.244\.10', re.A)
check_lock = threading.Lock()
checked = {}  # host:port -> (time, 'ok' | 'nohost' | 'noanswer')


def _socks_try(host, port, user, pw):
    """A real SOCKS5 visit: log in with the saved user name and password, then ask for www.youtube.com:443."""
    with socket.create_connection((host, port), 5) as s:
        s.settimeout(6)
        def read(n):
            b = b''
            while len(b) < n:
                c = s.recv(n - len(b))
                if not c: raise OSError('closed')
                b += c
            return b
        s.sendall(b'\x05\x02\x00\x02' if user else b'\x05\x01\x00')
        ver, how = read(2)
        if ver != 5 or how == 0xFF: return 'login'
        if how == 2:
            u, p = user.encode()[:255], pw.encode()[:255]
            s.sendall(b'\x01' + bytes([len(u)]) + u + bytes([len(p)]) + p)
            if read(2)[1] != 0: return 'login'
        t = b'www.youtube.com'
        s.sendall(b'\x05\x01\x00\x03' + bytes([len(t)]) + t + (443).to_bytes(2, 'big'))
        return 'ok' if read(2)[1] == 0 else 'nogo'


def proxy_check(names):
    p = settings().get('proxy') or {}
    def one(hp):
        host, port = hp.rsplit(':', 1)
        try: socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)
        except OSError: return 'nohost'
        if p.get('user') and p.get('kind') == 'socks5':  # with a login saved: go all the way to YouTube through it
            try: return _socks_try(host, int(port), p['user'], p.get('pass', ''))
            except OSError: return 'noanswer'
        try: socket.create_connection((host, int(port)), 4).close()
        except OSError: return 'noanswer'
        return 'ok'
    # 1.19: one place at a time and at most every 6 hours, so Nord never sees a burst of logins
    if paused(p): return {n: checked.get(n, (0, 'ok'))[1] for n in names}  # 1.31: the VPN is pausing this login: no checks now
    todo = [n for n in names if time.time() - checked.get(n, (0, ''))[0] > 6 * 3600]
    def all_of():
        for n in todo:
            checked[n] = (time.time(), one(n))
            if checked[n][1] == 'login': break  # 1.31: one refusal is enough: more logins only lengthen Nord's pause
            time.sleep(3 if 'nordhold' in n else 1)
    if todo:
        with check_lock:
            t = threading.Thread(target=all_of, daemon=True); t.start(); t.join(25)
    return {n: checked.get(n, (0, 'ok'))[1] for n in names}  # not checked yet: shown


proxy_at = {}  # where the proxy comes out: {'url', 'at', 't'}, so the YouTube tab can say "Downloading through VPN in …"


mac_at = {}    # 1.22: a VPN app connected for the whole Mac: {'name', 'at', 't'}


def mac_vpn():
    """The VPN app connected for the whole Mac, if any (read only: scutil and route ask for no permission)."""
    try: out = subprocess.run(['/usr/sbin/scutil', '--nc', 'list'], capture_output=True, text=True, timeout=5).stdout
    except Exception: out = ''
    name = ''
    for line in out.splitlines():
        if '(Connected)' in line:
            m = re.search(r'"([^"]+)"', line); name = m.group(1) if m else 'VPN'; break
    if not name:
        try: r = subprocess.run(['/sbin/route', '-n', 'get', 'default'], capture_output=True, text=True, timeout=5).stdout
        except Exception: r = ''
        if re.search(r'interface:\s*(utun|ipsec|ppp|tun)\d', r): name = 'VPN'
    for k, v in (('nord', 'NordVPN'), ('torguard', 'TorGuard'), ('windscribe', 'Windscribe'), ('express', 'ExpressVPN'), ('proton', 'Proton VPN'), ('mullvad', 'Mullvad')):
        if k in name.lower(): return v
    return name[:40]


def proxy_where(fresh=False):
    px = proxy_url()
    if not px:
        if fresh or time.time() - mac_at.get('t', 0) > 60:
            name = mac_vpn()
            if not name: mac_at.clear(); mac_at.update(t=time.time())
            elif fresh or name != mac_at.get('name') or not mac_at.get('at') or time.time() - mac_at.get('at_t', 0) > 900:
                try: at = _ipinfo('')
                except Exception: at = None
                mac_at.clear(); mac_at.update(name=name, at=at, t=time.time(), at_t=time.time())
            else: mac_at['t'] = time.time()
        a = mac_at.get('at')
        return {'on': False, 'mac': mac_at.get('name') and {'name': mac_at['name'], 'at': a and {k: a.get(k) for k in ('city', 'country', 'ip')}}}
    if fresh or proxy_at.get('url') != px or time.time() - proxy_at.get('t', 0) > 900:
        try: at = _ipinfo(px)
        except Exception: at = None
        proxy_at.clear(); proxy_at.update(url=px, at=at, t=time.time() if at else time.time() - 840)  # a failure is asked again in a minute
    a = proxy_at.get('at')
    s = settings()
    return {'on': True, 'svc': (s.get('proxy') or {}).get('service'), 'sites': s.get('vpn_site') or {}, 'at': a and {k: a[k] for k in ('city', 'country', 'ip')}, 'note': vpn_note.get('text') if time.time() - vpn_note.get('t', 0) < 600 else None}


def proxy_test():
    """Exit address through the saved proxy (on or off), next to this Mac's own."""
    p = settings().get('proxy') or {}
    if not p.get('host'): return {'ok': False, 'text': 'Type the VPN’s address and press Save first'}
    out = {}
    if paused(p): return {'ok': False, 'text': login_refused(p, '')}
    try: out['via'] = _ipinfo(proxy_url(dict(p))); login_good(p)
    except Exception as e: return {'ok': False, 'text': login_refused(p, str(e)) if 'user name and password' in str(e) else str(e)}
    if p.get('on'):
        proxy_at.clear(); proxy_at.update(url=proxy_url(), at=out['via'], t=time.time())
    try: out['mine'] = _ipinfo('')
    except Exception: out['mine'] = None
    out['ok'] = not out['mine'] or out['mine']['ip'] != out['via']['ip']
    if not out['ok']: out['text'] = 'The VPN answered, but downloads would still come from this Mac’s own address'
    return out


def dir_info():
    d = save_dir()
    return {'path': str(d), 'name': d.name or str(d)} if d else {}


def reveal(name):
    """Show a file Shrink saved in Finder: looked for in the chosen folder, then in Downloads."""
    f = find_saved(name)
    if not f: return {'error': 'Couldn’t find ' + clean_name(name) + '. It may have been moved or renamed.'}
    subprocess.run(['open', '-R', str(f)], timeout=20)
    return {'ok': True}


def find_saved(name):
    """A file Shrink saved earlier, by its plain name: in the chosen folder, or in Downloads."""
    name = clean_name(name)
    for d in (save_dir(), Path.home() / 'Downloads'):
        if d and (d / name).is_file(): return d / name
    return None


SAVED_KINDS = {'.pdf': 'application/pdf', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif',
               '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.mp4': 'video/mp4', '.mov': 'video/quicktime'}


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

    def send_file(self, f, kind):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(os.path.getsize(f)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        with open(f, 'rb') as s: shutil.copyfileobj(s, self.wfile, 1 << 20)

    def do_GET(self):
        try: self.route()
        except (BrokenPipeError, ConnectionResetError): pass

    def do_POST(self):
        try: self.route_post()
        except (BrokenPipeError, ConnectionResetError): pass

    def here(self):
        """Is this request from this Mac itself (and addressed to 127.0.0.1, so no other website can reach it by a trick name)?"""
        port = self.server.server_address[1]
        return is_loop(self.client_address[0]) and self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}')

    def route_post(self):
        if not self.here(): return self.send(403, {'error': 'This computer only'})
        if self.headers.get('X-Shrink') != '1': return self.send(403, {'error': 'Shrink only'})
        u = urlsplit(self.path)
        q = {k: x[0] for k, x in parse_qs(u.query).items()}
        if u.path == '/api/ocr':  # a picture of a scanned page in, its lines of text out
            try: n = int(self.headers.get('Content-Length', ''))
            except ValueError: return self.send(411, {'error': 'No picture was sent'})
            if not 0 < n <= 80 << 20:
                self.close_connection = True
                return self.send(413, {'error': 'That picture is too big'})
            data = self.rfile.read(n)
            try: return self.send(200, {'lines': ocr_bytes(data)})
            except Exception as e:
                print('ocr:', e, file=sys.stderr, flush=True)
                return self.send(200, {'error': 'The Mac text reader didn’t work'})
        if u.path in ('/api/vconv', '/api/vcopy'):  # a video in; converting (or a plain cut) starts at once, followed with /api/vcstat
            o = conv_opts(q, u.path == '/api/vcopy')
            if not o: return self.send(400, {'error': 'Bad conversion settings'})
            try: left = int(self.headers.get('Content-Length', ''))
            except ValueError: return self.send(411, {'error': 'No video was sent'})
            if not 0 < left <= 20 << 30:
                self.close_connection = True
                return self.send(413, {'error': 'That video is too big'})
            cid = secrets.token_hex(8)
            d = WORK / ('c' + cid)
            d.mkdir(parents=True, exist_ok=True)
            try:
                with open(d / 'in', 'wb') as f:
                    while left > 0:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk: raise ConnectionError('cut off')
                        f.write(chunk)
                        left -= len(chunk)
            except Exception as e:
                shutil.rmtree(d, ignore_errors=True)
                self.close_connection = True
                return self.send(500, {'error': 'Couldn’t hand the video to the helper'})
            with lock: c = convs[cid] = {'pct': 0, 'at': time.time(), 'hw': True}
            threading.Thread(target=conv_run, args=(cid, c, o), daemon=True).start()
            return self.send(200, {'id': cid})
        if u.path == '/api/proxy':  # a small JSON body: the proxy's settings
            try: n = int(self.headers.get('Content-Length', ''))
            except ValueError: n = -1
            if not 0 < n <= 4096: return self.send(400, {'error': 'Bad proxy settings'})
            try: j = json.loads(self.rfile.read(n))
            except ValueError: return self.send(400, {'error': 'Bad proxy settings'})
            if not isinstance(j, dict): return self.send(400, {'error': 'Bad proxy settings'})
            return self.send(200, set_proxy(j))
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
        here = self.here()
        if not here and not (lan()['on'] and is_home(self.client_address[0])): return self.send(403, {'error': 'This computer only'})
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
        if what == 'private':  # Settings › Saving › Private downloads, on this Mac only
            if not here: return self.send(403, {'error': 'This computer only'})
            if q.get('on') in ('0', '1'): return self.send(200, set_private(q['on'] == '1'))
            return self.send(200, private_info())
        if what == 'work':  # Settings › Saving › Helper downloads, on this Mac only
            if not here: return self.send(403, {'error': 'This computer only'})
            return self.send(200, work_purge() if q.get('purge') == '1' else work_size())
        if what == 'lan':  # Settings › Mac helper › iPhone and iPad, on this Mac only
            if not here: return self.send(403, {'error': 'This computer only'})
            if q.get('on') in ('0', '1'): return self.send(200, set_lan(q['on'] == '1', q.get('new') == '1'))
            return self.send(200, lan_info())
        if not here:  # an iPhone or iPad at home: the pairing code first, then only the fetching jobs
            ok, why = paired(self.client_address[0], self.headers.get('X-Shrink-Key', ''))
            if not ok: return self.send(401, {'error': why, 'pair': True})
            if what not in AWAY_OK: return self.send(403, {'error': 'Only on the Mac itself'})
        if what == 'proxy':  # Settings › Proxy, on this Mac only (saving it is a POST)
            if not here: return self.send(403, {'error': 'This computer only'})
            if 'check' in q:  # check=host:port,host:port (Nord and TorGuard places only)
                names = [n for n in q['check'].split(',')[:30] if ':' in n and CHECKABLE.fullmatch(n.rsplit(':', 1)[0]) and n.rsplit(':', 1)[1] in ('1080', '1085', '1090')]
                return self.send(200, {'check': proxy_check(names)})
            if q.get('where') == '1': return self.send(200, proxy_where(q.get('fresh') == '1'))
            if q.get('test') == '1':
                with Busy(): return self.send(200, proxy_test())
            return self.send(200, proxy_info())
        if what == 'hello': return self.send(200, {'helper': HELPER_VERSION})
        if what == 'savedir': return self.send(200, dir_info())
        if what == 'refresh':  # Check for updates: fetch the newest page and helper now (a new helper restarts itself)
            refresh_web(True)
            return self.send(200, {'helper': HELPER_VERSION})
        if what == 'saved':  # hand a saved file back to the page, so Recent items can be played or shown
            f = find_saved(q.get('name', ''))
            kind = f and SAVED_KINDS.get(f.suffix.lower())
            if not kind: return self.send(404, {'error': 'Couldn’t find that file. It may have been moved or renamed.'})
            return self.send_file(str(f), kind)
        if what == 'window':
            try: x, y, w, h = (int(q.get(k, '')) for k in 'xywh')
            except ValueError: return self.send(400, {'error': 'Bad window size'})
            if not (-20000 <= x <= 20000 and -20000 <= y <= 20000 and 300 <= w <= 20000 and 300 <= h <= 20000): return self.send(400, {'error': 'Bad window size'})
            try: at = tuple(int(q.get(k, '')) for k in ('ox', 'oy', 'ow', 'oh'))
            except ValueError: at = (-1, -1, -1, -1)
            if not all(-20000 <= v <= 20000 for v in at) or at[2] < 1: at = (-1, -1, -1, -1)
            title = re.sub(r'[^\w .,&-]', '', q.get('t', ''))
            try: return self.send(200, size_window(x, y, w, h, title, at))
            except subprocess.TimeoutExpired: return self.send(200, {'error': 'macOS took too long to answer. If it is asking for permission, allow it and press the button again.'})
        if what == 'reveal': return self.send(200, reveal(q.get('name', '')))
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
        if what == 'playlist':
            lid = q.get('list', '')
            if not LIST.fullmatch(lid): return self.send(400, {'error': 'That isn’t a YouTube playlist link'})
            try: return self.send(200, {'items': playlist(lid)})
            except Exception as e: return self.send(200, {'error': plain(str(e)).replace('this video', 'this playlist').replace('This video', 'This playlist')})
        if what in ('vcstat', 'vcfile', 'vccancel'):  # Video tab conversions (this Mac only: not in AWAY_OK)
            cid = q.get('id', '')
            c = convs.get(cid) if CONV_ID.fullmatch(cid) else None
            if not c: return self.send(404, {'error': 'Gone'})
            c['at'] = time.time()
            if what == 'vccancel':
                conv_cancel(cid)
                return self.send(200, {'ok': True})
            if what == 'vcstat': return self.send(200, {'pct': c['pct'], 'done': bool(c.get('file')), 'hw': c.get('hw', True), 'error': c.get('error')})
            f = c.get('file')
            if not f or not os.path.exists(f): return self.send(404, {'error': 'Not ready'})
            self.send_file(f, 'video/mp4')
            with lock: convs.pop(cid, None)
            shutil.rmtree(WORK / ('c' + cid), ignore_errors=True)
            return
        if what in ('wjob', 'wfile', 'wcancel'):  # Social video
            url, kind = q.get('u', '').strip(), q.get('k', '')
            if not site_of(url) or kind not in WEB_KINDS: return self.send(400, {'error': 'Shrink can’t fetch from that address'})
            if what == 'wjob': return self.send(200, wjob(url, kind, q.get('fresh') == '1'))
            if what == 'wcancel':
                wcancel(url, kind)
                return self.send(200, {'ok': True})
            f = (webs.get(web_key(url, kind)) or {}).get('file')
            if not f or not os.path.exists(f): return self.send(404, {'error': 'Not ready'})
            self.send_file(f, 'audio/mpeg' if kind == 'mp3' else 'video/mp4')
            return forget_after_send('w', web_key(url, kind))
        if what in ('vjob', 'vfile', 'vcancel'):
            vid, h = q.get('id', ''), q.get('h', '')
            if not ID.fullmatch(vid) or h not in HEIGHTS: return self.send(400, {'error': 'That isn’t a YouTube video link'})
            if what == 'vjob': return self.send(200, vjob(vid, h, q.get('fresh') == '1'))
            if what == 'vcancel':
                vcancel(vid, h)
                return self.send(200, {'ok': True})
            f = (mp4s.get((vid, h)) or {}).get('file')
            if not f or not os.path.exists(f): return self.send(404, {'error': 'Not ready'})
            self.send_file(f, 'video/mp4')
            return forget_after_send('v', vid)
        vid, kbps = q.get('id', ''), q.get('kbps', '')
        if not ID.fullmatch(vid) or kbps not in KBPS: return self.send(400, {'error': 'That isn’t a YouTube video link'})
        if what == 'job': return self.send(200, job(vid, kbps, q.get('fresh') == '1'))
        if what == 'cancel':
            cancel(vid)
            return self.send(200, {'ok': True})
        if what == 'file':
            f = (mp3s.get((vid, kbps)) or {}).get('file')
            if not f or not os.path.exists(f): return self.send(404, {'error': 'Not ready'})
            self.send_file(f, 'audio/mpeg')
            return forget_after_send('v', vid)
        self.send(404, {'error': 'Not found'})


# ---------- iPhone and iPad at home (off unless turned on, on this Mac) ----------
AWAY_OK = {'hello', 'test', 'update', 'playlist', 'job', 'file', 'cancel', 'vjob', 'vfile', 'vcancel', 'wjob', 'wfile', 'wcancel'}
CODE_ABC = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O or 1/I to mix up
misses = []     # times of wrong pairing codes, to slow down guessing


def is_loop(ip):
    try: return ipaddress.ip_address(ip.removeprefix('::ffff:')).is_loopback
    except ValueError: return False


def is_home(ip):
    """A device on this home network: a private or link-local address, never the internet."""
    try: a = ipaddress.ip_address(ip.split('%')[0])
    except ValueError: return False
    if a.version == 6 and a.ipv4_mapped: a = a.ipv4_mapped
    return (a.is_private or a.is_link_local) and not a.is_loopback and not a.is_multicast


def lan():
    l = settings().get('lan') or {}
    return {'on': bool(l.get('on')) and bool(l.get('code')), 'code': l.get('code', '')}


def new_code():
    return ''.join(secrets.choice(CODE_ABC) for _ in range(8))


def paired(ip, key):
    with lock:
        now = time.time()
        misses[:] = [t for t in misses if now - t < 600]
        if len(misses) >= 20: return False, 'Too many wrong codes. Wait ten minutes, then try again.'
        code = lan()['code']
        if code and hmac.compare_digest(key.upper().replace('-', '').replace(' ', '').encode(), code.encode()): return True, ''
        if key: misses.append(now)
        return False, 'Enter the pairing code shown on the Mac' if not key else 'That pairing code isn’t right'


def mac_name():
    try: n = subprocess.run(['scutil', '--get', 'LocalHostName'], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception: n = ''
    return (n or socket.gethostname().split('.')[0]) + '.local'


def lan_info():
    l = lan()
    return {'on': l['on'], 'code': l['code'][:4] + '-' + l['code'][4:] if l['on'] else '', 'addr': f'http://{mac_name()}:{PORT}/', 'listening': listening_wide}


def set_lan(on, fresh=False):
    s = settings()
    l = s.get('lan') or {}
    if on and (fresh or not l.get('code')): l['code'] = new_code()
    l['on'] = on
    s['lan'] = l
    SETTINGS.write_text(json.dumps(s))
    if on != listening_wide: threading.Thread(target=restart_when_idle, daemon=True).start()  # listen wider, or narrower again
    return dict(lan_info(), restarting=on != listening_wide)


def restart_when_idle():
    time.sleep(.5)  # let the answer reach the page first
    while busy: time.sleep(2)
    print('home network setting changed, restarting', flush=True)
    os._exit(0)  # macOS starts it again straight away


class Wide(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # IPv4 and IPv6 both
        super().server_bind()


listening_wide = False


def main():
    global listening_wide
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    if private_on(): ram_on()  # a fresh memory disk (the old one, if any, is detached first)
    else: _ram_detach()
    link_ffmpeg()
    srv = None
    if lan()['on']:
        for make, where in ((Wide, '::'), (ThreadingHTTPServer, '0.0.0.0')):  # IPv6 and IPv4 together, or IPv4 alone
            try:
                srv, listening_wide = make((where, PORT), H), True
                break
            except OSError as e: print('home network: couldn’t listen on', where, e, file=sys.stderr, flush=True)
    if not srv: srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.daemon_threads = True
    threading.Thread(target=caretaker, daemon=True).start()
    print(f'Shrink helper {HELPER_VERSION} on http://127.0.0.1:{PORT}' + (f' and http://{mac_name()}:{PORT} (home network)' if listening_wide else ''), flush=True)
    srv.serve_forever()


if __name__ == '__main__': main()
