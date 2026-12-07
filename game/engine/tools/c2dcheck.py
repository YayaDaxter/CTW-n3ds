"""Check the 3DS port's 2D compositor (port3ds/source/compose2d.c) against compose.py on simulator snapshots.

usage: c2dcheck.py SNAPSHOT [SNAPSHOT...] [--png DIR]
The C code is compiled for armv5te and runs in Unicorn with the snapshot's memory at the DS addresses, laid out
like on the console: every VRAM window is plain memory, each bank's data sits in the window VRAMCNT maps it to
and also at its LCDC address (where texture / extended palette uploads go).  Any access outside mapped memory
stops the run and is reported: on the console that would be a crash."""
import io
import pickle
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import numpy as np
from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, \
    UC_ARM_REG_LR, UC_ARM_REG_PC

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import compose  # noqa: E402
from toolchain import tool  # noqa: E402

RT = HERE.parent / "runtime"
PORT = HERE.parents[1] / "port3ds" / "source"
BUILD = RT / "build"
CODE, STACK, OUT = 0x10000000, 0x18000000, 0x20000000
BANK_SIZES = [0x20000, 0x20000, 0x20000, 0x20000, 0x10000, 0x4000, 0x4000, 0x8000, 0x4000]
BANK_LCDC = [0x06800000, 0x06820000, 0x06840000, 0x06860000, 0x06880000, 0x06890000, 0x06894000, 0x06898000,
             0x068A0000]
WINDOWS = [(0x06000000, 0x80000), (0x06200000, 0x20000), (0x06400000, 0x40000), (0x06600000, 0x20000),
           (0x06800000, 0xA4000)]


def bank_cpu_window(i, cnt):
    if not cnt & 0x80:
        return None
    mst, ofs = cnt & 7, (cnt >> 3) & 3
    if mst == 0:
        return BANK_LCDC[i]
    if i in (0, 1):
        return {1: 0x06000000 + ofs * 0x20000, 2: 0x06400000 + (ofs & 1) * 0x20000}.get(mst)
    if i == 2:
        return {1: 0x06000000 + ofs * 0x20000, 4: 0x06200000}.get(mst)
    if i == 3:
        return {1: 0x06000000 + ofs * 0x20000, 4: 0x06600000}.get(mst)
    if i == 4:
        return {1: 0x06000000, 2: 0x06400000}.get(mst)
    if i in (5, 6):
        o = (ofs & 1) * 0x4000 + (ofs & 2) * 0x10000
        return {1: 0x06000000 + o, 2: 0x06400000 + o}.get(mst)
    if i == 7:
        return 0x06200000 if mst == 1 else None
    if i == 8:
        return {1: 0x06208000, 2: 0x06600000}.get(mst)
    return None


