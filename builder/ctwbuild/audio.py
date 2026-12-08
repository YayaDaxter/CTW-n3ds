"""The builder's music step: the PSP disc image's .AT3 files and the user's radio mod -> aNN.ctwa (DSP-ADPCM) for
the port, with FIXED station slots.  Same decode / encode commands as tools/audio/psp_audio.py (which made
build-out/audio_all), so the same inputs give the same files; what differs:
  - the PSP files come straight out of the .iso / .cso (iso.py), nothing is mounted;
  - every mod station keeps its own slot (36 MASSIVE B ... 42 JNR, 43..46 the four long ones) whichever of them
    are chosen - psp_audio.py numbers --extra-dir files in sequence, which would shift names, icons and car groups;
  - converted files are kept in a cache folder and reused while source, rate and encoder are the same.
Everything comes from builder/profiles/default.json (audio.psp_map, extra_stations).  Standard library only; needs
the ffmpeg and dspenc binaries (paths given by the caller)."""
import hashlib
import json
import os
import struct
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import iso as isomod, no_window

WAD_DIR = "PSP_GAME/USRDIR/WAD"
NAME_MAX = 23                      # music.c: char xs_name[..][24]
CTWA_HEAD = 64                     # generous: the header of a .ctwa is smaller than this
# where the radio mod (the 'mod' stations' source) is published: both windows link to it
MOD_PAGE = "https://libertycity.net/files/gta-chinatown-wars/226884-radiostations-from-gta-4-eflc.html"


class AudioError(Exception):
    pass


