"""psp_audio.py PSP_WAD_DIR OUT_DIR [options] : convert the PSP version's music to CTWA files for the port.

Each DS stream ("ambience" 0..29, cWavStream) that has a PSP recording becomes OUT_DIR/aNN.ctwa (DSP-ADPCM, 32 kHz,
stereo or mono like the source), played by the port (music.c) in place of the DS stream.  Needs tools/ffmpeg/ffmpeg
and tools/audio/dspenc (clang -O2).

Extra radio stations (port: music.c / radiox.h): every file a30.ctwa .. a49.ctwa that exists on the SD card is one
more station of the car radio, in this order, after the game's five and before "radio off".  The PSP-only
stations become a30..a35 (EXTRA below); --extra-dir DIR adds the audio files of that folder (any format ffmpeg
reads) as a36, a37, ... up to a49.  OUT_DIR/stations.txt gets one "NN NAME" line per extra station (name up to 23
characters; the port prints it in its trace).

Options:
  --radio-dir DIR        RADIO1..5.AT3 for the game's own five stations from another folder (a radio mod)
  --extra-dir DIR        more stations a36.. from the audio files of DIR (sorted by name unless --extra-order)
  --extra-order A,B,...  the --extra-dir files in this order (file names without extension, any case); files not
                         named come after them, sorted
  --extra-skip A,B,...   leave these --extra-dir files out
  --extra-prefix TEXT    stations.txt name of an --extra-dir station = TEXT + file name (e.g. "GTA4 ")
  --names FILE           station names for stations.txt from FILE, one "NN NAME" line per station (the format of
                         stations.txt; '#' starts a comment); a station not in FILE keeps the name it would get
                         (e.g. tools/audio/stations_test30.txt: the names of a30..a42 for test30)
  --extra-rate HZ        sample rate of the --extra-dir stations (default 32000; music.c takes the rate from the
                         file header)
  --only-extra           do not reconvert a00..a29: copy them from --base-dir (default build-out/audio_psp)
  --base-dir DIR         see --only-extra
  --jobs N               conversions run in parallel (default 1)"""
import os, shutil, struct, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
# CTW_FFMPEG / CTW_DSPENC: other binaries of the same tools (test30 builder: the reproducibility check compares a
# dspenc built with -ffp-contract=off against the one that made build-out/audio_all)
FFMPEG = Path(os.environ.get('CTW_FFMPEG') or HERE.parent / 'ffmpeg' / 'ffmpeg')
DSPENC = Path(os.environ.get('CTW_DSPENC') or HERE / 'dspenc')
RATE = 32000
# DS ambience -> PSP file (enum order checked against the PSP name table in the RU EBOOT, durations, and by
# correlation for RADIO1); 8 = SILENCE is left to the DS
MAP = {0: 'RADIO1', 1: 'CITY_LONGLOOP8BIT', 2: 'RADIO2', 3: 'CITY_LONGLOOP8BIT_WITHRAIN', 4: 'WATER_LONGLOOP8BIT',
       5: 'DRAGON_LOOP', 6: 'SINKING_CAR', 7: 'MISSIONCOMPLETE_16K', 9: 'WASTED', 10: 'BUSTED', 11: 'RADIO3',
       12: 'RADIO4', 13: 'RADIO5', 19: 'AIRPORT_DRY', 20: 'AIRPORT_WET', 21: 'LEEROCK_TUNE_4096',
       22: 'CHAN_TUNE_4096', 23: 'HESTON_TUNE_4096', 24: 'HSIN_TUNE_4096', 25: 'KENNY_TUNE_4096', 26: 'MEL_TUNE',
       27: 'RUDY_TUNE_4096', 28: 'ZHOU_TUNE_4096'}
