"""`ctw.py selfcheck`: are the builder's tools here and do they work on this computer?  Needs no ROM, no ISO, no
mod - nothing of the game's: every input is made here (a grey picture, silence, a one-file romfs, a synthetic
signal).  It is what a new platform's folder (ctw.py bundle --platform ...) and the CI run first.

    1. tools      build.resources() finds makerom, bannertool, dspenc (required); ffmpeg is optional (without it:
                  no PSP music, no mod stations) - is it there, does it start, does `ffmpeg -decoders` list the
                  ATRAC3+ codecs (atrac3p: the PSP's .AT3, required of an ffmpeg that is there; atrac3pal and
                  atrac3 are reported only)
    2. SMDH       bannertool makesmdh on a generated 48x48 PNG -> an SMDH the builder can write its titles into
    3. CIA        bannertool makebanner + makerom (cia.pack: the very call a build makes) on our ELF +
                  data/ctw.rsf + a one-file romfs; the result's exheader passes exheader.check as a build's does.
                  Skipped with a note when the ELF is not here (a checkout without game/port3ds/ctw-port.elf)
    4. dspenc     PCM (synthetic_pcm: integers only, the same bytes on every system) piped through dspenc must give
                  the pinned file (DSPENC_SHA256)

The work folder's name is deliberately awkward (a space and Cyrillic letters): that is where the tools broke on
Windows before they were run inside it with relative names (cia.py).

About the pinned hash.  dspenc picks its 8 predictor pairs per file in floating point (fit_coefs: least squares +
k-means), so in principle a compiler that fuses a*b+c (FMA: clang on arm64 by default) and one that does not
(-ffp-contract=off, or x86_64 without FMA) can round a coefficient differently: docs/BUILDER.md measured that on
real music, 8 of 37 files differed.  For this signal both give the same file - measured 2026-12-07 on macOS arm64
with Apple clang: the binary in use (tools/audio/dspenc, clang -O2), a fresh -O2 build, -O2 -ffp-contract=off and
-O0 -ffp-contract=off all write DSPENC_SHA256.  So there is one golden value, not two; DSPENC_ALSO_OK is the place
for a second one, with the compiler and flags that gave it, should a platform's build ever differ here (such a
file is still valid DSP-ADPCM - the decoder is exact integer code - it only would not be bit-identical to ours).

Exit code 0 = every check passed (skipped ones do not count), 1 = something failed.  The lines are English: this
is a developer's / packager's command, not the user's window."""
import hashlib
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from . import art, banner, build, cia, exheader, no_window, write_text_lf

PCM_FRAMES, PCM_CH, PCM_RATE = 33075, 2, 22050            # 1.5 s of stereo: 3 blocks, the last one partly filled
PCM_SHA256 = "73d637232e225ff940ac22a3ceb7945ee340f3ba60a6069ebee11fa745c28992"      # synthetic_pcm() itself
DSPENC_SHA256 = "1f478923f89eca9713ffc5070aca1cd15734ebff412f236f484979f2e32200a9"   # dspenc 2 22050 1 (49,264 B)
DSPENC_ALSO_OK = {}                                       # {sha256: "which compiler / flags"}: none known (above)
WORK_NAME = "ctw selfcheck проверка"                      # a space and non-ASCII letters, on purpose
SELF_ID = 0xC7A3F                                         # the tiny CIA's unique id (never installed)


