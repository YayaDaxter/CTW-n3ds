"""ctwa_check.py FILE.ctwa SOURCE.raw : decode a CTWA file like the 3DS DSP and report the SNR against the source
ctwa_check.py --verify FILE.ctwa SOURCE_AUDIO [FILE.ctwa SOURCE_AUDIO ...] : for each pair check the header the way
    music.c does (magic 'CTWA', version 1, channels 1..2, block_frames 1024, nblocks, rate), the file size, the
    duration against the source file (AT3: fact chunk; else ffmpeg) and the SNR of the first blocks against the
    source decoded by ffmpeg at the file's rate/channels.  Exit code 1 if any check fails."""
import subprocess, sys, struct
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
FFMPEG = HERE.parent / 'ffmpeg' / 'ffmpeg'
BF = 1024


def decode(d, nb, b0=0):
    """blocks b0 .. b0 + nb - 1 (each block starts on its own, like the player's seek)"""
    magic, ver, rate, ch, samples, bf, nblocks, loop = struct.unpack_from('<8I', d)
    co = struct.unpack_from('<16h', d, 32)
    nb = max(0, min(nb, nblocks - b0))
    out = np.zeros((nb * bf * 14, ch))
    pos = 64 + b0 * (16 + ch * bf * 8)
    for b in range(nb):
        hist = struct.unpack_from('<%dh' % (2 * ch), d, pos)
        for c in range(ch):
            h1, h2 = hist[2 * c], hist[2 * c + 1]
            base = pos + 16 + c * bf * 8
            o = b * bf * 14
            for fr in range(bf):
                hb = d[base + fr * 8]; p, sc = hb >> 4, hb & 15
                c1, c2 = co[2 * p], co[2 * p + 1]
                for i in range(14):
                    byte = d[base + fr * 8 + 1 + i // 2]
                    n = (byte >> 4) if i % 2 == 0 else (byte & 15)
                    if n >= 8: n -= 16
                    s = ((n << sc) * 2048 + c1 * h1 + c2 * h2 + 1024) >> 11
                    s = max(-32768, min(32767, s))
                    h2, h1 = h1, s
                    out[o + fr * 14 + i, c] = s
        pos += 16 + ch * bf * 8
    return out


def snr(src, out):
    n = min(len(src), len(out))
    e = src[:n] - out[:n]
    return n, 10 * np.log10(max((src[:n] ** 2).sum(), 1) / max((e ** 2).sum(), 1))


def source_pcm(src, rate, ch, nsamp, start=0):
    """nsamp samples of the source from output sample 'start', at the file's rate/channels (trimmed by sample
    counts: some AT3 files of the radio mod carry timestamps at half speed, so -ss/-t would be wrong)"""
    delay, srate = 0, rate
    if src.suffix.upper() == '.AT3':
        sys.path.insert(0, str(HERE))
        from psp_audio import at3_info
        _, srate, total, delay = at3_info(src)
    s0 = delay + start * srate // rate
    af = f'atrim=start_sample={s0}:end_sample={s0 + (nsamp + 64) * srate // rate},asetpts=PTS-STARTPTS'
    r = subprocess.run([str(FFMPEG), '-hide_banner', '-loglevel', 'fatal', '-i', str(src), '-af', af,
                        '-ac', str(ch), '-ar', str(rate), '-f', 's16le', '-'], capture_output=True)
    return np.frombuffer(r.stdout, '<i2').reshape(-1, ch).astype(np.float64)


def source_seconds(src):
    if src.suffix.upper() == '.AT3':
        sys.path.insert(0, str(HERE))
        from psp_audio import at3_info
        _, rate, total, _ = at3_info(src)
        if total:
            return total / rate
    r = subprocess.run([str(FFMPEG), '-hide_banner', '-i', str(src), '-f', 'null', '-'], capture_output=True,
                       text=True).stderr
    t = [l for l in r.replace('\r', '\n').split('\n') if 'time=' in l][-1].split('time=')[1].split()[0]
    h, m, s = t.split(':')
    return int(h) * 3600 + int(m) * 60 + float(s)


def verify(ctwa, src):
    d = Path(ctwa).read_bytes()
    magic, ver, rate, ch, samples, bf, nblocks, loop = struct.unpack_from('<8I', d)
    bad = []
    if not (magic == 0x41575443 and ver == 1 and 1 <= ch <= 2 and bf == BF and nblocks and rate):
        bad.append(f'header rejected by music.c (magic {magic:#x} ver {ver} ch {ch} bf {bf} nblocks {nblocks} '
                   f'rate {rate})')
        print(f'{Path(ctwa).name}: FAIL {"; ".join(bad)}')
        return False
    want = 64 + nblocks * (16 + ch * bf * 8)
    if len(d) != want:
        bad.append(f'size {len(d)} != {want}')
    if not ((nblocks - 1) * bf * 14 < samples <= nblocks * bf * 14):
        bad.append(f'samples {samples} do not fit {nblocks} blocks')
    sec, ssec = samples / rate, source_seconds(Path(src))
    if abs(sec - ssec) > 0.1:
        bad.append(f'duration {sec:.2f} s vs source {ssec:.2f} s')
    res = []                                    # SNR of the first two blocks and of two blocks in the middle
    for b0 in (0, nblocks // 2):
        src_pcm = source_pcm(Path(src), rate, ch, 2 * bf * 14, b0 * bf * 14)
        n, db = snr(src_pcm, decode(d, 2, b0))
        quiet = np.sqrt((src_pcm ** 2).mean()) < 30 if len(src_pcm) else True   # silence: SNR means nothing
        res.append(f'{"quiet" if quiet else f"{db:.1f} dB"} @ block {b0}')
        if not quiet and db < 10:
            bad.append(f'SNR {db:.1f} dB at block {b0}')
    print(f'{Path(ctwa).name}: {"FAIL " + "; ".join(bad) if bad else "ok"} - {rate} Hz {ch} ch loop {loop}, '
          f'{sec:.1f} s (source {ssec:.1f} s), {len(d) >> 20} MB, SNR {", ".join(res)}', flush=True)
    return not bad


if __name__ == '__main__':
    if sys.argv[1] == '--verify':
        a = sys.argv[2:]
        ok = all([verify(a[i], a[i + 1]) for i in range(0, len(a), 2)])
        sys.exit(0 if ok else 1)
    d = open(sys.argv[1], 'rb').read()
    magic, ver, rate, ch, samples, bf, nblocks, loop = struct.unpack_from('<8I', d)
    src = np.fromfile(sys.argv[2], '<i2').reshape(-1, ch).astype(np.float64)
    n, db = snr(src, decode(d, 4))
    print('rate %d ch %d samples %d blocks %d; SNR over %d samples: %.1f dB' % (rate, ch, samples, nblocks, n, db))