NOT_LOOPED = {7, 9, 10}                                     # cWavStream::IsStreamLooped
# the stations only the PSP version has -> extra station slots of the port (file names as in the PSP ROM.WAD folder)
EXTRA_FIRST, EXTRA_LAST = 30, 49
EXTRA = {30: 'ANVIL', 31: 'CHINESE', 32: 'DFA', 33: 'KHALIL', 34: 'TORTOISE', 35: 'TOTH'}
EXTRA_DIR_FIRST = 36
AUDIO_EXT = {'.AT3', '.WAV', '.MP3', '.OGG', '.FLAC', '.M4A', '.AAC', '.OPUS', '.WMA'}
NAME_MAX = 23                                               # music.c: char xs_name[..][24]
BASE_DIR = HERE.parent.parent / 'build-out' / 'audio_psp'


def at3_info(path):
    """channels, rate, total samples, encoder delay (from the fact chunk)"""
    b = path.read_bytes()[:4096]
    ch, rate = struct.unpack_from('<HI', b, 0x16)
    p, total, delay = 12, None, 0
    while p + 8 <= len(b):
        cid, size = b[p:p + 4], struct.unpack_from('<I', b, p + 4)[0]
        if cid == b'fact':
            total = struct.unpack_from('<I', b, p + 8)[0]
            if size >= 8:
                delay = struct.unpack_from('<I', b, p + 12)[0]
        if cid == b'data':
            break
        p += 8 + size + (size & 1)
    return ch, rate, total, delay


def find(d, name):
    for f in d.iterdir():
        if f.stem.upper() == name.upper() and f.suffix.upper() == '.AT3':
            return f
    return None


def convert(src, dst, looped, out_rate=RATE):
    """one source file -> one .ctwa; returns the line to print, or None when it failed"""
    if src.suffix.upper() == '.AT3':
        ch, rate, total, delay = at3_info(src)
        trim = f'atrim=start_sample={delay}' + (f':end_sample={delay + total}' if total else '') + ',asetpts=PTS-STARTPTS'
        af = ['-af', trim]
    else:                                                   # anything else ffmpeg reads: as it is
        probe = subprocess.run([str(FFMPEG), '-hide_banner', '-i', str(src)], capture_output=True, text=True).stderr
        ch, rate, total, delay, af = (1 if ' mono' in probe else 2), 0, 0, 0, []
    ch = 2 if ch >= 2 else 1
    dec = subprocess.Popen([str(FFMPEG), '-hide_banner', '-loglevel', 'fatal', '-i', str(src)] + af +
                           ['-ac', str(ch), '-ar', str(out_rate), '-f', 's16le', '-'], stdout=subprocess.PIPE)
    enc = subprocess.run([str(DSPENC), str(ch), str(out_rate), '1' if looped else '0', str(dst)],
                         stdin=dec.stdout, capture_output=True, text=True)
    dec.wait()
    if enc.returncode or dec.returncode:
        print(f'{src.name}: FAILED {enc.stderr.strip()}', flush=True)
        return None
    samples = struct.unpack_from('<I', dst.read_bytes()[:64], 16)[0]
    return (f'{src.name}: {ch} ch, {out_rate} Hz, delay {delay}, {samples / out_rate:.1f} s -> {dst.name} '
            f'{dst.stat().st_size >> 10} KB')


def take(args, flag, has_value=True):
    if flag not in args:
        return None
    i = args.index(flag)
    if not has_value:
        del args[i]
        return True
    v = args[i + 1]
    del args[i:i + 2]
    return v


def names(v):
    return [s.strip().upper() for s in v.split(',') if s.strip()] if v else []


def read_names(path):
    """{slot: name} from a stations.txt-like file"""
    m = {}
    for line in Path(path).read_text().splitlines():
        line = line.split('#', 1)[0].strip()
        if not line:
            continue
        n, _, name = line.partition(' ')
        if not n.isdigit() or not name.strip() or not EXTRA_FIRST <= int(n) <= EXTRA_LAST:
            sys.exit(f'--names {path}: bad line "{line}" (want "NN NAME", NN {EXTRA_FIRST}..{EXTRA_LAST})')
        m[int(n)] = name.strip()
    return m