def synthetic_pcm(frames=PCM_FRAMES, ch=PCM_CH):
    """interleaved little-endian PCM16: a triangle wave falling in pitch + a square wave + low-passed and plain
    noise, faded in and out.  Integer arithmetic only (no sin(), no float): the same bytes everywhere"""
    out, seed, lp = [], 0x43545741, [0] * ch
    for n in range(frames):
        for c in range(ch):
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed >> 16) - 0x4000                   # -16384..16383
            lp[c] += (noise - lp[c]) >> 3
            period = 97 + 61 * c + (n >> 11)
            ph = n % period
            tri = (4 * abs(2 * ph - period) * 6000) // (2 * period) - 6000
            sq = 3000 if (n // (40 + 13 * c)) & 1 else -3000
            env = min(n, frames - n, 4096)
            v = ((tri + sq + lp[c] // 2 + noise // 16) * env) >> 12
            out.append(max(-32768, min(32767, v)))
    return struct.pack(f"<{len(out)}h", *out)


def _tool_run(cmd, cwd=None, data=None, timeout=120):
    """(exit code or None when it did not start, its output as text)"""
    try:
        r = subprocess.run([str(c) for c in cmd], input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           stdin=None if data is not None else subprocess.DEVNULL,
                           cwd=str(cwd) if cwd else None, timeout=timeout, **no_window())
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{type(e).__name__}: {e}"
    return r.returncode, r.stdout.decode("utf-8", "replace")


def atrac_decoders(text):
    """{codec: listed} from `ffmpeg -decoders`: the codecs atrac3p / atrac3pal, whose decoders ffmpeg names
    atrac3plus / atrac3plusal (" A....D atrac3plus   ATRAC3+ (...) (codec atrac3p)"), and plain atrac3"""
    names, codecs = set(), set()
    for line in text.splitlines():
        w = line.split()
        if len(w) >= 2 and len(w[0]) == 6 and w[0][0] in "VAS":
            names.add(w[1])
            if "(codec " in line:
                codecs.add(line.rsplit("(codec ", 1)[1].split(")")[0].strip())
    return {"atrac3p": bool({"atrac3p", "atrac3plus"} & names) or "atrac3p" in codecs,
            "atrac3pal": bool({"atrac3pal", "atrac3plusal"} & names) or "atrac3pal" in codecs,
            "atrac3": "atrac3" in names}


def check_tools(res, rep):
    for name in ("makerom", "bannertool", "dspenc"):
        p = Path(res[name])
        rep("ok" if p.is_file() else "FAILED", f"{name}: {p}" + ("" if p.is_file() else " is missing"))
    ff = Path(res["ffmpeg"])
    if not ff.is_file():
        rep("note", f"ffmpeg: absent ({ff}) - the builder works, without PSP music and mod stations")
        return
    code, text = _tool_run([ff, "-hide_banner", "-decoders"])
    if code != 0:
        rep("FAILED", f"ffmpeg: present ({ff}) but `ffmpeg -decoders` did not run "
                      f"({'exit ' + str(code) if code is not None else text.strip()[-200:]})"
                      + ("; an x86_64 ffmpeg on an Apple silicon Mac needs Rosetta" if sys.platform == "darwin"
                         else ""))
        return
    got = atrac_decoders(text)
    listed = ", ".join(f"{d} {'listed' if ok else 'NOT listed'}" for d, ok in got.items())
    if got["atrac3p"]:
        rep("ok", f"ffmpeg: present ({ff}); decoders: {listed}")
    else:
        rep("FAILED", f"ffmpeg: present ({ff}) but it cannot decode the PSP's ATRAC3+ music; decoders: {listed}")


def check_smdh(res, work, rep):
    """bannertool makesmdh on a generated picture; True when work/icon.smdh is good for the CIA step"""
    banner.png([[(90 + x, 90 + y, 120, 255) for x in range(48)] for y in range(48)], work / "icon.png")
    try:
        short_title, long_title = cia.titles("selfcheck")
        cia._run([Path(res["bannertool"]).resolve(), "makesmdh", "-s", short_title, "-l", long_title,
                  "-p", cia.PUBLISHER, "-i", "icon.png", "-f", "visible,allow3d,recordusage,new3ds",
                  "-o", "icon.smdh"], cwd=work)
        smdh = cia.set_titles((work / "icon.smdh").read_bytes(), short_title, long_title)
        (work / "icon.smdh").write_bytes(smdh)
    except (cia.CiaError, OSError) as e:
        rep("FAILED", f"SMDH: bannertool makesmdh on a generated 48x48 PNG: {e}")
        return False
    back = smdh[8 + 0x80:8 + 0x80 + 2 * len(long_title)].decode("utf-16-le")
    if back != long_title:
        rep("FAILED", f"SMDH: the long title reads back as {back!r}")
        return False
    rep("ok", f"SMDH: bannertool makesmdh on a generated 48x48 PNG -> {len(smdh)} bytes, titles written in full")
    return True


def check_cia(res, work, rep):
    """a tiny CIA as a build packs it (cia.pack), then the exheader check a build ends with"""
    elf = Path(res["elf"])
    if not elf.is_file():
        rep("skipped", f"CIA: our ELF is not here ({elf}) - makerom was not tried (build the port or take a "
                       f"release folder)")
        return
    if not Path(res["rsf"]).is_file():
        rep("FAILED", f"CIA: {res['rsf']} is missing")
        return
    try:
        banner.png([[(40, 40, 60, 255)] * 256 for _ in range(128)], work / "banner.png")
        art.write_silence(work / "silence.wav")
        cia._run([Path(res["bannertool"]).resolve(), "makebanner", "-i", "banner.png", "-a", "silence.wav",
                  "-o", "banner.bnr"], cwd=work)
        romfs = work / "romfs"
        romfs.mkdir(exist_ok=True)
        write_text_lf(romfs / "selfcheck.txt", "ctw.py selfcheck: a synthetic romfs, nothing of the game's\n")
        out = work / "selfcheck.cia"
        cia.pack(res["makerom"], work, out, elf, res["rsf"], SELF_ID, romfs)
        data = out.read_bytes()
        bad = exheader.check(exheader.parse(data), elf=str(elf), end=build.DATA_END,
                             program_id=0x0004000000000000 | SELF_ID << 8)
    except (cia.CiaError, exheader.ExheaderError, OSError, ValueError, struct.error) as e:
        rep("FAILED", f"CIA: {type(e).__name__}: {e}")
        return
    if bad:
        rep("FAILED", "CIA: makerom made it, but the exheader check fails: " + "; ".join(bad))
    else:
        rep("ok", f"CIA: bannertool makebanner + makerom on our ELF, ctw.rsf and a one-file romfs -> {len(data):,} "
                  f"bytes; exheader check passed (segments equal the ELF, memory, SVCs, services, save data)")


def check_dspenc(res, work, rep):
    enc = Path(res["dspenc"])
    if not enc.is_file():
        return                                             # check_tools said so
    pcm = synthetic_pcm()
    if hashlib.sha256(pcm).hexdigest() != PCM_SHA256:
        rep("FAILED", "dspenc: the synthetic signal itself differs on this Python (a bug of selfcheck.py)")
        return
    out = work / "selfcheck.ctwa"
    code, text = _tool_run([enc.resolve(), PCM_CH, PCM_RATE, 1, out.name], cwd=work, data=pcm)
    if code != 0 or not out.is_file():
        rep("FAILED", f"dspenc: did not run ({'exit ' + str(code) if code is not None else ''} "
                      f"{text.strip()[-200:]})")
        return
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    if sha == DSPENC_SHA256:
        rep("ok", f"dspenc: {len(pcm):,} bytes of synthetic PCM -> {out.stat().st_size:,} bytes, the pinned "
                  f"SHA-256 {sha[:16]}...")
    elif sha in DSPENC_ALSO_OK:
        rep("ok", f"dspenc: the known variant {sha[:16]}... ({DSPENC_ALSO_OK[sha]})")
    else:
        size = out.stat().st_size
        rep("FAILED", f"dspenc: SHA-256 {sha}, expected {DSPENC_SHA256} ({size:,} bytes"
                      + (": the length is wrong - on Windows a dspenc without binary stdin loses bytes"
                         if size != 49264 else ": same length - another compiler's floating point rounding in "
                         "fit_coefs?  See selfcheck.py, DSPENC_ALSO_OK") + ")")


def run(log=print):
    """every check; returns [(status, text)], status one of ok / FAILED / skipped / note"""
    report = []

    def rep(status, text):
        report.append((status, text))
        log(f"{status:<8}{text}")

    res = build.resources()
    log(f"ctw.py selfcheck: python {sys.version.split()[0]} on {sys.platform}, builder in {build.B}")
    check_tools(res, rep)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / WORK_NAME
        work.mkdir()
        have = all(Path(res[t]).is_file() for t in ("makerom", "bannertool"))
        if have and check_smdh(res, work, rep):
            check_cia(res, work, rep)
        elif not have:
            rep("skipped", "SMDH, CIA: makerom or bannertool is missing")
        check_dspenc(res, work, rep)
    return report


def main():
    """the `ctw.py selfcheck` command; returns the exit code"""
    for stream in (sys.stdout, sys.stderr):                # the work folder's name on a console that cannot show it
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    report = run()
    n = {s: sum(1 for st, _ in report if st == s) for s in ("ok", "FAILED", "skipped", "note")}
    print(f"selfcheck: {n['ok']} ok, {n['FAILED']} failed, {n['skipped']} skipped"
          + (" - FAILED" if n["FAILED"] else " - ok"))
    return 1 if n["FAILED"] else 0
