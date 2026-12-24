"""Build a small synthetic .ave: four flat-grey tiles, one whole-scene picture, a tone. Contains no real footage."""
import base64, math, os, re, struct, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from ave2mp4 import crc32c

TW, TH, N = 160, 128, 40
GREY = {0: 40, 4: 90, 5: 140, 6: 190, 1: 120}          # luma of each sub-stream
POS = {0: (16, 252), 4: (176, 252), 5: (16, 380), 6: (176, 380)}
T0 = 1_600_000_000 * 10**9
box = lambda t, d: struct.pack('>I', len(d) + 8) + t + d
def vi(v):
    o = b''
    while v > 127: o += bytes([v & 127 | 128]); v >>= 7
    return o + bytes([v])
z = lambda v: vi(v * 2 if v >= 0 else -v * 2 - 1)
def f(n, v):
    if isinstance(v, int): return vi(n << 3) + vi(v)
    return vi(n << 3 | 2) + vi(len(v)) + v
u64 = lambda n, v: vi(n << 3 | 1) + struct.pack('<Q', v)
def deltas(L):
    p, o = 0, b''
    for v in L: o += z(v - p); p = v
    return o
rle1 = lambda n, L: b''.join(f(n, f(1, 1) + f(2, v)) for v in L)

def encode(grey):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=black:s={TW}x{TH}:r=10,format=yuv420p,geq=lum={grey}:cb=128:cr=128',
        '-frames:v', str(N), '-c:v', 'libx265', '-x265-params', 'log-level=none:aud=1:repeat-headers=1:keyint=10:min-keyint=10:bframes=0:scenecut=0', '-f', 'hevc', '-'],
        check=True, stdout=subprocess.PIPE).stdout
    units = []
    for n in re.split(b'\0\0\0?\1', raw)[1:]:
        if n[0] >> 1 == 35: units.append([])
        units[-1].append(n)
    assert len(units) == N
    return units

def fragment(n):
    k = max(1, len(n[2:]) // 3); parts = [n[2:][i:i+k] for i in range(0, len(n) - 2, k)]; t = n[0] >> 1 & 63
    return [bytes([49 << 1, n[1], t | (128 if i == 0 else 0) | (64 if i == len(parts) - 1 else 0)]) + p for i, p in enumerate(parts)]

def index(track, t0, frames, ticks):
    """frames: [(offset, segments)]"""
    sizes = [sum(map(len, s)) for _, s in frames]
    segs = b''.join(deltas([len(x) for x in s]) for _, s in frames)
    q = rle1(2, [2 * t for t in ticks]) + f(4, deltas(sizes)) + f(5, b''.join(vi(o) for o, _ in frames)) + rle1(7, [len(s) for _, s in frames]) + \
        f(8, segs) + f(11, b''.join(struct.pack('<Q', crc32c(b''.join(s))) for _, s in frames))
    return box(b'tkfc', box(b'sdat', bytes(4) + f(1, track) + f(2, len(frames)) + u64(4, t0) + f(7, q)))

def make(path, drop=None, audio_hole=False, video_codec=515):
    """drop=(frame, sub-stream): leave that picture out, as if it never reached the recorder"""
    streams = {i: encode(g) for i, g in GREY.items()}
    ps = {i: [next(n for n in s[0] if n[0] >> 1 == t) for t in (32, 33, 34)] for i, s in streams.items()}
    video, audio, vt, at, body, pos = [], [], [], [], b'', 0
    for i in range(N):
        ids, sizes, segs = [12], [], [f(1, 2) + f(100, f(1, 515))]; sizes.append(len(segs[0]))
        for sid, s in streams.items():
            if drop == (i, sid): continue
            out = []
            for n in s[i]: out += fragment(n) if i % 10 == 0 and 16 <= n[0] >> 1 <= 21 and len(n) > 8 else [n]
            ids.append(sid); sizes.append(sum(map(len, out))); segs += out
        h = f(1, bytes(ids)) + f(2, b''.join(map(vi, sizes))); segs.insert(0, vi(len(h)) + h)
        video.append((pos, segs)); vt.append(0 if i == 0 else 90000 if i > 35 else 9000)   # slows to 1 frame/s at the end
        d = b''.join(segs); body += d; pos += len(d)
    n, hole = 0, 0
    for k in range(int(sum(vt) / 90000 * 50)):
        if audio_hole and 100 <= k < 110: hole += 160; continue
        d = bytes(0xff - (int(60 + 50 * math.sin(2 * math.pi * 440 * (k * 160 + j) / 8000)) & 0x7f) for j in range(160))
        audio.append((pos, [d])); at.append(0 if not at else 160 + hole); hole = 0; body += d; pos += 160
    rec = 7
    sub = lambda sid, x, y, w, h: f(1, f(1, sid) + f(2, f(2, 516) + f(5, x) + f(6, y) + f(16, w) + f(17, h) + f(109, b''.join(f(k, base64.b64encode(p)) for k, p in enumerate(ps[sid], 1)))))
    table = b''.join(sub(i, *POS[i], TW, TH) for i in POS) + sub(1, 16, 252, 2 * TW, 2 * TH)
    vtrk = f(1, 101) + f(2, b'1.test.cam00') + f(6, 90000) + f(9, f(1, 2) + f(100, f(2, video_codec) + f(3, 2 * TW) + f(4, 2 * TH) + f(108, table)))
    atrk = f(1, 301) + f(2, b'1.test.mic00') + f(6, 8000) + f(9, f(1, 3) + f(101, f(2, 769) + f(3, 8000) + f(5, 1)))
    out = box(b'avfs', bytes(16)) + box(b'ftyp', b'ave2' + bytes(12))
    out += box(b'datp', struct.pack('>QII', 1, 0, rec)[:12] + struct.pack('>I', rec) + bytes(8) + body)
    out += box(b'rcfc', index(101, T0, video, vt) + index(301, T0, audio, at)) + box(b'recc', box(b'recd', bytes(4) + f(1, rec) + f(11, vtrk) + f(11, atrk)))
    with open(path, 'wb') as o: o.write(out)
    return sum(vt) / 90000

if __name__ == '__main__': make(sys.argv[1])