def main():
    args = sys.argv[1:]
    names_file = take(args, '--names')
    renamed = read_names(names_file) if names_file else {}
    radio_dir = take(args, '--radio-dir')
    extra_dir = take(args, '--extra-dir')
    order = names(take(args, '--extra-order'))
    skip = set(names(take(args, '--extra-skip')))
    prefix = take(args, '--extra-prefix') or ''
    extra_rate = int(take(args, '--extra-rate') or RATE)
    only_extra = take(args, '--only-extra', False)
    base_dir = Path(take(args, '--base-dir') or BASE_DIR)
    jobs_n = int(take(args, '--jobs') or 1)
    radio_dir = Path(radio_dir) if radio_dir else None
    extra_dir = Path(extra_dir) if extra_dir else None
    wad, out = Path(args[0]), Path(args[1])
    out.mkdir(parents=True, exist_ok=True)

    # (slot, source, station name or None, looped, rate)
    jobs = []
    if only_extra:
        for f in sorted(base_dir.glob('a[0-9][0-9].ctwa')):
            if int(f.stem[1:]) < EXTRA_FIRST and f.resolve() != (out / f.name).resolve():
                shutil.copyfile(f, out / f.name)
                print(f'copied {f.name} from {base_dir}', flush=True)
    else:
        for amb, name in sorted(MAP.items()):
            src = find(radio_dir, name) if radio_dir and name.startswith('RADIO') else None
            src = src or find(wad, name)
            jobs.append((amb, src, None, amb not in NOT_LOOPED, RATE, name))
    # the extra radio stations: a30.. (PSP-only stations), a36.. (--extra-dir)
    for n, name in sorted(EXTRA.items()):
        jobs.append((n, find(wad, name), name, True, RATE, name))
    if extra_dir:
        files = {f.stem.upper(): f for f in extra_dir.iterdir() if f.is_file() and f.suffix.upper() in AUDIO_EXT}
        for o in order:
            if o not in files:
                print(f'--extra-order {o}: no such file in {extra_dir}', flush=True)
        picked = [o for o in order if o in files] + sorted(k for k in files if k not in order)
        slot = EXTRA_DIR_FIRST
        for k in picked:
            if k in skip:
                print(f'{files[k].name}: skipped (--extra-skip)', flush=True)
                continue
            if slot > EXTRA_LAST:
                print(f'{files[k].name}: no free station slot (a{EXTRA_DIR_FIRST}..a{EXTRA_LAST})', flush=True)
                continue
            jobs.append((slot, files[k], prefix + files[k].stem, True, extra_rate, files[k].stem))
            slot += 1

    def run(job):
        n, src, station, looped, rate, name = job
        if not src:
            print(f'{n:2d} {name}: missing', flush=True)
            return None
        dst = out / f'a{n:02d}.ctwa'
        line = convert(src, dst, looped, rate)
        if line:
            print(f'{n:2d} {line}', flush=True)
        return dst if line else None

    with ThreadPoolExecutor(max(1, jobs_n)) as pool:
        done = list(pool.map(run, jobs))
    stations = [f'{j[0]} {renamed.get(j[0], j[2])[:NAME_MAX]}' for j, d in zip(jobs, done) if d and j[2] is not None]
    for j, d in zip(jobs, done):
        if d and j[2] is not None and j[0] in renamed and renamed[j[0]] != j[2]:
            print(f'{j[0]:2d} named "{renamed[j[0]][:NAME_MAX]}" (--names; was "{j[2]}")', flush=True)
    if stations:
        (out / 'stations.txt').write_text('\n'.join(stations) + '\n')
    total_bytes = sum(d.stat().st_size for d in done if d)
    print(f'converted {total_bytes >> 20} MB; folder {out}: '
          f'{sum(f.stat().st_size for f in out.glob("*.ctwa")) >> 20} MB in {len(list(out.glob("*.ctwa")))} files')


if __name__ == '__main__':
    main()
