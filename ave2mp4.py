#!/usr/bin/env python3
"""ave2mp4: convert an Avigilon Control Center native export (.ave) to ordinary video files.

  ave2mp4 export.ave              convert, into a folder named export_converted
  ave2mp4 export.ave outdir       convert, into outdir
  ave2mp4 --no-full export.ave    skip the slow full-resolution file
  ave2mp4 --check export.ave      only verify and describe; writes nothing

The input is only ever read, and nothing leaves your computer. The results are viewing
copies: the vendor's digital signature is NOT checked and does not carry over.
"""
import argparse, base64, collections, datetime, hashlib, json, mmap, multiprocessing, os, re, shutil, struct, subprocess, sys

__version__ = '0.1.0'

class Bad(Exception): pass
zz = lambda v: (v >> 1) ^ -(v & 1)

def varint(b, i):
    r = s = 0
    while True:
        c = b[i]; i += 1; r |= (c & 127) << s; s += 7
        if c < 128: return r, i
def varints(b):
    i, o = 0, []
    while i < len(b): v, i = varint(b, i); o.append(v)
    return o
def pb(b):
    """protobuf message -> {field: [values]}"""
    i, o = 0, collections.defaultdict(list)
    while i < len(b):
        k, i = varint(b, i); w = k & 7
        if w == 0: v, i = varint(b, i)
        elif w == 1: v = b[i:i+8]; i += 8
        elif w == 5: v = b[i:i+4]; i += 4
        elif w == 2: n, i = varint(b, i); v = b[i:i+n]; i += n
        else: raise Bad(f'unexpected protobuf wire type {w}')
        o[k >> 3].append(v)
    return o
def boxes(m, a, b):
    while a + 8 <= b:
        s = struct.unpack('>I', m[a:a+4])[0]
        if s < 8 or a + s > b: yield a, None, a, b; return
        yield a, bytes(m[a+4:a+8]), a + 8, a + s
        a += s
def rle(items):
    o = []
    for x in items: q = pb(x); o += [q[2][0] if q[2] else 0] * q[1][0]
    return o

_T = []
for _i in range(256):
    for _ in range(8): _i = (_i >> 1) ^ (0x82F63B78 if _i & 1 else 0)
    _T.append(_i)
def crc32c(b):
    c = 0; T = _T
    for x in b: c = T[(c ^ x) & 255] ^ (c >> 8)
    return c
def _crc_job(a):
    path, jobs = a; bad = 0
    with open(path, 'rb') as f:
        for o, s, want in jobs: f.seek(o); bad += crc32c(f.read(s)) != want
    return bad

