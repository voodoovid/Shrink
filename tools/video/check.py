"""Do Shrink's downloads open in Photos? Run on a Mac (CI does: .github/workflows/video-check.yml).

Makes small videos in the formats YouTube and others send, puts each through the helper's mac_friendly, and asks macOS
itself (AVFoundation) whether the result plays, may go into Photos, and gives a picture.
"""
import importlib.util, os, subprocess, sys, tempfile
from pathlib import Path

ROOT, TMP = Path(__file__).resolve().parents[2], Path(tempfile.mkdtemp())
os.environ['SHRINK_HOME'] = str(TMP / 'home')
spec = importlib.util.spec_from_file_location('helper', ROOT / 'helper.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
import imageio_ffmpeg
helper.BIN.mkdir(parents=True, exist_ok=True)
FF = imageio_ffmpeg.get_ffmpeg_exe()
(helper.BIN / 'ffmpeg').symlink_to(FF)

VP9 = ['-c:v', 'libvpx-vp9', '-cpu-used', '8', '-deadline', 'realtime', '-b:v', '900k']
KINDS = {
    'av1-opus': ['-c:v', 'libaom-av1', '-cpu-used', '8', '-usage', 'realtime', '-b:v', '700k', '-c:a', 'libopus'],
    'vp9-aac': [*VP9, '-c:a', 'aac'],
    'vp9-silent': [*VP9, '-an'],
    'h264-opus': ['-c:v', 'libx264', '-c:a', 'libopus'],
    'hev1-aac': ['-c:v', 'libx265', '-preset', 'ultrafast', '-tag:v', 'hev1', '-c:a', 'aac'],
    'h264-aac': ['-c:v', 'libx264', '-c:a', 'aac'],
}


def ask_mac(f):
    r = subprocess.run([str(TMP / 'ask'), str(f)], capture_output=True, text=True, timeout=120)
    return r.stdout.strip() or r.stderr.strip()[-300:]


subprocess.run(['swiftc', '-suppress-warnings', str(Path(__file__).with_name('ask.swift')), '-o', str(TMP / 'ask')], check=True)
bad = 0
for name, how in KINDS.items():
    f, m = TMP / (name + '.mp4'), {}
    subprocess.run([FF, '-y', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=1280x718:r=30:d=6', '-f', 'lavfi', '-i', 'sine=d=6',
                    '-pix_fmt', 'yuv420p', *how, str(f)], check=True, capture_output=True)
    size, before = f.stat().st_size, ask_mac(f)
    helper.mac_friendly(f, name, m)
    after, info, now = ask_mac(f), helper.media_info(f), f.stat().st_size
    ok = after == 'plays photos picture' and now <= size * 1.02  # (the 2%: a few bytes of container when only the sound changes)
    bad += not ok
    print('PASS' if ok else 'FAIL', f'{name}: before [{before}] {size} bytes, after [{after}] {now} bytes, {info["v"]}+{info["a"]}', flush=True)
sys.exit(bool(bad))
