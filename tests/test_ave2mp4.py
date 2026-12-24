import json, os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__)); TOOL = os.path.join(HERE, '..', 'ave2mp4.py'); sys.path.insert(0, HERE)
import make_ave as M

def rd(p):
    with open(p, 'rb') as f: return f.read()
def wr(p, d):
    with open(p, 'wb') as f: f.write(d)
def run(*a):
    r = subprocess.run([sys.executable, TOOL, *a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True); return r.returncode, r.stdout
def probe(p, *a): return subprocess.run(['ffprobe', '-v', 'error', *a, '-of', 'csv=p=0', p], check=True, stdout=subprocess.PIPE, text=True).stdout.split()
def times(p): return [float(x.split(',')[0]) for x in probe(p, '-select_streams', 'v:0', '-show_entries', 'packet=pts_time')]
def grey(p, stream, w, h):
    d = subprocess.run(['ffmpeg', '-v', 'error', '-i', p, '-map', stream, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-'], check=True, stdout=subprocess.PIPE).stdout
    return lambda x, y: d[y * w + x]

class T(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        c.t = tempfile.TemporaryDirectory(); c.d = c.t.name; c.good = os.path.join(c.d, 'good.ave'); c.secs = M.make(c.good)
        c.out = os.path.join(c.d, 'out'); c.rc, c.log = run(c.good, c.out)
    @classmethod
    def tearDownClass(c): c.t.cleanup()
    def f(self, n): return os.path.join(self.out, 'good.' + n)

    def test_good_is_clean(self):
        self.assertEqual(self.rc, 0, self.log); self.assertIn('match the CRC-32C', self.log); self.assertNotIn('WARNING', self.log); self.assertIn('NOT CHECKED', self.log)
    def test_tiles_in_place(self):
        g = grey(self.f('full.mp4'), '0:v', 320, 256)
        for i, (x, y) in {0: (80, 64), 4: (240, 64), 5: (80, 192), 6: (240, 192)}.items(): self.assertAlmostEqual(g(x, y), M.GREY[i], delta=2)
    def test_quick_is_whole_scene(self): self.assertAlmostEqual(grey(self.f('quick.mp4'), '0:v', 160, 128)(80, 64), M.GREY[1], delta=2)
    def test_timing(self):
        want = [i / 10 for i in range(36)] + [3.5 + i for i in range(1, 5)]
        for n in ('streams.mkv', 'quick.mp4', 'full.mp4'):
            got = sorted(times(self.f(n))); self.assertEqual(len(got), M.N, n)
            for a, b in zip(got, want): self.assertAlmostEqual(a, b, delta=0.002, msg=n)
    def test_streams_bit_exact(self):
        got = subprocess.run(['ffmpeg', '-v', 'error', '-i', self.f('streams.mkv'), '-map', '0:v:0', '-f', 'framemd5', '-'], stdout=subprocess.PIPE, text=True).stdout
        self.assertEqual(sum(not l.startswith('#') for l in got.splitlines()), M.N)
        d = subprocess.run(['ffmpeg', '-v', 'error', '-i', self.f('streams.mkv'), '-map', '0:v:0', '-c', 'copy', '-f', 'hevc', '-'], stdout=subprocess.PIPE).stdout
        for unit in M.encode(M.GREY[0]):
            for n in unit: self.assertIn(n, d)
    def test_changed_bit_is_reported(self):
        p = os.path.join(self.d, 'flip.ave'); b = bytearray(rd(self.good)); i = b.index(b'datp') + 4 + 24; b[i + 5000] ^= 1; wr(p, b)
        self.assertIn('1 of', run('--check', p)[1]); self.assertIn('FAIL', run('--check', p)[1])
    def test_missing_picture_is_reported_though_checksums_pass(self):
        p = os.path.join(self.d, 'drop.ave'); M.make(p, drop=(14, 5), audio_hole=True); rc, log = run('--check', p)
        self.assertEqual(rc, 0, log); self.assertIn('although every checksum passes', log); self.assertIn('0:00:01.40 to 0:00:02.00', log); self.assertIn('1 of 4 areas', log); self.assertIn('1 gaps in the audio, 0.20 s', log)
    def test_refuses_the_unknown(self):
        p = os.path.join(self.d, 'codec.ave'); M.make(p, video_codec=999); rc, log = run('--check', p); self.assertNotEqual(rc, 0); self.assertIn('999', log)
        p = os.path.join(self.d, 'junk.ave'); wr(p, b'hello' * 50); rc, log = run('--check', p); self.assertNotEqual(rc, 0); self.assertIn('not an Avigilon', log)
    def test_cut_off_file(self):
        p = os.path.join(self.d, 'cut.ave'); b = rd(self.good); wr(p, b + b[48:3000]); rc, log = run('--check', p)
        self.assertEqual(rc, 0, log); self.assertIn('cut off or damaged', log)
if __name__ == '__main__': unittest.main()
