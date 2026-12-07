"""Check the C geometry engine (runtime/gxc.c) and texture decoder (runtime/gxtex.c) against gx.py.

usage: gxcheck.py GXLOG [SNAPSHOT]
  GXLOG     file written by boot.py with CTW_GXLOG (pairs of u32: kind/offset, value)
  SNAPSHOT  boot.py snapshot: its VRAM is used to compare texture decoding for the textures of the last frame
The C code is compiled for armv5te and runs in Unicorn, like on the console (minus the FPU)."""
import io
import pickle
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import numpy as np
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_INTR
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, \
    UC_ARM_REG_LR, UC_ARM_REG_PC

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gx as gxmod  # noqa: E402

RT = HERE.parent / "runtime"
BUILD = RT / "build"
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
from toolchain import tool  # noqa: E402  (devkitARM location: $DEVKITARM, /opt/devkitpro, or the Windows folder)
CODE, STACK, LOG, TEXB = 0x10000000, 0x18000000, 0x20000000, 0x30000000
MAX_TRIS = 6144


def build():
    BUILD.mkdir(exist_ok=True)
    elf = BUILD / "gxtest.elf"
    srcs = [RT / "gxtest.c", RT / "gxc.c", RT / "gxtex.c"]
    cmd = [tool("arm-none-eabi-gcc"), "-marm", "-march=armv5te", "-O2", "-ffreestanding",
           "-fno-stack-protector", "-nostdlib", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fno-math-errno",
           "-T", str(RT / "armi_sim.ld"), "-Wl,--no-warn-rwx-segments", "-Wl,-e,gxtest_main", "-o", str(elf)] + \
          [str(s) for s in srcs] + ["-lgcc"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode or r.stderr.strip():
        print(r.stdout + r.stderr)
    if r.returncode:
        raise SystemExit("build failed")
    binf = BUILD / "gxtest.bin"
    subprocess.run([tool("arm-none-eabi-objcopy"), "-O", "binary", str(elf), str(binf)], check=True)
    nm = subprocess.run([tool("arm-none-eabi-nm"), str(elf)], capture_output=True, text=True, check=True)
    syms = {p[2]: int(p[0], 16) for p in (l.split() for l in nm.stdout.splitlines()) if len(p) == 3}
    return binf.read_bytes(), syms


class Machine:
    def __init__(self, code, syms):
        self.syms = syms
        self.mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.mu.mem_map(CODE, 0x800000)                   # code, data and the two GX frames (~1.6 MB)
        self.mu.mem_write(CODE, code)
        self.mu.mem_map(STACK - 0x100000, 0x100000)
        self.mu.hook_add(UC_HOOK_INTR, self._intr)
        self.on_frame = None

    def _intr(self, uc, intno, user):
        pc = uc.reg_read(UC_ARM_REG_PC)
        imm = struct.unpack("<I", uc.mem_read(pc - 4, 4))[0] & 0xFFFFFF
        if imm == 0xFE0000:
            uc.emu_stop()
        elif imm == 0xFE0001 and self.on_frame:
            self.on_frame(uc.reg_read(UC_ARM_REG_R0))

    def call(self, name, *args):
        mu = self.mu
        for r, a in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            mu.reg_write(r, a)
        mu.reg_write(UC_ARM_REG_SP, STACK - 16)
        mu.reg_write(UC_ARM_REG_LR, 0)
        mu.emu_start(self.syms[name], 0)

    def read_frame(self, addr):
        mu = self.mu
        ntris, nstates, x1, y1, x2, y2, clear = struct.unpack("<2i4iI", mu.mem_read(addr, 28))
        verts = np.frombuffer(bytes(mu.mem_read(addr + 28, ntris * 120)), dtype="<f4").reshape(ntris, 3, 10)
        so_off = addr + 28 + MAX_TRIS * 120
        state_of = np.frombuffer(bytes(mu.mem_read(so_off, ntris * 2)), dtype="<u2")
        st_off = so_off + MAX_TRIS * 2
        states = [struct.unpack("<3I", mu.mem_read(st_off + 12 * i, 12)) for i in range(nstates)]
        return verts, state_of, states, (x1, y1, x2, y2)


def compare_frame(cf, pf, fno, report):
    verts, state_of, states, vp = cf
    polys = pf["polys"]
    bad = []
    if len(polys) != len(verts):
        bad.append(f"tri count C={len(verts)} py={len(polys)}")
    if tuple(vp) != tuple(pf["viewport"]):
        bad.append(f"viewport C={vp} py={pf['viewport']}")
    n = min(len(polys), len(verts))
    worst = 0.0
    for i in range(n):
        tri, (attr, tp, pb) = polys[i]
        if states[state_of[i]] != (attr, tp, pb):
            bad.append(f"tri {i}: state C={[hex(x) for x in states[state_of[i]]]} py={[hex(attr), hex(tp), hex(pb)]}")
            break
        tw, th = 8 << ((tp >> 20) & 7), 8 << ((tp >> 23) & 7)
        for k in range(3):
            clip, col, tc = tri[k]
            want = list(clip) + [col[0] / 31, col[1] / 31, col[2] / 31, ((attr >> 16) & 31) / 31, tc[0] / tw,
                                 tc[1] / th]
            got = verts[i, k]
            scale = max(1.0, abs(clip[3]))
            err = max(abs(float(g) - float(w)) / (scale if j < 4 else 1.0) for j, (g, w) in enumerate(zip(got, want)))
            worst = max(worst, err)
            if err > 1e-3 and len(bad) < 4:
                bad.append(f"tri {i} v{k}: C={[round(float(x), 4) for x in got]} py={[round(float(x), 4) for x in want]}")
    report.append((fno, len(verts), worst, bad))


def main():
    log = Path(sys.argv[1]).read_bytes()
    snap_path = sys.argv[2] if len(sys.argv) > 2 else None
    code, syms = build()
    m = Machine(code, syms)
    npairs = len(log) // 8
    m.mu.mem_map(LOG, (len(log) + 0xFFFFF) & ~0xFFFFF)
    m.mu.mem_write(LOG, log[:npairs * 8])

    # Python reference frames
    ref = gxmod.GX()
    py_frames = []
    last = None
    for k, v in struct.iter_unpack("<II", log[:npairs * 8]):
        if k == 0xFFFF:
            ref.fifo(v)
        else:
            ref.port(k, v)
        if ref.last_frame is not last:
            last = ref.last_frame
            py_frames.append(last)
    print(f"log: {npairs:,} words, python frames: {len(py_frames)}")

    report = []
    c_count = [0]

    def on_frame(addr):
        i = c_count[0]
        c_count[0] += 1
        if i < len(py_frames):
            compare_frame(m.read_frame(addr), py_frames[i], i, report)

    m.on_frame = on_frame
    m.call("gxtest_main", LOG, npairs)
    print(f"C frames: {c_count[0]}")
    nbad = 0
    for fno, nt, worst, bad in report:
        if bad:
            nbad += 1
            if nbad <= 5:
                print(f"frame {fno}: {nt} tris, worst {worst:.2e}: " + "; ".join(bad))
    print(f"geometry: {len(report) - nbad}/{len(report)} frames match (worst error "
          f"{max((r[2] for r in report), default=0):.2e})")

    if snap_path and py_frames:
        class U(pickle.Unpickler):
            def find_class(self, mod, name):
                try:
                    return super().find_class(mod, name)
                except Exception:
                    return lambda *a, **k: None
        snap = U(io.BytesIO(zlib.decompress(open(snap_path, "rb").read()))).load()
        banks = snap["banks"]
        vramcnt = snap["globals"]["vramcnt"]
        tex, pal = bytearray(0x80000), bytearray(0x20000)
        for i in range(4):
            c = vramcnt[i]
            if c & 0x80 and (c & 7) == 3:
                slot = (c >> 3) & 3
                tex[slot * 0x20000:(slot + 1) * 0x20000] = banks[i][:0x20000]
        for i in (4, 5, 6):
            c = vramcnt[i]
            if c & 0x80 and (c & 7) == 3:
                if i == 4:
                    pal[0:0x10000] = banks[4][:0x10000]
                else:
                    slot = {0: 0, 1: 1, 2: 4, 3: 5}[(c >> 3) & 3]
                    pal[slot * 0x4000:(slot + 1) * 0x4000] = banks[i][:0x4000]
        m.mu.mem_map(TEXB, 0x600000)
        tb, pbuf, out = TEXB + 0x1000, TEXB + 0x81000, TEXB + 0xA1000
        m.mu.mem_write(tb, bytes(tex))
        m.mu.mem_write(pbuf, bytes(pal))
        m.mu.mem_write(TEXB, struct.pack("<12I", *[tb + i * 0x20000 for i in range(4)],
                                         *[pbuf + i * 0x4000 for i in range(8)]))
        keys = sorted({(tp, pb) for f in py_frames for _, (a, tp, pb) in f["polys"] if (tp >> 26) & 7})
        fmts, ok = {}, 0
        for tp, pb in keys:
            w, h = 8 << ((tp >> 20) & 7), 8 << ((tp >> 23) & 7)
            m.call("gxtest_tex", TEXB, tp, pb, out)
            got = np.frombuffer(bytes(m.mu.mem_read(out, w * h * 4)), dtype=np.uint8).reshape(h, w, 4)
            want = gxmod.decode_texture(tex, pal, tp, pb)
            f = (tp >> 26) & 7
            same = got.shape == want.shape and np.array_equal(got, want)
            fmts.setdefault(f, [0, 0])
            fmts[f][0] += 1
            fmts[f][1] += same
            ok += same
            if not same and fmts[f][0] - fmts[f][1] <= 2:
                d = np.argwhere(got != want)[:3] if got.shape == want.shape else "shape"
                print(f"texture {tp:#x}/{pb:#x} fmt {f} {w}x{h}: differs at {d}")
        print(f"textures: {ok}/{len(keys)} identical; per format (count, ok): {fmts}")


if __name__ == "__main__":
    main()