def load_profile(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def catalog(profile):
    """every extra radio station the builder knows: [{slot, source 'psp'|'mod', file, name, genre, default}]"""
    x = profile["audio"]["extra_stations"]
    out = []
    for s in x["stations"]:
        out.append({"slot": s["slot"], "source": s["source"], "file": s["file"], "name": s["name"],
                    "genre": s.get("genre", ""), "default": True})
    for s in x.get("optional_stations", []):
        out.append({"slot": s["slot"], "source": s["source"], "file": s["file"], "name": s["name"],
                    "genre": s.get("genre", ""), "default": False})
    return sorted(out, key=lambda s: s["slot"])


def base_map(profile):
    """{DS stream number: PSP file name} and the set of streams that do not loop"""
    a = profile["audio"]
    return {int(k): v for k, v in a["psp_map"].items() if k != "note"}, set(a["not_looped"])


def at3_info(head):
    """channels, rate, total samples, encoder delay of an .AT3 (RIFF) from its first bytes"""
    if len(head) < 0x20 or head[:4] != b"RIFF":
        raise AudioError("not an .AT3 (RIFF) file")
    ch, rate = struct.unpack_from("<HI", head, 0x16)
    p, total, delay = 12, None, 0
    while p + 8 <= len(head):
        cid, size = head[p:p + 4], struct.unpack_from("<I", head, p + 4)[0]
        if cid == b"fact" and p + 12 <= len(head):
            total = struct.unpack_from("<I", head, p + 8)[0]
            if size >= 8 and p + 16 <= len(head):
                delay = struct.unpack_from("<I", head, p + 12)[0]
        if cid == b"data":
            break
        p += 8 + size + (size & 1)
    return ch, rate, total, delay


def estimate_bytes(head, out_rate):
    """size of the .ctwa an .AT3 becomes (DSP-ADPCM: 8 bytes per 14 samples per channel), and its seconds"""
    ch, rate, total, _ = at3_info(head)
    if not total or not rate:
        return 0, 0.0
    ch = 2 if ch >= 2 else 1
    samples = total * out_rate // rate
    return (samples + 13) // 14 * 8 * ch, total / rate


def iso_problem(img, profile):
    """None when the image is the PSP game the profile describes, else (code, detail) saying why not"""
    p = profile["audio"]["psp_iso"]
    disc = img.disc_id()
    files = img.listdir(WAD_DIR)
    want = p.get("at3_sizes", {})
    if not disc:
        return "not_psp", ""
    missing = [n for n in want if n + ".AT3" not in files]
    if missing and len(missing) == len(want):
        return "other_game", disc
    different = [n for n in want if n + ".AT3" in files and files[n + ".AT3"][1] != want[n]]
    if missing or different:
        return "modified", f"{disc}: " + ", ".join((missing + different)[:6])
    return None


def mod_files(folder):
    """{NAME (upper, no extension): Path} of the .at3 files of the mod folder; also looks one level down in a
    folder called Audio, so the user may pick the mod's top folder"""
    folder = Path(folder)
    for d in (folder, folder / "Audio", folder / "audio"):
        if d.is_dir():
            got = {f.stem.upper(): f for f in d.iterdir() if f.is_file() and f.suffix.upper() == ".AT3"}
            if got:
                return got
    return {}


def _fingerprint(head_mb, size):
    return hashlib.sha1(head_mb).hexdigest() + f":{size}"


def _file_sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Job:
    """one output file aNN.ctwa"""

    def __init__(self, slot, label, rate, looped, station=None, iso_name=None, path=None):
        self.slot, self.label, self.rate, self.looped = slot, label, rate, looped
        self.station = station           # the stations.txt name, None for the game's own streams
        self.iso_name = iso_name         # file name inside the disc image's WAD folder, or
        self.path = path                 # a file on disk (the mod)
        self.weight = 1                  # source bytes, for the progress bar
        self.fp = ""

    @property
    def out_name(self):
        return f"a{self.slot:02d}.ctwa"


def plan(profile, img=None, mod=None, slots=None):
    """the jobs for the given sources.  mod: the mod folder, or its files as {NAME: Path} (build.mod_sources: the
    user's folder and the embedded stations together).  slots: the extra stations wanted (None = every 'default'
    station whose source is given).  Returns (jobs, notes): notes name wanted stations that cannot be made."""
    a = profile["audio"]
    jobs, notes = [], []
    cat = catalog(profile)
    known = {s["slot"] for s in cat}
    for s in slots or ():
        if s not in known:
            notes.append(("unknown_slot", str(s)))
    files = img.listdir(WAD_DIR) if img else {}
    if img:
        m, not_looped = base_map(profile)
        for amb, name in sorted(m.items()):
            if name + ".AT3" in files:
                j = Job(amb, name, a["rate"], amb not in not_looped, iso_name=name + ".AT3")
                j.weight = files[name + ".AT3"][1]
                jobs.append(j)
            else:
                notes.append(("missing_iso", name))
    mfiles = mod if isinstance(mod, dict) else mod_files(mod) if mod else {}
    for s in cat:
        wanted = s["default"] if slots is None else s["slot"] in slots
        if not wanted:
            continue
        if s["source"] == "psp":
            if not img:
                if slots is not None:
                    notes.append(("needs_iso", s["name"]))
                continue
            if s["file"] + ".AT3" not in files:
                notes.append(("missing_iso", s["file"]))
                continue
            j = Job(s["slot"], s["name"], a["rate"], True, station=s["name"], iso_name=s["file"] + ".AT3")
            j.weight = files[s["file"] + ".AT3"][1]
        else:
            if not mod:
                if slots is not None:
                    notes.append(("needs_mod", s["name"]))
                continue
            if s["file"].upper() not in mfiles:
                notes.append(("missing_mod", s["file"] + ".at3"))
                continue
            p = mfiles[s["file"].upper()]
            j = Job(s["slot"], s["name"], a["extra_dir_rate"], True, station=s["name"], path=p)
            j.weight = p.stat().st_size
        jobs.append(j)
    return sorted(jobs, key=lambda j: j.slot), notes


# The ffmpeg / dspenc pairs now running.  "Stop" in the window must not wait for them: one long mod station
# (TORTOISE, 5.5 h of music) keeps its pair busy for about a minute.  terminate_all() ends them; a pair started
# after it sees cancelled() and ends itself (_convert), so none slips through.
_LIVE = set()
_LIVE_LOCK = threading.Lock()


def terminate_all():
    """end every running conversion (the build is being cancelled); the threads then raise AudioError"""
    with _LIVE_LOCK:
        procs = list(_LIVE)
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass


def _convert(ffmpeg, dspenc, src, dst, looped, out_rate, cancelled=None):
    """psp_audio.py convert(): ffmpeg decodes (trimmed to the fact chunk's samples), dspenc encodes"""
    with open(src, "rb") as f:
        ch, _rate, total, delay = at3_info(f.read(4096))
    trim = (f"atrim=start_sample={delay}" + (f":end_sample={delay + total}" if total else "")
            + ",asetpts=PTS-STARTPTS")
    ch = 2 if ch >= 2 else 1
    dec = subprocess.Popen([str(ffmpeg), "-hide_banner", "-loglevel", "fatal", "-i", str(src), "-af", trim,
                            "-ac", str(ch), "-ar", str(out_rate), "-f", "s16le", "-"], stdout=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, **no_window())
    # ffmpeg takes any path on every system (on Windows it reads its arguments as Unicode); dspenc is plain C and
    # gets them in the system's 8-bit code page there, so it runs inside the output folder with the bare file
    # name.  Its messages are decoded as UTF-8 with replacement: they are for the error text only.
    dst = Path(dst).resolve()
    try:
        enc = subprocess.Popen([str(Path(dspenc).resolve()), str(ch), str(out_rate), "1" if looped else "0",
                                dst.name], cwd=str(dst.parent), stdin=dec.stdout, stdout=subprocess.DEVNULL,
                               stderr=subprocess.PIPE, encoding="utf-8", errors="replace", **no_window())
    except OSError:
        dec.kill()
        dec.wait()
        raise
    dec.stdout.close()                                   # dspenc holds the pipe now; ffmpeg sees EPIPE if it dies
    with _LIVE_LOCK:
        _LIVE.update((dec, enc))
    try:
        if cancelled and cancelled():                    # cancelled between the check in run.one() and here
            dec.terminate()
            enc.terminate()
        _out, err = enc.communicate()
        dec.wait()
    finally:
        with _LIVE_LOCK:
            _LIVE.discard(dec)
            _LIVE.discard(enc)
    if enc.returncode or dec.returncode:
        if cancelled and cancelled():
            raise AudioError("cancelled")
        raise AudioError(f"{Path(src).name}: conversion failed (ffmpeg {dec.returncode}, dspenc {enc.returncode}) "
                         f"{(err or '').strip()[-300:]}")
    with open(dst, "rb") as f:
        samples = struct.unpack_from("<I", f.read(CTWA_HEAD), 16)[0]
    return ch, samples


def run(jobs, cache, ffmpeg, dspenc, img=None, workers=None, log=print, progress=None, cancelled=None):
    """convert every job into cache/aNN.ctwa (reusing files made before from the same source with the same tools).
    Returns {slot: Path}.  log(line): English lines; progress(fraction 0..1)."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    tmp = cache / "tmp"
    tmp.mkdir(exist_ok=True)
    for old in tmp.iterdir():
        try:
            old.unlink()
        except OSError:                      # Windows: still open in a tool left over from a killed build
            pass
    for t in (ffmpeg, dspenc):
        if not Path(t).is_file():
            raise AudioError(f"{t} is missing")
    tools = f"{_file_sha1(dspenc)[:16]}:{Path(ffmpeg).stat().st_size}"
    lock = threading.Lock()
    total = sum(j.weight for j in jobs) or 1
    done_w = [0]

    for j in jobs:                                       # fingerprints first (cheap: 1 MB per source)
        if j.iso_name:
            size = img.size_of(f"{WAD_DIR}/{j.iso_name}")
            j.fp = _fingerprint(img.read_file(f"{WAD_DIR}/{j.iso_name}", 1 << 20), size)
        else:
            with open(j.path, "rb") as f:
                j.fp = _fingerprint(f.read(1 << 20), j.path.stat().st_size)

    def one(j):
        if cancelled and cancelled():
            raise AudioError("cancelled")
        dst, meta = cache / j.out_name, cache / (j.out_name + ".json")
        key = {"source": j.fp, "rate": j.rate, "looped": j.looped, "tools": tools}
        reused = False
        if dst.is_file() and meta.is_file():
            try:
                old = json.loads(meta.read_text(encoding="utf-8"))
                reused = old.get("key") == key and old.get("size") == dst.stat().st_size
            except (ValueError, OSError):
                reused = False
        if reused:
            line = f"{j.slot:2d} {j.label}: ready (made earlier) -> {dst.name}"
        else:
            if meta.exists():
                meta.unlink()
            if j.iso_name:
                src = tmp / j.iso_name
                with lock:
                    img.extract(f"{WAD_DIR}/{j.iso_name}", src)
            else:
                src = j.path
            part = cache / (j.out_name + ".part")
            try:
                ch, samples = _convert(ffmpeg, dspenc, src, part, j.looped, j.rate, cancelled)
            except BaseException:
                if part.exists():                        # a failed or stopped conversion leaves no half file
                    part.unlink()
                raise
            finally:
                if j.iso_name and src.exists():
                    src.unlink()
                if part.exists() and not part.stat().st_size:
                    part.unlink()
            os.replace(part, dst)
            meta.write_text(json.dumps({"key": key, "size": dst.stat().st_size, "label": j.label}),
                            encoding="utf-8")
            line = (f"{j.slot:2d} {j.label}: {ch} ch, {j.rate} Hz, {samples / j.rate:.1f} s -> {dst.name} "
                    f"{dst.stat().st_size >> 10} KB")
        with lock:
            done_w[0] += j.weight
            log(line)
            if progress:
                progress(done_w[0] / total)
        return dst

    n = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    with ThreadPoolExecutor(n) as pool:
        futures = [pool.submit(one, j) for j in sorted(jobs, key=lambda j: -j.weight)]
        out, first = {}, None
        for j, f in zip(sorted(jobs, key=lambda j: -j.weight), futures):
            try:
                out[j.slot] = f.result()
            except (AudioError, isomod.IsoError, OSError) as e:
                first = first or e
        if first:
            raise AudioError(str(first))
    return out


def stations_txt(jobs):
    """the port's audio/stations.txt: one 'NN NAME' line per extra station, by slot"""
    lines = [f"{j.slot} {j.station[:NAME_MAX]}" for j in sorted(jobs, key=lambda j: j.slot) if j.station]
    return ("\n".join(lines) + "\n") if lines else ""