def read(path):
    """-> mmap, frames {(camera, track): [(time_ns, offset, size, segment sizes, crc)]}, info, notes"""
    f = open(path, 'rb'); m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ); notes = []
    if m[4:8] != b'avfs' or m[28:36] != b'ftypave2': raise Bad('not an Avigilon .ave (ave2) file')
    dat, recs, frames, info = None, {}, collections.defaultdict(list), {}
    pend = []
    for a, t, b, e in boxes(m, 0, len(m)):
        if t is None: notes.append(f'file is cut off or damaged at byte {a}: {e-a} bytes not read'); break
        if t == b'datp':
            if dat: notes.append(f'data block at {dat[0]-8} has no index; skipped')
            dat = (b, e, struct.unpack('>I', m[b+12:b+16])[0])
        elif t == b'rcfc':
            if not dat: notes.append(f'index at {a} has no data block; skipped'); continue
            base = dat[0] + 24
            for _, t1, b1, e1 in boxes(m, b, e):
                if t1 != b'tkfc': continue
                for _, t2, b2, e2 in boxes(m, b1, e1):
                    if t2 != b'sdat': continue
                    p = pb(m[b2+4:e2]); q = pb(p[7][0]); n = p[2][0]
                    t0 = struct.unpack('<Q', p[4][0])[0]; c = 0; sz = []
                    for v in varints(q[4][0]): c += zz(v); sz.append(c)
                    off, dl, ns, sg = varints(q[5][0]), rle(q[2]), rle(q[7]), varints(q[8][0])
                    crc = struct.unpack(f'<{n}Q', q[11][0])
                    if not len(sz) == len(off) == len(dl) == len(ns) == n: raise Bad('index columns disagree')
                    k = tick = 0; L = []
                    for i in range(n):
                        c = 0; S = []
                        for v in sg[k:k+ns[i]]: c += zz(v); S.append(c)
                        k += ns[i]; tick += zz(dl[i])
                        if sum(S) != sz[i] or base + off[i] + sz[i] > dat[1]: raise Bad('frame outside its data block')
                        L.append((t0, tick, base + off[i], sz[i], S, crc[i]))
                    pend.append((dat[2], p[1][0], L))
            dat = None
        elif t == b'recc':
            for _, t1, b1, e1 in boxes(m, b, e):
                if t1 == b'recd': r = pb(m[b1+4:e1]); recs[r[1][0]] = r
    if dat: notes.append(f'last data block (at {dat[0]-8}, {dat[1]-dat[0]} bytes) has no index; skipped')
    if not recs: raise Bad('no recording descriptions found (file cut off before the first one ended?)')
    for rec, track, L in pend:
        r = recs.get(rec)
        if r is None: r = next(iter(recs.values())); notes.append(f'recording {rec} has no description; assumed same as the first')
        for tr in r[11]:
            tr = pb(tr)
            if tr[1][0] == track: break
        else: raise Bad(f'track {track} is not described')
        dev = tr[2][0].decode(); key = (dev, track); rate = tr[6][0]
        info.setdefault(key, []).append(tr)
        frames[key] += [(t0 + tick * 10**9 // rate, o, s, S, c) for t0, tick, o, s, S, c in L]
    for k in frames:
        ts = [x[0] for x in frames[k]]
        if any(y <= x for x, y in zip(ts, ts[1:])): notes.append(f'{k}: timestamps out of order in the source')
        frames[k].sort(key=lambda x: x[0])
    return m, frames, info, notes

def layout(tr):
    """video sub-streams: {id: (x, y, w, h, [VPS, SPS, PPS])}, full size"""
    v = pb(pb(tr[9][0])[100][0])
    if v[2] != [515] or not v[108]: raise Bad(f'video codec id {v[2]} is not one this tool has been tested on')
    out = {}
    for s in pb(v[108][0])[1]:
        s = pb(s); c = pb(s[2][0])
        if c[2] != [516]: raise Bad(f'sub-stream codec id {c[2]} unknown')
        out[s[1][0]] = (c[5][0], c[6][0], c[16][0], c[17][0], [base64.b64decode(pb(c[109][0])[i][0]) for i in (1, 2, 3)])
    return out, v[3][0], v[4][0]

def split(x, S):
    """one video frame -> {sub-stream id: ([NAL units], is_keyframe)}; rejoins RTP-style fragments (NAL type 49).
    Fragments the recorder never received in full are dropped; the caller sees that as a short slice count."""
    n, j = varint(x, 0); h = pb(x[j:j+n]); ids, sz = list(h[1][0]), varints(h[2][0])
    if len(ids) != len(sz) or j + n != S[0] or S[0] + sum(sz) != len(x): raise Bad('unexpected frame header')
    o, k, out = S[0], 1, {}
    for sid, z in zip(ids, sz):
        e = o + z; L = []; key = False; fu = None; sl = []
        while o < e:
            y = x[o:o+S[k]]; o += S[k]; k += 1
            if sid == 12: continue                       # camera metadata, not picture data
            t = (y[0] >> 1) & 63
            if t == 49:
                if y[2] & 0x80: fu = bytearray([(y[0] & 0x81) | (y[2] & 63) << 1, y[1]])
                if fu is None: continue
                fu += y[3:]
                if not y[2] & 0x40: continue
                y, fu = bytes(fu), None; t = (y[0] >> 1) & 63
            elif t in (48, 50): raise Bad(f'NAL type {t} not supported')
            L.append(y); key |= 16 <= t <= 21
            if t < 32: sl.append(y[2] >> 7)
        if o != e: raise Bad('sub-stream boundary mismatch')
        if sid != 12: out[sid] = (L, key, sl)
    return out

# ---- minimal Matroska writer (0.1 ms timestamps) ----
def el(i, d):
    if isinstance(d, int): d = d.to_bytes(max(1, (d.bit_length() + 7) // 8), 'big')
    elif isinstance(d, str): d = d.encode()
    elif isinstance(d, float): d = struct.pack('>d', d)
    return bytes.fromhex(i) + (len(d) | 1 << 56).to_bytes(8, 'big') + d
def hvcc(ps, chroma=1):
    raw = ps[1]; r = bytearray(); z = 0
    for c in raw:
        if z >= 2 and c == 3: z = 0; continue
        r.append(c); z = z + 1 if c == 0 else 0
    b = bytes([1]) + bytes(r[3:15]) + b'\xf0\0\xfc' + bytes([0xfc | chroma, 0xf8, 0xf8]) + b'\0\0' + bytes([0x0f, len(ps)])
    for p in ps: b += bytes([0x80 | (p[0] >> 1) & 63]) + b'\0\1' + struct.pack('>H', len(p)) + p
    return b

def write_mkv(m, vid, aud, subs, order, path, start, title):
    tr = b''
    for n, sid in enumerate(order, 1):
        x, y, w, h, ps = subs[sid]; cw, ch = sps_size(ps[1])
        tr += el('ae', el('d7', n) + el('73c5', n) + el('83', 1) + el('9c', 0) + el('536e', f'sub-stream {sid}: covers {w}x{h} at {x},{y}') +
                 el('86', 'V_MPEGH/ISO/HEVC') + el('63a2', hvcc(ps)) + el('e0', el('b0', cw) + el('ba', ch)))
    an = len(order) + 1
    if aud: tr += el('ae', el('d7', an) + el('73c5', an) + el('83', 2) + el('9c', 0) + el('86', 'A_MS/ACM') +
                     el('63a2', struct.pack('<HHIIHHH', 7, 1, 8000, 8000, 1, 8, 0)) + el('e1', el('b5', 8000.0) + el('9f', 1) + el('6264', 8)))
    ev = sorted([(t, 0, o, s, S) for t, o, s, S, _ in vid] + [(t, 1, o, s, S) for t, o, s, S, _ in aud])
    end = (ev[-1][0] - start) / 1e5
    written = collections.Counter()
    with open(path, 'wb') as f:
        f.write(el('1a45dfa3', el('4286', 1) + el('42f7', 1) + el('42f2', 4) + el('42f3', 8) + el('4282', 'matroska') + el('4287', 4) + el('4285', 2)))
        f.write(bytes.fromhex('18538067') + b'\x01' + b'\xff' * 7)
        date = start - 978307200 * 10**9
        f.write(el('1549a966', el('2ad7b1', 100000) + el('4489', float(end)) + el('4461', date.to_bytes(8, 'big')) + el('7ba9', title) + el('4d80', 'ave2mp4') + el('5741', 'ave2mp4')))
        f.write(el('1654ae6b', tr)); buf = b''; c0 = None
        def flush():
            if buf: f.write(el('1f43b675', el('e7', c0) + bytes(buf)))
        for t, kind, o, s, S in ev:
            tk = round((t - start) / 1e5)
            if c0 is None or tk - c0 > 20000: flush(); buf = bytearray(); c0 = tk
            blk = lambda n, key, d: el('a3', bytes([0x80 | n]) + struct.pack('>h', tk - c0) + (b'\x80' if key else b'\0') + d)
            if kind: buf += blk(an, True, m[o:o+s]); continue
            g = split(m[o:o+s], S)
            for n, sid in enumerate(order, 1):
                L, key, sl = g.get(sid, ([], False, []))
                if not sl: continue
                buf += blk(n, key, b''.join(struct.pack('>I', len(u)) + u for u in L)); written[sid] += 1
        flush()
    return dict(written)

def find_damage(m, vid, order):
    """-> [(from_ns, to_ns, sub-stream)]: picture data missing in the source, until that area's next intact key picture"""
    want = {}; open_ = {}; out = []
    for _, o, s, S, _ in vid[:300]:
        for sid, g in split(m[o:o+s], S).items(): want[sid] = max(want.get(sid, 0), len(g[2]))
    for t, o, s, S, _ in vid:
        g = split(m[o:o+s], S)
        for sid in order:
            _, key, sl = g.get(sid, ([], False, []))
            hurt = len(sl) != want[sid] or sl[0] != 1
            if sid in open_ and key and not hurt: out.append((open_.pop(sid), t, sid))
            if hurt: open_.setdefault(sid, t)
    return sorted(out + [(t, vid[-1][0], sid) for sid, t in open_.items()])

def gaps(frames, limit):
    ts = [x[0] for x in frames]
    return [(a, b) for a, b in zip(ts, ts[1:]) if b - a > limit]

def integrity(rep, skipped):
    """plain-language findings for the terminal and NAME.integrity.txt"""
    hms = lambda x: '%d:%02d:%05.2f' % (x // 3600, x // 60 % 60, x % 60); L = []; warn = False
    def W(t): nonlocal warn; warn = True; L.append('WARNING: ' + t)
    L.append(f"File: {rep['input']['name']}\nSHA-256: {rep['input']['sha256']}")
    if skipped: W('stored checksums were NOT checked (--skip-checksums).')
    elif rep['checksum_failures']: W(f"{rep['checksum_failures']} of {rep['frames']} frames FAIL the checksum stored with them. This copy is damaged or altered; ask for a new export.")
    else: L.append(f"Checksums: all {rep['frames']} audio and video frames match the CRC-32C values stored in the file.\n"
                   "  This shows the frames were not accidentally corrupted since those values were written. It is not proof\n"
                   "  against deliberate editing: a CRC has no secret and can be recomputed by anyone.")
    L.append("Avigilon digital signature: NOT CHECKED by this tool. Avigilon's documentation says its Player can authenticate\n"
             "  an export (Player menu: Authenticate Images). Do that with the original .ave, never with a converted file.")
    for n in rep['notes']: W(n)
    for c in rep['cameras']:
        d = c['incomplete_picture_data']; ev = []
        for x in d:
            if ev and x['from_seconds'] <= ev[-1][1]: ev[-1][1] = max(ev[-1][1], x['to_seconds']); ev[-1][2].append(x)
            else: ev.append([x['from_seconds'], x['to_seconds'], [x]])
        c['incomplete_moments'] = len(ev)
        if ev:
            W(f"{c['device']}: the recording has INCOMPLETE PICTURE DATA at {len(ev)} moments" + ('' if skipped or rep['checksum_failures'] else ', although every checksum passes') + '.\n'
              "  The missing data was already missing when the checksums were written, so conversion did not cause it, and a\n"
              "  passing checksum does not mean the recording is complete. The file does not say why (lost network packets\n"
              "  between camera and recorder are a common cause). Part of the picture may freeze or smear at these times:")
            for a, b, xs in ev:
                full = [x['area'] for x in xs if x['area'] != 'whole-scene copy']
                L.append(f"    {hms(a)} to {hms(b)}  ({xs[0]['from_utc']})  " + (f'{len(full)} of {len(c["tile_substreams"])} areas of the full picture' if full else 'full picture intact; only the reduced-size copy affected'))
        else: L.append(f"{c['device']}: no incomplete picture data found.")
        g = c['audio_gaps']
        if g:
            W(f"{c['device']}: {len(g)} gaps in the audio, {sum(x['missing_ms'] for x in g)/1000:.2f} s in total, filled with silence:")
            L += [f"    {hms(x['at_seconds'])}  {x['missing_ms']} ms" for x in g]
        L.append(f"{c['device']}: longest time between two video frames: {c['longest_frame_interval_s']} s. (Recorders may store fewer frames when nothing moves.)")
    return '\n'.join(L), warn

def sps_size(sps):
    r = bytearray(); z = 0
    for c in sps:
        if z >= 2 and c == 3: z = 0; continue
        r.append(c); z = z + 1 if c == 0 else 0
    if (r[2] >> 1) & 7: raise Bad('SPS with temporal sub-layers not supported')
    v = int.from_bytes(r, 'big'); n = len(r) * 8; p = (15) * 8
    def bit():
        nonlocal p; p += 1; return v >> (n - p) & 1
    def ue():
        k = 0
        while not bit(): k += 1
        x = 1
        for _ in range(k): x = x << 1 | bit()
        return x - 1
    ue(); ch = ue()
    if ch != 1: raise Bad('only 4:2:0 video supported')
    w, h = ue(), ue()
    if bit(): l, rr, t, b = ue(), ue(), ue(), ue(); w -= 2 * (l + rr); h -= 2 * (t + b)
    return w, h

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for c in iter(lambda: f.read(1 << 22), b''): h.update(c)
    return h.hexdigest()
iso = lambda ns: datetime.datetime.fromtimestamp(ns // 10**9, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S') + f'.{ns % 10**9 // 10**6:03d}Z'
def ff(args):
    print('  $ ffmpeg ' + ' '.join(args), file=sys.stderr)
    r = subprocess.run(['ffmpeg', '-hide_banner', '-v', 'warning', '-stats', '-nostdin', '-y'] + args)
    if r.returncode: raise Bad(f'ffmpeg failed ({r.returncode})')

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('input'); ap.add_argument('outdir', nargs='?')
    ap.add_argument('--check', action='store_true', help='verify and describe only'); ap.add_argument('--no-full', action='store_true', help='skip the full-resolution encode')
    ap.add_argument('--version', action='version', version=__version__)
    ap.add_argument('--skip-checksums', action='store_true', help='save time when already checked')
    ap.add_argument('--crf', default='18'); ap.add_argument('--preset', default='veryfast')
    a = ap.parse_args()
    if not os.path.isfile(a.input): raise Bad(f'no such file: {a.input}')
    if not a.check:
        if not shutil.which('ffmpeg'): raise Bad('ffmpeg was not found. Install it first (Mac: brew install ffmpeg)')
        a.outdir = a.outdir or os.path.splitext(a.input)[0] + '_converted'
    print('reading and checking', a.input, flush=True)
    m, frames, info, notes = read(a.input)
    notes[:] = dict.fromkeys(notes)
    jobs = [(o, s, c) for L in frames.values() for _, o, s, _, c in L]; jobs.sort(); n = max(1, len(jobs) // 32)
    with multiprocessing.Pool(min(6, os.cpu_count() or 1)) as pool:
        bad = sum(pool.imap_unordered(_crc_job, [(a.input, jobs[i:i+n]) for i in range(0, len(jobs), n)])) if not a.skip_checksums else None
    print(f'{len(jobs)} frames,', 'checksums skipped' if bad is None else f'{bad} checksum failures')
    rep = dict(tool='ave2mp4 ' + __version__, input=dict(name=os.path.basename(a.input), bytes=len(m), sha256=sha(a.input)),
               frames=len(jobs), checksum_failures=bad, notes=notes, cameras=[])
    vids = [k for k in frames if pb(info[k][0][9][0])[100]]; auds = [k for k in frames if pb(info[k][0][9][0])[101]]
    for k in frames:
        if k not in vids + auds: notes.append(f'stream {k} is neither known video nor audio; not converted')
    stem0 = re.sub(r'[^\w.-]+', '_', os.path.splitext(os.path.basename(a.input))[0])
    for k in vids:
        lay = [layout(t) for t in info[k]]
        if any({i: v[:4] for i, v in l[0].items()} != {i: v[:4] for i, v in lay[0][0].items()} for l in lay): raise Bad('picture layout changes during the export')
        subs, W, H = lay[0]; dev = k[0].rsplit('.', 1)[0]
        ak = [x for x in auds if x[0].rsplit('.', 1)[0] == dev]; aud = frames[ak[0]] if ak else []
        if ak:
            c = pb(pb(info[ak[0]][0][9][0])[101][0])
            if (c[2], c[3], c[5]) != ([769], [8000], [1]): raise Bad(f'audio codec {dict(c)} not one this tool has been tested on')
        V = frames[k]; seen = set(); [seen.update(split(m[o:o+s], S)) for _, o, s, S, _ in V[:300]]
        order = sorted(seen); tiles = [i for i in order if subs[i][2:4] != (W, H)]; whole = [i for i in order if i not in tiles]
        tile_ok = sum(subs[i][2] * subs[i][3] for i in tiles) == W * H and all(sps_size(subs[i][4][1]) == subs[i][2:4] for i in tiles)
        start = min(V[0][0], aud[0][0] if aud else V[0][0])
        big = sorted(((b - a_) / 1e9, iso(a_)) for a_, b in zip([x[0] for x in V], [x[0] for x in V][1:]) if b - a_ > 2.5e9)
        cam = dict(device=k[0], start_utc=iso(start), end_utc=iso(V[-1][0]), seconds=round((V[-1][0] - start) / 1e9, 3), size=[W, H], video_frames=len(V),
                   audio_packets=len(aud), whole_scene_substreams={i: sps_size(subs[i][4][1]) for i in whole}, tile_substreams={i: subs[i][:4] for i in tiles},
                   video_gaps_over_2_5s=[dict(after=t, seconds=round(g, 3)) for g, t in big], outputs={})
        rep['cameras'].append(cam); ox, oy = (min(v[n] for v in subs.values()) for n in (0, 1))
        cam['incomplete_picture_data'] = [dict(from_seconds=round((x - start) / 1e9, 2), to_seconds=round((y - start) / 1e9, 2), from_utc=iso(x), substream=sid,
            area='whole-scene copy' if sid in whole else 'x{} y{} {}x{}'.format(subs[sid][0] - ox, subs[sid][1] - oy, *subs[sid][2:4])) for x, y, sid in find_damage(m, V, order)]
        cam['audio_gaps'] = [dict(at_seconds=round((x - start) / 1e9, 2), missing_ms=round((y - x) / 1e6) - 20) for x, y in gaps(aud, 30 * 10**6)]
        cam['longest_frame_interval_s'] = round(max(y[0] - x[0] for x, y in zip(V, V[1:])) / 1e9, 2)
        if a.check: continue
        os.makedirs(a.outdir, exist_ok=True); stem = os.path.join(a.outdir, stem0 + ('' if len(vids) == 1 else '.' + dev))
        mkv = stem + '.streams.mkv'; print('writing', mkv)
        wrote = write_mkv(m, V, aud, subs, order, mkv, start, stem0)
        cam['frames_per_substream'] = wrote
        outs = [mkv]; A = ['-map', '0:a', '-af', 'aresample=async=1:min_hard_comp=0.03:first_pts=0', '-c:a', 'aac', '-b:a', '96k', '-ar', '48000'] if aud else []
        meta = ['-metadata', 'creation_time=' + iso(start), '-movflags', '+faststart']
        if whole:
            w = max(whole, key=lambda i: sps_size(subs[i][4][1])[0]); q = stem + '.quick.mp4'
            ff(['-i', mkv, '-map', f'0:v:{order.index(w)}', '-c:v', 'copy', '-tag:v', 'hvc1', *A, *meta, q]); outs.append(q)
        if tiles and not tile_ok: notes.append('tiles do not cover the picture exactly; no full-size file made')
        elif tiles and not a.no_full:
            x0, y0 = min(subs[i][0] for i in tiles), min(subs[i][1] for i in tiles)
            fg = ''.join(f'[0:v:{order.index(i)}]' for i in tiles) + f'xstack=inputs={len(tiles)}:layout=' + '|'.join(f'{subs[i][0]-x0}_{subs[i][1]-y0}' for i in tiles)
            fg += ',scale=out_range=tv,format=yuv420p[v]'; full = stem + '.full.mp4'
            ff(['-i', mkv, '-filter_complex', fg, '-map', '[v]', '-fps_mode', 'passthrough', '-enc_time_base', '1:10000', '-c:v', 'libx264', '-preset', a.preset, '-crf', a.crf,
                '-force_key_frames', 'expr:gte(t,n_forced*4)', *A, *meta, full]); outs.append(full)
        for o in outs: cam['outputs'][os.path.basename(o)] = dict(bytes=os.path.getsize(o), sha256=sha(o))
    rep['assumptions'] = ['format worked out from one export, not from vendor documentation', 'times are the recorder clock in UTC; local time zone is not decoded',
                          'audio read as G.711 mu-law', 'full.mp4 is re-encoded; streams.mkv is not', 'vendor digital signature not verified']
    text, warn = integrity(rep, a.skip_checksums)
    print('\n==== INTEGRITY ' + '=' * 60 + '\n' + text + '\n' + '=' * 75, file=sys.stderr, flush=True)
    if not a.check:
        open(os.path.join(a.outdir, stem0 + '.report.json'), 'w', encoding='utf-8').write(json.dumps(rep, indent=1))
        open(os.path.join(a.outdir, stem0 + '.integrity.txt'), 'w', encoding='utf-8').write(text + '\n')
    print('done' + (', WITH WARNINGS (above)' if warn else ''))
def cli():
    try: main()
    except Bad as e: sys.exit(f'ave2mp4: {e}')
    except (IndexError, KeyError, struct.error, UnicodeDecodeError) as e:
        sys.exit(f'ave2mp4: this file does not have the structure expected ({type(e).__name__}: {e}); nothing was verified')

if __name__ == '__main__': cli()