def build():
    BUILD.mkdir(exist_ok=True)
    elf = BUILD / "c2dtest.elf"
    cmd = [tool("arm-none-eabi-gcc"), "-marm", "-march=armv5te", "-O2", "-ffreestanding", "-fno-stack-protector",
           "-nostdlib", "-Wall", "-Wextra", "-Wno-unused-parameter", "-I", str(PORT), "-I", str(RT),
           "-T", str(RT / "armi_sim.ld"), "-Wl,--no-warn-rwx-segments", "-Wl,-e,c2dtest_main", "-o", str(elf),
           str(RT / "c2dtest.c"), str(PORT / "compose2d.c"), "-lgcc"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode or r.stderr.strip():
        print(r.stdout + r.stderr)
    if r.returncode:
        raise SystemExit("build failed")
    binf = BUILD / "c2dtest.bin"
    subprocess.run([tool("arm-none-eabi-objcopy"), "-O", "binary", str(elf), str(binf)], check=True)
    nm = subprocess.run([tool("arm-none-eabi-nm"), str(elf)], capture_output=True, text=True, check=True)
    syms = {p[2]: int(p[0], 16) for p in (ln.split() for ln in nm.stdout.splitlines()) if len(p) == 3}
    return binf.read_bytes(), syms


class Hw:
    """compose.py adapter over the same flat memory the C code sees"""

    def __init__(self, mu, vramcnt, banks):
        self.mu, self.vramcnt, self.banks = mu, vramcnt, banks

    def io16(self, off):
        return struct.unpack("<H", self.mu.mem_read(0x04000000 + off, 2))[0]

    def io32(self, off):
        return struct.unpack("<I", self.mu.mem_read(0x04000000 + off, 4))[0]

    def pal(self, off, n):
        return bytes(self.mu.mem_read(0x05000000 + off, n))

    def oam(self, off, n):
        return bytes(self.mu.mem_read(0x07000000 + off, n))

    def vram(self, addr, n):
        out = bytearray(n)
        for b, s in WINDOWS:                         # zeros outside the windows; wrap is not needed by compose.py
            lo, hi = max(b, addr), min(b + s, addr + n)
            if lo < hi:
                out[lo - addr:hi - addr] = self.mu.mem_read(lo, hi - lo)
        return bytes(out)

    def gx3d(self):
        return None

    def _cfg(self):
        return [(i, self.vramcnt[i] & 7, (self.vramcnt[i] >> 3) & 3) for i in range(9) if self.vramcnt[i] & 0x80]

    def ext_bg(self, eng):
        if eng == 0:
            buf, found = bytearray(0x8000), False
            for i, mst, ofs in self._cfg():
                if i == 4 and mst == 4:
                    buf[0:0x8000] = self.banks[4][0:0x8000]
                    found = True
                elif i in (5, 6) and mst == 4:
                    o = (ofs & 1) * 0x4000
                    buf[o:o + 0x4000] = self.banks[i][0:0x4000]
                    found = True
            return bytes(buf) if found else None
        for i, mst, ofs in self._cfg():
            if i == 7 and mst == 2:
                return bytes(self.banks[7][0:0x8000])
        return None

    def ext_obj(self, eng):
        for i, mst, ofs in self._cfg():
            if eng == 0 and i in (5, 6) and mst == 5:
                return bytes(self.banks[i][0:0x2000])
            if eng == 1 and i == 8 and mst == 3:
                return bytes(self.banks[8][0:0x2000])
        return None


def run(path, code, syms, png_dir):
    class U(pickle.Unpickler):                        # snapshots refer to boot.py functions we do not need
        def find_class(self, mod, name):
            try:
                return super().find_class(mod, name)
            except Exception:
                return lambda *a, **k: None
    snap = U(io.BytesIO(zlib.decompress(open(path, "rb").read()))).load()
    g = snap["globals"]
    vramcnt = list(g["vramcnt"])
    banks = snap["banks"]
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(CODE, 0x400000)
    mu.mem_write(CODE, code)
    mu.mem_map(STACK - 0x100000, 0x100000)
    mu.mem_map(OUT, 0x100000)
    mu.mem_map(0x04000000, 0x2000)
    mu.mem_map(0x05000000, 0x1000)
    mu.mem_map(0x07000000, 0x1000)
    for b, s in WINDOWS:
        mu.mem_map(b, (s + 0xFFF) & ~0xFFF)
    for b, data in snap["mem"]:
        if b in (0x04000000, 0x05000000, 0x07000000):
            mu.mem_write(b, data)
    st = g.get("state", {})
    for i in range(9):                               # the Python model keeps VRAMCNT in a list
        mu.mem_write(0x04000240 + (i if i < 7 else i + 1), bytes([vramcnt[i]]))
        mu.mem_write(BANK_LCDC[i], banks[i])         # uploads through LCDC stay there on the console
    for i in range(9):
        a = bank_cpu_window(i, vramcnt[i])
        if a is not None:
            mu.mem_write(a, banks[i])
    fault = []

    def unmapped(uc, access, address, size, value, user):
        fault.append((address, uc.reg_read(UC_ARM_REG_PC)))
        return False

    mu.hook_add(UC_HOOK_MEM_UNMAPPED, unmapped)
    mu.hook_add(UC_HOOK_INTR, lambda uc, intno, user: uc.emu_stop())

    def call(name, *args):
        for r, a in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), args):
            mu.reg_write(r, a)
        mu.reg_write(UC_ARM_REG_SP, STACK - 16)
        mu.reg_write(UC_ARM_REG_LR, 0)
        try:
            mu.emu_start(syms[name], 0)
        except UcError as e:
            return str(e)
        return None

    hw = Hw(mu, vramcnt, banks)
    ok = True
    n = 256 * 192 * 4
    shots = []
    for eng in (0, 1):
        err = call("c2dtest_main", eng, OUT, OUT + n, OUT + 2 * n)
        if err or fault:
            a, pc = fault[-1] if fault else (0, 0)
            where = subprocess.run([tool("arm-none-eabi-addr2line"), "-f", "-e", str(BUILD / "c2dtest.elf"), hex(pc)],
                                   capture_output=True, text=True).stdout.replace("\n", " ")
            print(f"  engine {'AB'[eng]}: CRASH {err} address {a:#x} pc {pc:#x} {where}")
            return False
        under = np.frombuffer(bytes(mu.mem_read(OUT, n)), dtype=np.uint8).reshape(192, 256, 4)
        over = np.frombuffer(bytes(mu.mem_read(OUT + n, n)), dtype=np.uint8).reshape(192, 256, 4)
        has3d, bmode, bright, off = struct.unpack("<4i", bytes(mu.mem_read(OUT + 2 * n, 16)))
        img = under[..., :3].copy()
        m = over[..., 3] > 0
        img[m] = over[..., :3][m]
        i32 = img.astype(np.int32)
        if bmode == 1 and bright:
            img = (i32 + ((255 - i32) * bright >> 4)).astype(np.uint8)
        elif bmode == 2 and bright:
            img = (i32 - (i32 * bright >> 4)).astype(np.uint8)
        ref, info = compose.Engine(hw, eng).render()
        diff = int((np.abs(img.astype(np.int32) - ref.astype(np.int32)).max(axis=-1) > 0).sum())
        pct = 100.0 * diff / (256 * 192)
        print(f"  engine {'AB'[eng]}: has3d={has3d} bright={bmode}/{bright} off={off}  "
              f"pixels different from compose.py: {diff} ({pct:.2f}%)  {info}")
        if pct > 1.0:
            ok = False
        shots.append((img, ref))
    if png_dir:
        from PIL import Image
        row = [np.concatenate([a, b], axis=0) for a, b in shots]          # C on top, reference below
        Path(png_dir).mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.concatenate(row, axis=1)).save(Path(png_dir) / (Path(path).stem + "_c2d.png"))
    return ok


if __name__ == "__main__":
    args = sys.argv[1:]
    png = None
    if "--png" in args:
        png = args[args.index("--png") + 1]
        del args[args.index("--png"):args.index("--png") + 2]
    code, syms = build()
    good = True
    for p in args:
        print(p)
        good &= run(p, code, syms, png)
    print("RESULT:", "OK" if good else "PROBLEMS")
    sys.exit(0 if good else 1)
