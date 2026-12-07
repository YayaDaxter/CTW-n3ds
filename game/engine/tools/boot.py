"""Boot the CTW ARM9 binary in Unicorn using the SAME memory model the 3DS build will provide.

Purpose: learn which BIOS calls, hardware registers and SDK services the game needs
before the native 3DS runtime exists.  Memory regions here are exactly the ones the
3DSX can provide (no DS mirrors); any other access is reported.
"""
import csv
import os
import struct
import sys
import collections
import ctypes
from pathlib import Path

from unicorn import *
from unicorn.arm_const import *

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments

RTMODE = bool(os.environ.get("CTW_RT"))            # the C runtime (rt.c) provides the SDK/hardware layer instead of Python
ROM = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parents[1] / "rom" / "ctw.nds"
SYMS = HERE.parents[1] / "ctw-native-pica" / "symbols.csv"
MAX_INSN = int(sys.argv[2]) if len(sys.argv) > 2 else 60_000_000
VBLANK_INSNS = int(os.environ.get("CTW_VBI", "1100000"))   # ~67 MHz / 60 Hz (CTW_VBI: test other CPU speeds)

rom = ROM.read_bytes()
segs, entry, _bss = build_segments(rom)

names = {}
for r in csv.DictReader(open(SYMS)):
    if r["bank"] == "main" and not r["symbol"].startswith("."):
        names[int(r["address"], 16)] = r["symbol"].split("\t")[0]
sorted_addrs = sorted(names)
import bisect


def sym(addr):
    i = bisect.bisect_right(sorted_addrs, addr & ~1) - 1
    if i < 0:
        return hex(addr)
    base = sorted_addrs[i]
    off = (addr & ~1) - base
    return f"{names[base]}+{off:#x}" if off else names[base]


mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
mu.ctl_set_cpu_model(UC_CPU_ARM_946)

# --- memory model identical to the planned 3DS layout ---------------------------
mu.mem_map(0x01FF8000, 0x2000000 - 0x01FF8000 + 0x800000)   # ITCM .. end of RAM mirror area (0x02800000)
IO = (0x04000000, 0x2000)
mu.mem_map(0x04000000, 0x2000)
mu.mem_map(0x04100000, 0x1000)
mu.mem_map(0x05000000, 0x1000)
mu.mem_map(0x07000000, 0x1000)

# --- VRAM: nine banks A..I, each a host buffer visible at a window chosen by VRAMCNT ----------
BANK_SIZES = [0x20000, 0x20000, 0x20000, 0x20000, 0x10000, 0x4000, 0x4000, 0x8000, 0x4000]
BANK_LCDC = [0x06800000, 0x06820000, 0x06840000, 0x06860000, 0x06880000, 0x06890000, 0x06894000, 0x06898000,
             0x068A0000]
import mmap
bank_map = [mmap.mmap(-1, s) for s in BANK_SIZES]                 # page-aligned host memory
bank_buf = [(ctypes.c_char * s).from_buffer(m) for s, m in zip(BANK_SIZES, bank_map)]
vramcnt = [0] * 9
vram_mapped = []


def bank_cpu_window(i, cnt):
    """Address at which the ARM9 sees bank i for this VRAMCNT value (None: not CPU visible)."""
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


def remap_vram():
    for a, s, _ in vram_mapped:
        mu.mem_unmap(a, s)
    vram_mapped.clear()
    for i in range(9):
        a = bank_cpu_window(i, vramcnt[i])
        if a is not None:
            try:
                mu.mem_map_ptr(a, BANK_SIZES[i], UC_PROT_ALL, ctypes.addressof(bank_buf[i]))
                vram_mapped.append((a, BANK_SIZES[i], i))
            except UcError as e:                           # two banks on one window (hardware ORs them)
                print(f"!! VRAM bank {i} at {a:#x}: {e}")


def vram_read(addr, n):
    """Bytes the 2D engines would fetch at a VRAM address (zeros where no bank is mapped)."""
    out = bytearray(n)
    for a, s, i in vram_mapped:
        lo, hi = max(a, addr), min(a + s, addr + n)
        if lo < hi:
            out[lo - addr:hi - addr] = bank_map[i][lo - a:hi - a]
    return bytes(out)


def ext_palette(kind, eng):
    """Extended palettes live in banks E/F/G (main) and H/I (sub); returns bytes or None."""
    cfg = [(i, vramcnt[i] & 7, (vramcnt[i] >> 3) & 3) for i in range(9) if vramcnt[i] & 0x80]
    if kind == "bg" and eng == 0:
        buf = bytearray(0x8000)
        found = False
        for i, mst, ofs in cfg:
            if i == 4 and mst == 4:
                buf[0:0x8000] = bank_map[4][0:0x8000]
                found = True
            elif i in (5, 6) and mst == 4:
                o = (ofs & 1) * 0x4000
                buf[o:o + 0x4000] = bank_map[i][0:0x4000]
                found = True
        return bytes(buf) if found else None
    if kind == "obj" and eng == 0:
        for i, mst, ofs in cfg:
            if i in (5, 6) and mst == 5:
                return bytes(bank_map[i][0:0x2000])
        return None
    if kind == "bg" and eng == 1:
        for i, mst, ofs in cfg:
            if i == 7 and mst == 2:
                return bytes(bank_map[7][0:0x8000])
        return None
    for i, mst, ofs in cfg:                               # sub OBJ ext palette: bank I, MST 3
        if i == 8 and mst == 3:
            return bytes(bank_map[8][0:0x2000])
    return None


class HW:
    """Adapter that gives compose.py a view of the simulated hardware."""
    io16 = staticmethod(lambda off: struct.unpack("<H", mu.mem_read(0x04000000 + off, 2))[0])
    io32 = staticmethod(lambda off: struct.unpack("<I", mu.mem_read(0x04000000 + off, 4))[0])
    pal = staticmethod(lambda off, n: bytes(mu.mem_read(0x05000000 + off, n)))
    oam = staticmethod(lambda off, n: bytes(mu.mem_read(0x07000000 + off, n)))
    vram = staticmethod(vram_read)
    ext_bg = staticmethod(lambda eng: ext_palette("bg", eng))
    ext_obj = staticmethod(lambda eng: ext_palette("obj", eng))
    gx3d = staticmethod(lambda: gx3d_layer())


def tex_images():
    """Texture image (banks A-D in texture mode, 128 KB slots) and texture palette (banks E-G) as flat buffers."""
    tex, pal = bytearray(0x80000), bytearray(0x20000)
    for i in range(4):
        c = vramcnt[i]
        if c & 0x80 and (c & 7) == 3:
            slot = (c >> 3) & 3
            tex[slot * 0x20000:(slot + 1) * 0x20000] = bank_map[i][:]
    for i in (4, 5, 6):
        c = vramcnt[i]
        if c & 0x80 and (c & 7) == 3:
            if i == 4:
                pal[0:0x10000] = bank_map[4][:0x10000]
            else:
                slot = {0: 0, 1: 1, 2: 4, 3: 5}[(c >> 3) & 3]
                pal[slot * 0x4000:(slot + 1) * 0x4000] = bank_map[i][:0x4000]
    return tex, pal


def gx3d_layer():
    f = GXE.last_frame
    if f is None:
        return None
    tex, pal = tex_images()
    cc = struct.unpack("<I", mu.mem_read(0x04000350, 4))[0]
    r, g, b = gxmod.bgr555(cc & 0x7FFF)
    clear = (r * 255 // 31, g * 255 // 31, b * 255 // 31, 255 if (cc >> 16) & 31 else 0)
    st = {}
    out = gxmod.render_frame(f, tex, pal, clear=clear, cache={}, stats=st)
    if os.environ.get("CTW_GXDBG"):
        polys = f["polys"]
        print(f"   [gx] clear={clear} viewport={f['viewport']} stats={st} cmds={dict(sorted(GXE.stats.items()))}")
        for tri, (attr, tp, pb) in polys[:3]:
            print(f"      poly attr={attr:#x} tex={tp:#x} pltt={pb:#x} clip={[tuple(round(float(x), 2) for x in v[0]) for v in tri]}")
    return out


REC = os.environ.get("CTW_REC", "")        # "out.bin@from,count,step": record 3D frames for the 3DS viewer
REC_FRAMES = []                             # list of (verts, state_of, states, viewport, clear)
REC_TEX = {}                                # (tex_param, pltt) -> (w, h, swizzled bytes)
if REC:
    _rp, _rs = REC.split("@")
    REC_PATH = _rp
    REC_FROM, REC_COUNT, REC_STEP = [int(x) for x in _rs.split(",")]


def pica_swizzle(rgba):
    """(h, w, 4) uint8 RGBA -> PICA200 RGBA8 byte order (A,B,G,R), 8x8 Morton tiles, rows from the bottom"""
    import numpy as np
    h, w = rgba.shape[:2]
    y, x = np.mgrid[0:h, 0:w]
    ty = h - 1 - y
    idx = (ty // 8) * w * 8 + (x // 8) * 64 + ((x & 1) | ((ty & 1) << 1) | ((x & 2) << 1) | ((ty & 2) << 2) |
                                                ((x & 4) << 2) | ((ty & 4) << 3))
    out = np.zeros((h * w, 4), dtype=np.uint8)
    out[idx.reshape(-1)] = np.stack([rgba[..., 3], rgba[..., 2], rgba[..., 1], rgba[..., 0]], axis=-1).reshape(-1, 4)
    return out.tobytes()


def rec_capture():
    import numpy as np
    f = GXE.last_frame
    if f is None:
        return
    tex, pal = tex_images()
    states, sidx = [], {}
    verts = []
    state_of = []
    for tri, (attr, tp, pb) in f["polys"]:
        if ((attr >> 16) & 31) == 0:                         # wireframe polygons are not drawn
            continue
        if all(v[0][3] > 1e-6 for v in tri):                 # face culling like gx.render_frame (CCW in NDC = front)
            p = [(v[0][0] / v[0][3], v[0][1] / v[0][3]) for v in tri]
            area = (p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1])
            if area == 0 or (area > 0 and not attr & 0x80) or (area < 0 and not attr & 0x40):
                continue
        key = (attr, tp, pb)
        if key not in sidx:
            sidx[key] = len(states)
            states.append(key)
            if (tp >> 26) & 7 and (tp, pb) not in REC_TEX:
                img = gxmod.decode_texture(tex, pal, tp, pb)
                REC_TEX[(tp, pb)] = (img.shape[1], img.shape[0], pica_swizzle(img))
        state_of.append(sidx[key])
        a = ((attr >> 16) & 31) / 31.0
        tw, th = 8 << ((tp >> 20) & 7), 8 << ((tp >> 23) & 7)
        for clip, col, tc in tri:
            verts.append([clip[0], clip[1], clip[2], clip[3], col[0] / 31.0, col[1] / 31.0, col[2] / 31.0, a,
                          tc[0] / tw, tc[1] / th])
    cc = struct.unpack("<I", mu.mem_read(0x04000350, 4))[0]
    r, g, b = gxmod.bgr555(cc & 0x7FFF)
    clear = (r * 255 // 31) | ((g * 255 // 31) << 8) | ((b * 255 // 31) << 16) | ((255 if (cc >> 16) & 31 else 0) << 24)
    REC_FRAMES.append((np.array(verts, dtype=np.float32).reshape(-1, 10), state_of, states, f["viewport"], clear))
    print(f"   [rec] frame {frames}: {len(state_of)} tris, {len(states)} states, {len(REC_TEX)} textures so far")


def rec_write():
    import numpy as np
    keys = sorted(REC_TEX)
    out = bytearray()
    hdr = 16 + 20 * len(keys) + 4 * len(REC_FRAMES)
    blobs, frame_blobs = [], []
    off = hdr
    # frames first
    for verts, state_of, states, vp, clear in REC_FRAMES:
        b = struct.pack("<II4iI", len(state_of), len(states), *vp, clear)
        b += verts.astype("<f4").tobytes()
        so = np.array(state_of, dtype="<u2").tobytes()
        b += so + b"\0" * ((-len(so)) % 4)
        for s in states:
            b += struct.pack("<III", *s)
        frame_blobs.append((off, b))
        off += len(b)
    tex_off = []
    for k in keys:
        w, h, data = REC_TEX[k]
        tex_off.append((off, len(data)))
        blobs.append(data)
        off += len(data)
    out += struct.pack("<4sIII", b"CTW3", 1, len(REC_FRAMES), len(keys))
    for k, (to, ts) in zip(keys, tex_off):
        w, h, _ = REC_TEX[k]
        out += struct.pack("<IIHHII", k[0], k[1], w, h, to, ts)
    for fo, _ in frame_blobs:
        out += struct.pack("<I", fo)
    assert len(out) == hdr, (len(out), hdr)
    for _, b in frame_blobs:
        out += b
    for b in blobs:
        out += b
    open(REC_PATH, "wb").write(out)
    print(f"[rec] wrote {REC_PATH}: {len(REC_FRAMES)} frames, {len(keys)} textures, {len(out):,} bytes")


def dump_frame(path):
    import compose
    top, bot, info = compose.render_screens(HW)
    compose.save_png(path, top, bot)
    return info


def vramcnt_write(off, size, value):
    """VRAMCNT_A..G = 0x240..0x246, WRAMCNT = 0x247 (not a bank), VRAMCNT_H/I = 0x248/0x249."""
    before = list(vramcnt)
    for k in range(size):
        o = off + k
        idx = o - 0x240 if o <= 0x246 else (o - 0x241 if o in (0x248, 0x249) else None)
        if idx is not None:
            vramcnt[idx] = (value >> (8 * k)) & 0xFF
    return vramcnt != before
mu.mem_map(0xFFFF0000, 0x1000)       # BIOS area for HLE return stubs
for a, d in segs:
    mu.mem_write(a, d)
# DS cartridge header copy the SDK expects near the top of main RAM (0x027FFE00)
mu.mem_write(0x027FFE00, rom[:0x200])
# A few BIOS-provided values
mu.mem_write(0x027FFC00, rom[:0x20])

# --- statistics ------------------------------------------------------------------
io_reads = collections.Counter()
io_writes = collections.Counter()
io_last_write = {}
swi_calls = collections.Counter()
first_hits = []
seen_funcs = set()
state = {"insn": 0, "ime": 0, "ie": 0, "if": 0, "dispstat": 0, "vcount": 0,
         "irq_ctx": None, "stop": None, "ipc_sync_out": 0}

IRQ_RET = 0xFFFF0100

REGNAMES = {
    0x000: "DISPCNT_A", 0x004: "DISPSTAT", 0x006: "VCOUNT", 0x008: "BG0CNT", 0x0B0: "DMA0SAD",
    0x100: "TM0CNT_L", 0x130: "KEYINPUT", 0x180: "IPCSYNC", 0x184: "IPCFIFOCNT", 0x188: "IPCFIFOSEND",
    0x1A0: "AUXSPICNT", 0x1A4: "ROMCTRL", 0x204: "EXMEMCNT", 0x208: "IME", 0x210: "IE", 0x214: "IF",
    0x240: "VRAMCNT_A", 0x280: "DIVCNT", 0x290: "DIV_NUMER", 0x298: "DIV_DENOM", 0x2B0: "SQRTCNT",
    0x300: "POSTFLG", 0x304: "POWCNT1", 0x400: "GXFIFO", 0x600: "GXSTAT", 0x1000: "DISPCNT_B",
}


def regname(off):
    best = max((k for k in REGNAMES if k <= off), default=None)
    return f"{REGNAMES[best]}+{off - best:#x}" if best is not None and off - best < 0x10 else f"{off:#x}"


IOSITES = bool(os.environ.get("CTW_IOSITES"))
ios_w = collections.Counter()        # (category, pc) of stores with side effects on the real hardware
ios_r = collections.Counter()
ios_mode = {}                        # pc -> 1 if the accessing instruction was Thumb
IO_CATS = [(0x0B0, 0x0E0, "dma"), (0x240, 0x24A, "vramcnt"), (0x280, 0x2C0, "divsqrt"), (0x400, 0x600, "gx"),
           (0x208, 0x220, "irq"), (0x100, 0x110, "timer"), (0x180, 0x1A0, "ipc"), (0x1A0, 0x1C0, "card"),
           (0x004, 0x008, "dispstat/vcount"), (0x130, 0x138, "keys"), (0x600, 0x604, "gxstat"),
           (0x04000300 - 0x04000000, 0x308, "power/postflg")]


def io_cat(off):
    for lo, hi, name in IO_CATS:
        if lo <= off < hi:
            return name
    return None


def io_read(uc, access, address, size, value, user):
    off = address - 0x04000000
    io_reads[off & ~3] += 1
    if IOSITES and address < 0x04100000:
        c = io_cat(off)
        if c:
            _pc = uc.reg_read(UC_ARM_REG_PC)
            ios_r[(c, _pc)] += 1
            ios_mode[_pc] = (uc.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
    v = None
    if dma_clear and 0x0B0 <= off < 0x0E0:
        clear_finished_dma()
    if address >= 0x04100000:
        v = 0
    elif off == 0x004:
        v = state["dispstat"]
    elif off == 0x006:
        state["insn"] += 400                          # a polling loop must see time pass without the block hook
        v = (state["insn"] // 4300) % 263            # ~60 Hz: 263 lines per frame
    elif off == 0x130:
        v = 0x03FF                                    # no keys pressed
        if PRESS and frames_now() > PRESS and (frames_now() // 15) % 2 == 0:
            v &= ~0x0009                              # test input: A + Start pulsed (bit set = released)
    elif off == 0x180:
        v = 0x0000                                    # ARM7 sync value (handshake placeholder)
    elif off == 0x184:
        v = 0x0101                                    # send FIFO empty, receive FIFO empty
    elif off == 0x208:
        v = state["ime"]
    elif off == 0x210:
        v = state["ie"]
    elif off == 0x214:
        v = state["if"]
    elif off == 0x600:
        v = 0x06000000                                # GXSTAT: command FIFO empty and less than half full
    if v is not None:
        uc.mem_write(address, struct.pack("<I", v)[:max(size, 1)] if size <= 4 else struct.pack("<I", v))


gx_sites = collections.Counter()
import gx as gxmod
GXE = gxmod.GX()                                    # geometry-engine interpreter fed by FIFO/port writes and DMA
GXLOG_PATH = os.environ.get("CTW_GXLOG", "")        # record every GX word: (kind/offset, value) pairs, for A/B comparisons
GXLOG = open(GXLOG_PATH, "wb") if GXLOG_PATH else None


class _GxFeed:
    def fifo(self, w):
        if GXLOG:
            GXLOG.write(struct.pack("<II", 0xFFFF, w & 0xFFFFFFFF))
        GXE.fifo(w)

    def port(self, off, w):
        if GXLOG:
            GXLOG.write(struct.pack("<II", off, w & 0xFFFFFFFF))
        GXE.port(off, w)


GXF = _GxFeed()


def io_write(uc, access, address, size, value, user):
    off = address - 0x04000000
    io_writes[off & ~3] += 1
    io_last_write[off & ~3] = value
    if IOSITES and address < 0x04100000:
        c = io_cat(off)
        if c:
            _pc = uc.reg_read(UC_ARM_REG_PC)
            ios_w[(c, _pc)] += 1
            ios_mode[_pc] = (uc.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
    if 0x400 <= off < 0x440:
        GXF.fifo(value)
    elif 0x440 <= off < 0x600:
        GXF.port(off, value)
    if off == 0x208:
        state["ime"] = value & 1
    elif off == 0x210:
        state["ie"] = value
    elif off == 0x214:
        state["if"] &= ~value
    elif off == 0x004:
        state["dispstat"] = (state["dispstat"] & 7) | (value & 0xFFF8)
    elif 0x280 <= off < 0x2C0:                         # hardware divider / square root: any access width
        base = off & ~3
        if size >= 4:
            for k in range(size // 4):
                div_sqrt_update(base + 4 * k, (value >> (32 * k)) & 0xFFFFFFFF)
        else:
            sh = (off & 3) * 8
            mask = ((1 << (8 * size)) - 1) << sh
            div_sqrt_update(base, (divsh.get(base, 0) & ~mask) | ((value << sh) & mask))
    elif 0x0B0 <= off < 0x0E0:
        dma_io_write(off, size, value)
    elif 0x240 <= off < 0x24A:
        if vramcnt_write(off, size, value):  # the memory map is rebuilt right after this slice stops
            state["vram_dirty"] = True
            uc.emu_stop()


if not RTMODE:
    mu.hook_add(UC_HOOK_MEM_READ, io_read, begin=0x04000000, end=0x04100FFF)
    mu.hook_add(UC_HOOK_MEM_WRITE, io_write, begin=0x04000000, end=0x04100FFF)


import os
TRACE = collections.deque(maxlen=48)
if os.environ.get("CTW_TRACE"):
    def _trace(uc, address, size, user):
        TRACE.append((address, size, uc.reg_read(UC_ARM_REG_CPSR) & 0x20 != 0))
    mu.hook_add(UC_HOOK_CODE, _trace)


def dump_trace():
    if not TRACE:
        return
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB
    print("   last instructions:")
    for a, sz, th in TRACE:
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB if th else CS_MODE_ARM)
        try:
            ins = next(cs.disasm(bytes(mu.mem_read(a, sz)), a))
            txt = f"{ins.mnemonic} {ins.op_str}"
        except StopIteration:
            txt = "?"
        print(f"      {a:#x} {'T' if th else 'A'} {txt}")


def unmapped(uc, access, address, size, value, user):
    kinds = {UC_MEM_READ_UNMAPPED: "READ", UC_MEM_WRITE_UNMAPPED: "WRITE", UC_MEM_FETCH_UNMAPPED: "FETCH"}
    pc = uc.reg_read(UC_ARM_REG_PC)
    print(f"!! unmapped {kinds.get(access, access)} {address:#010x} size {size} at pc={pc:#x} ({sym(pc)}) lr={uc.reg_read(UC_ARM_REG_LR):#x}")
    regs = " ".join(f"r{i}={uc.reg_read(UC_ARM_REG_R0 + i):#x}" for i in range(13))
    print("   ", regs, f"sp={uc.reg_read(UC_ARM_REG_SP):#x}")
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB
        thumb = bool(uc.reg_read(UC_ARM_REG_CPSR) & 0x20)
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB if thumb else CS_MODE_ARM)
        for i in cs.disasm(bytes(uc.mem_read(pc - (8 if not thumb else 4), 24)), pc - (8 if not thumb else 4)):
            print(f"      {'>' if i.address == pc else ' '} {i.address:#x}: {i.mnemonic} {i.op_str}")
    except Exception as exc:  # diagnostics only
        print("   (no disassembly:", exc, ")")
    dump_trace()
    if RTMODE:
        rt_dump_ring()
    state["stop"] = "unmapped"
    return False


mu.hook_add(UC_HOOK_MEM_UNMAPPED, unmapped)


func_insn = collections.Counter()
GX_FUNCS = ("immsprite3d::", "cLight::Render", "cPedSprite::Render", "cBulletTraces::Render", "cBaseCam::Set",
            "cRenderer::", "GX_SendFifo", "GXi_Nop", "G3X_", "G3_")


def clear_finished_dma():
    if dma_clear:
        for a in dma_clear:
            mu.mem_write(a, struct.pack("<I", struct.unpack("<I", bytes(mu.mem_read(a, 4)))[0] & 0x7FFFFFFF))
        dma_clear.clear()


def block(uc, address, size, user):
    state["insn"] += max(1, size // 3)
    if state["insn"] > 150_000_000:                      # measure steady-state activity only
        func_insn[sym(address).split("+")[0]] += max(1, size // 3)
    clear_finished_dma()
    if address in names and address not in seen_funcs:
        seen_funcs.add(address)
        first_hits.append((state["insn"], address))


# --- HLE of SDK functions, installed by symbol name -------------------------------
HLE_CALLS = collections.Counter()
HLE = {}


def hle(*fnames):
    def deco(fn):
        for n in fnames:
            HLE[n] = fn
        return fn
    return deco


def hle_return(uc, value=None):
    if value is not None:
        uc.reg_write(UC_ARM_REG_R0, value & 0xFFFFFFFF)
    lr = uc.reg_read(UC_ARM_REG_LR)
    cpsr = uc.reg_read(UC_ARM_REG_CPSR)
    uc.reg_write(UC_ARM_REG_CPSR, (cpsr & ~0x20) | (0x20 if lr & 1 else 0))
    uc.reg_write(UC_ARM_REG_PC, lr & ~1)
    state["resume"] = lr
    state["resume_set"] = True
    uc.emu_stop()


NO_RETURN = object()         # an HLE function that has already redirected execution itself


def hle_jump(uc, pc, regs=None, flags=None):
    """Continue the guest at pc (bit0 = Thumb) with optional full register set (r0..r12, sp, lr)."""
    if regs is not None:
        for i in range(13):
            uc.reg_write(UC_ARM_REG_R0 + i, regs[i])
        uc.reg_write(UC_ARM_REG_SP, regs[13])
        uc.reg_write(UC_ARM_REG_LR, regs[14])
    cpsr = 0x10 | (flags if flags is not None else uc.reg_read(UC_ARM_REG_CPSR) & 0xF0000000)
    if pc & 1:
        cpsr |= 0x20
    uc.reg_write(UC_ARM_REG_CPSR, cpsr)
    uc.reg_write(UC_ARM_REG_PC, pc & ~1)
    state["resume"] = pc
    state["resume_set"] = True
    state["at_hle"] = True
    uc.emu_stop()


def hle_hook(uc, address, size, user):
    fn = user
    HLE_CALLS[names[address]] += 1
    args = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
    ret = fn(uc, *args)
    if ret is NO_RETURN:
        return
    hle_return(uc, ret)
    state["at_hle"] = True


HLE_ADDR = {}                # BIOS call stubs live in the (encrypted, absent) secure area: hook by address


def hle_addr(*addrs):
    def deco(fn):
        for a in addrs:
            HLE_ADDR[a] = fn
        return fn
    return deco


def hle_addr_hook(uc, address, size, user):
    HLE_CALLS[f"bios@{address:#x}"] += 1
    ret = user(uc, *[uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)])
    if ret is NO_RETURN:
        return
    hle_return(uc, ret)
    state["at_hle"] = True


@hle_addr(0x0200030E)                      # SVC_WaitByLoop(count): a short delay
def _wait_by_loop(uc, *a):
    return None


# --- the OS layer: everything that needs privileged CPU modes is replaced ----------------------
# Virtual CPSR I bit (0x80 = IRQs masked).  The guest runs in USER mode, exactly as on the 3DS.
state["vI"] = 0


@hle("OS_DisableInterrupts")
def _os_dis(uc, *a):
    old = state["vI"]
    state["vI"] = 0x80
    return old


@hle("OS_EnableInterrupts")
def _os_en(uc, *a):
    old = state["vI"]
    state["vI"] = 0
    return old


@hle("OS_RestoreInterrupts")
def _os_rest(uc, arg, *a):
    old = state["vI"]
    state["vI"] = arg & 0x80
    return old


@hle("OS_DisableInterrupts_IrqAndFiq")
def _os_dis2(uc, *a):
    old = state["vI"]
    state["vI"] = 0x80
    return old


@hle("OS_RestoreInterrupts_IrqAndFiq")
def _os_rest2(uc, arg, *a):
    old = state["vI"]
    state["vI"] = arg & 0x80
    return old


@hle("DC_InvalidateAll", "DC_StoreAll", "DC_FlushAll", "DC_InvalidateRange", "DC_StoreRange", "DC_FlushRange",
     "DC_WaitWriteBufferEmpty", "IC_InvalidateAll", "IC_InvalidateRange", "OS_EnableProtectionUnit",
     "OS_DisableProtectionUnit", "OS_SetDPermissionsForProtection*", "OS_SetProtectionRegion1",
     "OS_SetProtectionRegion2", "MI_WaitDma", "MI_StopDma")
def _cache_nop(uc, *a):
    return 0


@hle("OS_Halt")
def _os_halt(uc, *a):
    state["halt"] = True                    # wait for the next interrupt (time jumps to the next VBlank)
    return 0


# OSContext: +0 cpsr, +4..+0x34 r0..r12, +0x38 sp, +0x3C lr, +0x40 pc+4
def ctx_store(uc, base, regs, resume, flags, virq):
    uc.mem_write(base, struct.pack("<I", (flags & 0xF0000000) | 0x1F | virq))
    uc.mem_write(base + 4, struct.pack("<13I", *regs[:13]))
    uc.mem_write(base + 0x38, struct.pack("<III", regs[13], regs[14], (resume + 4) & 0xFFFFFFFF))


def ctx_load(base):
    cpsr = u32(base)
    regs = list(struct.unpack("<15I", bytes(mu.mem_read(base + 4, 60))))
    resume = (u32(base + 0x40) - 4) & 0xFFFFFFFF
    return regs, resume, cpsr


@hle("OS_SaveContext")
def _os_save_ctx(uc, base, *a):
    regs = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(13)] + [uc.reg_read(UC_ARM_REG_SP), uc.reg_read(UC_ARM_REG_LR)]
    regs[0] = 1                              # the saved copy returns 1 when resumed
    ctx_store(uc, base, regs, uc.reg_read(UC_ARM_REG_LR), uc.reg_read(UC_ARM_REG_CPSR), state["vI"])
    return 0


@hle("OS_LoadContext")
def _os_load_ctx(uc, base, *a):
    regs, resume, cpsr = ctx_load(base)
    state["vI"] = cpsr & 0x80
    hle_jump(uc, resume, regs, cpsr & 0xF0000000)
    return NO_RETURN


OSI_IRQQ, OSI_THREADINFO = 0x027E0A14, 0x021F94E4       # literals of the original IRQ epilogue


@hle_addr(0x01FFF8C0)                                   # OS_IrqHandler_ThreadSwitch: IRQ epilogue, rescheduling
def _irq_thread_switch(uc, *a):
    # 1. wake threads that waited for this interrupt (OS_WaitIrq list)
    q = u32(OSI_IRQQ)
    if q:
        while q:
            w32(q + 0x64, 1)
            w32(q + 0x78, 0)
            w32(q + 0x7C, 0)
            nxt = u32(q + 0x80)
            w32(q + 0x80, 0)
            q = nxt
        w32(OSI_IRQQ, 0)
        w32(OSI_IRQQ + 4, 0)
        w16(OSI_THREADINFO, 1)                           # reschedule flag
    sp = uc.reg_read(UC_ARM_REG_SP)
    ret = u32(sp)                                        # the 'pop {pc}' of OS_IrqHandler
    uc.reg_write(UC_ARM_REG_SP, sp + 4)
    if u16(OSI_THREADINFO) != 0:
        w16(OSI_THREADINFO, 0)
        t = u32(OSI_THREADINFO + 8)
        while t and u16(t + 0x64) != 1:
            t = u32(t + 0x68)
        cur = u32(OSI_THREADINFO + 4)
        if t and t != cur:
            cb = u32(OSI_THREADINFO + 0xC)
            if cb:
                pending_calls.append((cb, (cur, t)))     # OS_SetSwitchThreadCallback
            w32(OSI_THREADINFO + 4, t)
            c = state["irq_ctx"]                         # the interrupted thread's registers
            ctx_store(uc, cur, c[:15], c[15], c[16], c[17])
            regs, resume, cpsr = ctx_load(t)
            state["irq_ctx"] = regs[:13] + [regs[13], regs[14], resume, 0x10 | (0x20 if resume & 1 else 0), cpsr & 0x80]
            state["switches"] += 1
    uc.reg_write(UC_ARM_REG_PC, ret & ~1)
    state["resume"] = ret
    state["resume_set"] = True
    uc.emu_stop()
    return NO_RETURN


def install_hle():
    for a, fn in HLE_ADDR.items():
        mu.hook_add(UC_HOOK_CODE, hle_addr_hook, user_data=fn, begin=a, end=a)
    by_name = collections.defaultdict(list)
    for a, n in names.items():
        by_name[n].append(a)
    missing = [n for n in HLE if n not in by_name and not n.endswith("*")]
    if missing:
        print("HLE names not found:", missing)
    for n, fn in HLE.items():
        if n.endswith("*"):                      # prefix wildcard: every function starting with the text
            targets = [a for nm, addrs in by_name.items() if nm.startswith(n[:-1]) for a in addrs]
            targets = [a for a in targets if not any(HLE.get(names[a]) for _ in (0,))]
        else:
            targets = by_name.get(n, [])
        for a in targets:
            if n.endswith("*") and names[a] in HLE:
                continue                         # an exact entry wins over a wildcard
            mu.hook_add(UC_HOOK_CODE, hle_hook, user_data=fn, begin=a, end=a)


@hle("PXI_Init", "PXI_InitFifo", "PXI_SetFifoRecvCallback", "PXI_SetFifoRecvCallbackLocked")
def _pxi_init(uc, *a):
    return 0


@hle("PXI_IsCallbackReady")
def _pxi_ready(uc, *a):
    return 1


@hle("GXi_NopClearFifo128_")
def _gx_nop_clear(uc, *a):
    return 0                    # only pushes NOP words into the FIFO


SND_MGR = 0x021F9860           # main-CPU sound command manager (+4 processed tag, +0x20 flushed-command counter)


@hle("SNDi_GetFinishedCommandTag")
def _snd_finished(uc, *a):
    """The ARM7 sound engine is absent: pretend it finishes every command the moment it is flushed."""
    return (u32(SND_MGR + 4) + u32(SND_MGR + 0x1C)) & 0xFFFFFFFF      # processed + still in flight


@hle("CTRDG_Init", "CTRDG_Enable", "CTRDG_IsExisting", "CTRDG_IsOptionCartridge", "CTRDGi_InitCommon",
     "CTRDG_TerminateForPulledOut")
def _ctrdg(uc, *a):
    return 0          # no GBA cartridge in slot 2


# --- DMA: the game sets a transfer with (dmaNo, src, dst, ctrl); we perform it at once --------
dma_stats = collections.Counter()
gx_dma_words = []            # geometry FIFO display-list words delivered by DMA (timing 7)


def dma_run(n, src, dst, ctrl):
    if not ctrl & 0x80000000:
        return
    count = ctrl & 0x1FFFFF
    if count == 0:
        count = 0x200000
    wide = bool(ctrl & (1 << 26))
    unit = 4 if wide else 2
    dmode = (ctrl >> 21) & 3
    smode = (ctrl >> 23) & 3
    timing = (ctrl >> 27) & 7
    dma_stats[(n, timing)] += 1
    if ctrl & (1 << 30):
        state["if"] |= 1 << (8 + n)           # DMA-complete interrupt, delivered at the next slice end
    if timing == 7 and 0x04000400 <= dst < 0x04000440:
        for w in struct.unpack(f"<{count}I", bytes(mu.mem_read(src, count * 4))):
            GXF.fifo(w)
        return
    if timing == 0 and 0x04000400 <= dst < 0x04000600:
        # an immediate DMA into the geometry engine (the game sends display lists this way): host writes into the
        # IO window are not seen by the memory hooks, so the words go to the GX engine here
        dma_stats[("gx-immediate", n)] += 1
        s, d = src, dst
        sstep = {0: unit, 1: -unit, 2: 0, 3: unit}[smode]
        dstep = {0: unit, 1: -unit, 2: 0, 3: unit}[dmode]
        for _ in range(count):
            w = struct.unpack("<I" if wide else "<H", bytes(mu.mem_read(s, unit)))[0]
            off = d - 0x04000000
            if off < 0x440:
                GXF.fifo(w)
            else:
                GXF.port(off & ~3, w)
            s += sstep
            d += dstep
        return
    if timing != 0:
        dma_stats[("deferred-ignored", timing)] += 1
        return
    total = count * unit
    if smode == 0 and dmode == 0:
        mu.mem_write(dst, bytes(mu.mem_read(src, total)))
    elif smode == 2 and dmode == 0:
        mu.mem_write(dst, bytes(mu.mem_read(src, unit)) * count)
    else:
        step = lambda m: {0: unit, 1: -unit, 2: 0, 3: unit}[m]
        s, d = src, dst
        for _ in range(count):
            mu.mem_write(d, bytes(mu.mem_read(s, unit)))
            s += step(smode)
            d += step(dmode)


dma_shadow = {}
dma_clear = []               # control registers whose enable bit must read back as 0 once the copy is done


def dma_io_write(off, size, value):
    """The game programs DMA by storing straight into the DMAxSAD/DAD/CNT registers."""
    n, reg = divmod(off - 0x0B0, 12)
    base = 0x0B0 + 12 * n
    if size == 4:
        dma_shadow[off] = value & 0xFFFFFFFF
    elif size == 2:
        old = dma_shadow.get(off & ~3, 0)
        sh = (off & 2) * 8
        dma_shadow[off & ~3] = (old & ~(0xFFFF << sh)) | ((value & 0xFFFF) << sh)
        off &= ~3
        reg = off - base
    if reg == 8 or (reg == 8 and size == 2):
        ctrl = dma_shadow.get(base + 8, 0)
        if ctrl & 0x80000000:
            try:
                dma_run(n, dma_shadow.get(base, 0), dma_shadow.get(base + 4, 0), ctrl)
            except UcError:
                dma_stats[("bad-address", n)] += 1
            dma_clear.append(0x04000000 + base + 8)


@hle("MIi_DmaSetParams", "MIi_DmaSetParams_wait", "MIi_DmaSetParams_wait_noInt")
def _dma_set(uc, n, src, dst, ctrl):
    dma_run(n, src, dst, ctrl)
    return None


# --- cartridge ROM reads (game data): FSi_ReadRomCallback(arc, dst, src, len) -> copy, finish synchronously ----
rom_reads = []


def flush_code_cache():
    """Code may have been written (overlays): on the 3DS this is an instruction-cache flush."""
    try:
        mu.ctl_flush_tb()
    except Exception:
        pass


@hle("FSi_ReadRomCallback")
def _fs_read_rom(uc, arc, dst, src, length):
    rom_reads.append((src, length))
    uc.mem_write(dst, rom[src:src + length].ljust(length, b"\xff"))
    if length >= 0x400:
        flush_code_cache()
    return 0


@hle("CARDi_ReadRom")
def _card_read_rom(uc, dma, src, dst, length):
    sp = uc.reg_read(UC_ARM_REG_SP)
    cb, arg, is_async = struct.unpack("<III", bytes(uc.mem_read(sp, 12)))
    rom_reads.append((src, length))
    uc.mem_write(dst, rom[src:src + length].ljust(length, b"\xff"))
    if length >= 0x400:
        flush_code_cache()
    if is_async or cb:
        print(f"   [ROM read async={is_async} cb={cb:#x} arg={arg:#x} ({sym(cb) if cb else ''})]")
    return 0


@hle("CARD_WaitRomAsync", "CARD_LockRom", "CARD_UnlockRom")
def _card_nop(uc, *a):
    return 0


import time as _time


@hle("RTC_Init", "PM_Init", "PM_SetBackLight", "PM_SetAmp", "PM_SetAmpGain", "PM_SetLCDPower",
     "TP_Init", "TP_SetCalibrateParam", "TP_WaitBusy",
     "TP_RequestAutoSamplingStart*", "TP_RequestAutoSamplingStopAsync", "TP_RequestSamplingAsync")
def _svc_ok(uc, *a):
    return 0


@hle("TP_GetUserInfo")
def _tp_userinfo(uc, out, *a):
    # TPCalibrateParam is derived by the game from raw/display corners; identity-like values are fine.
    uc.mem_write(out, struct.pack("<hhhh", 0, 0, 0x1000, 0x1000))   # TPCalibrateParam is 8 bytes
    return 1


@hle("TP_CheckError")
def _tp_err(uc, *a):
    return 0


touch_state = {"down": False, "x": 0, "y": 0}      # filled by the host (3DS touch screen / test script)


@hle("TP_WaitRawResult")
def _tp_raw(uc, out, *a):
    # TPData: x, y (u16), touch (u8), validity (u8): "no touch" unless the host reports a press
    t = touch_state
    uc.mem_write(out, struct.pack("<HHBBH", t["x"], t["y"], 1 if t["down"] else 0, 0, 0))
    return 0


@hle("TP_GetCalibratedPoint")
def _tp_cal(uc, disp, raw, *a):
    x, y, touch, validity = struct.unpack("<HHBB", bytes(uc.mem_read(raw, 6)))
    # display point: x, y (u16), touch (u16), validity (u16)
    uc.mem_write(disp, struct.pack("<HHHH", x, y, touch, validity))
    return 0


@hle("RTC_GetDate", "RTC_GetDateTime", "RTC_GetTime")
def _rtc_get(uc, a, b, *rest):
    # not exact per call, but the three share a (date*, time*) layout when both are requested
    t = _time.localtime()
    name = names[uc.reg_read(UC_ARM_REG_PC)]
    date = struct.pack("<IIII", t.tm_year - 2000, t.tm_mon, t.tm_mday, (t.tm_wday + 1) % 7)
    tm = struct.pack("<III", t.tm_hour, t.tm_min, t.tm_sec)
    if name == "RTC_GetDate":
        uc.mem_write(a, date)
    elif name == "RTC_GetTime":
        uc.mem_write(a, tm)
    else:
        uc.mem_write(a, date)
        uc.mem_write(b, tm)
    return 0


# --- save chip (CARD backup): kept in RAM here, a file on the 3DS ----------------------------
save = {"type": 0, "data": bytearray(b"\xff" * 0x80000)}


def _bk_size(t):
    return 1 << ((t >> 8) & 0xFF)


@hle("CARD_Init", "CARD_LockBackup", "CARD_UnlockBackup", "CARD_WaitBackupAsync", "CARD_GetResultCode")
def _card_ok(uc, *a):
    return 0


@hle("CARD_TryWaitBackupAsync")
def _card_try(uc, *a):
    return 1


@hle("CARD_IdentifyBackup")
def _card_ident(uc, t, *a):
    save["type"] = t
    print(f"   [CARD_IdentifyBackup type={t:#x} size={_bk_size(t):#x}]")
    return 1


@hle("CARD_GetCurrentBackupType")
def _card_type(uc, *a):
    return save["type"]


@hle("CARD_GetBackupTotalSize")
def _card_total(uc, *a):
    return _bk_size(save["type"])


@hle("CARD_GetBackupSectorSize")
def _card_sector(uc, *a):
    return 0x10000 if (save["type"] & 0xFF) == 2 else 0x100


@hle("CARD_GetBackupPageSize")
def _card_page(uc, *a):
    return 0x100


@hle("CARDi_RequestStreamCommand")
def _card_stream(uc, a0, a1, length, cb):
    sp = uc.reg_read(UC_ARM_REG_SP)
    arg, is_async, req_type, req_mode = struct.unpack("<IIII", bytes(uc.mem_read(sp, 16)))
    if req_type == 6:                      # read: (backup offset, RAM dst)
        uc.mem_write(a1, bytes(save["data"][a0:a0 + length]))
    elif req_type in (7, 8):               # write/program: (RAM src, backup offset)
        save["data"][a1:a1 + length] = bytes(uc.mem_read(a0, length))
    else:
        print(f"   [CARD stream request type {req_type} mode {req_mode:#x} not handled]")
    print(f"   [CARD backup req {req_type} off/ram {a0:#x},{a1:#x} len {length:#x} async={is_async} cb={cb:#x}]")
    if is_async and cb:
        pending_calls.append((cb, (arg,)))
    return 1


# --- peripherals this port does not provide: microphone, wireless -----------------------------
@hle("MIC_*", "MicStartAutoSampling", "MicStopAutoSampling", "WM_*", "WMi_*")
def _periph_off(uc, *a):
    return 0


# --- online (WFC) layer: not available on this port, make it inert -----------------------------
@hle("DWC_Init", "DWC_BM_Init", "DWCi_BACKUPlInit")
def _dwc_off(uc, *a):
    return 0


@hle("OS_GetDTCMAddress")
def _dtcm(uc, *a):
    return 0x027E0000


@hle("OS_GetITCMAddress")
def _itcm(uc, *a):
    return 0x01FF8000


# --- hardware divider / square-root registers, evaluated when the game writes them ------------
divsh = {}


def div_sqrt_update(off, value):
    divsh[off & ~3] = value
    s64 = lambda x: x - (1 << 64) if x & (1 << 63) else x
    g = lambda o: divsh.get(o, 0)
    if 0x280 <= off < 0x2A0:
        mode = g(0x280) & 3
        num = s64(g(0x290) | (g(0x294) << 32))
        den = s64(g(0x298) | (g(0x29C) << 32))
        if mode == 0:
            num = ((num & 0xFFFFFFFF) ^ 0x80000000) - 0x80000000
            den = ((den & 0xFFFFFFFF) ^ 0x80000000) - 0x80000000
        if den == 0:
            q = -1 if num >= 0 else 1
            r = num
            if mode == 0:
                q = q & 0xFFFFFFFF
        else:
            q = abs(num) // abs(den)
            if (num < 0) != (den < 0):
                q = -q
            r = num - q * den
        mu.mem_write(0x040002A0, struct.pack("<QQ", q & (2**64 - 1), r & (2**64 - 1)))
    if 0x2B0 <= off < 0x2C0:
        import math
        mode = g(0x2B0) & 1
        p = g(0x2B8) | (g(0x2BC) << 32)
        if not mode:
            p &= 0xFFFFFFFF
        mu.mem_write(0x040002B4, struct.pack("<I", math.isqrt(p)))


PROFILE = bool(os.environ.get("CTW_PROFILE"))
if PROFILE:                                  # a Python callback per basic block is ~20x slower: opt-in only
    mu.hook_add(UC_HOOK_BLOCK, block)


def u32(a):
    return struct.unpack("<I", mu.mem_read(a, 4))[0]


def u16(a):
    return struct.unpack("<H", mu.mem_read(a, 2))[0]


def w16(a, v):
    mu.mem_write(a, struct.pack("<H", v & 0xFFFF))


def w32(a, v):
    mu.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))


state["switches"] = 0


def get_ctx():
    """Snapshot [r0..r12, sp, lr, resume_pc(+thumb bit), cpsr(user | flags | T), virtual I bit]."""
    regs = [mu.reg_read(UC_ARM_REG_R0 + i) for i in range(13)]
    resume = state["resume"]
    flags = mu.reg_read(UC_ARM_REG_CPSR) & 0xF0000000
    return regs + [mu.reg_read(UC_ARM_REG_SP), mu.reg_read(UC_ARM_REG_LR), resume,
                   0x10 | flags | (0x20 if resume & 1 else 0), state["vI"]]


def set_ctx(c):
    for i in range(13):
        mu.reg_write(UC_ARM_REG_R0 + i, c[i])
    mu.reg_write(UC_ARM_REG_SP, c[13])
    mu.reg_write(UC_ARM_REG_LR, c[14])
    mu.reg_write(UC_ARM_REG_CPSR, c[16])
    state["vI"] = c[17]
    return c[15]


def resume_pc():
    pc = mu.reg_read(UC_ARM_REG_PC)
    return pc | (1 if mu.reg_read(UC_ARM_REG_CPSR) & 0x20 else 0)


def ret_hook(uc, address, size, user):
    if address == IRQ_RET and state["irq_ctx"]:
        c = state["irq_ctx"]
        state["irq_ctx"] = None
        pc = set_ctx(c)
        mu.reg_write(UC_ARM_REG_PC, pc & ~1)
        state["resume"] = pc | (1 if c[16] & 0x20 else 0)
        state["resume_set"] = True
        state["at_hle"] = True
        mu.emu_stop()


mu.hook_add(UC_HOOK_CODE, ret_hook, begin=IRQ_RET, end=IRQ_RET)


pending_calls = []           # guest callbacks (fn, args) to run at the next safe point
IRQ_STACK_TOP = 0x027E3FC0   # the SDK's IRQ stack (top of DTCM)


def inject(fn, args=()):
    """Run guest function fn(*args) in 'interrupt context', then return to the interrupted context."""
    state["irq_ctx"] = get_ctx()
    state["vI"] = 0x80                                  # IRQs are masked while a handler runs
    mu.reg_write(UC_ARM_REG_SP, IRQ_STACK_TOP)
    mu.reg_write(UC_ARM_REG_LR, IRQ_RET)
    mu.reg_write(UC_ARM_REG_CPSR, 0x10 | (0x20 if fn & 1 else 0))
    for i in range(4):
        mu.reg_write(UC_ARM_REG_R0 + i, args[i] if i < len(args) else 0)
    state["resume"] = fn             # bit0 selects Thumb


def try_irq():
    """At a safe point (an HLE call): deliver a pending interrupt to the game's handler, else a callback."""
    if state["irq_ctx"] is not None or state["vI"]:
        return False
    if state["ime"] and (state["ie"] & state["if"]):
        handler = u32(0x027E3FFC)
        if handler:
            inject(handler, (0,))
            state["irqs"] += 1
            return True
    if pending_calls:
        fn, args = pending_calls.pop(0)
        inject(fn, args)
        return True
    return False


state["irqs"] = 0


def swi(uc, intno, user):
    pc = uc.reg_read(UC_ARM_REG_PC)
    cpsr = uc.reg_read(UC_ARM_REG_CPSR)
    if RTMODE and not cpsr & 0x20:
        _imm = u32(pc - 4) & 0xFFFFFF
        if (_imm >> 16) == 0xFE:                           # host call from the C runtime
            rt_hostcall(_imm & 0xFFFF)
            return
    if cpsr & 0x20:
        num = struct.unpack("<B", uc.mem_read(pc - 2, 1))[0]
    else:
        num = u32(pc - 4) & 0xFFFFFF
        num = (num >> 16) & 0xFF
    swi_calls[(num, sym(uc.reg_read(UC_ARM_REG_LR)))] += 1
    r0, r1, r2 = (uc.reg_read(UC_ARM_REG_R0 + i) for i in range(3))
    s32 = lambda x: x - (1 << 32) if x & 0x80000000 else x
    if num in (4, 5):                    # IntrWait / VBlankIntrWait
        state["vwait"] = True
        uc.emu_stop()
    elif num == 6:                       # Halt
        state["vwait"] = True
        uc.emu_stop()
    elif num == 9:                       # Div
        a, b = s32(r0), s32(r1)
        q = int(a / b) if b else 0
        rem = a - q * b if b else a
        uc.reg_write(UC_ARM_REG_R0, q & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_R1, rem & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_R3, abs(q) & 0xFFFFFFFF)
    elif num == 0x0D:                    # Sqrt
        import math
        uc.reg_write(UC_ARM_REG_R0, math.isqrt(r0))
    elif num == 0x0B:                    # CpuSet
        n = r2 & 0xFFFFF
        wide = bool(r2 & (1 << 26))
        fill = bool(r2 & (1 << 24))
        step = 4 if wide else 2
        if fill:
            v = bytes(uc.mem_read(r0, step))
            uc.mem_write(r1, v * n)
        else:
            uc.mem_write(r1, bytes(uc.mem_read(r0, n * step)))
    elif num == 0x0C:                    # CpuFastSet
        n = (r2 & 0xFFFFF + 7) & ~7
        n = ((r2 & 0xFFFFF) + 7) & ~7
        if r2 & (1 << 24):
            uc.mem_write(r1, bytes(uc.mem_read(r0, 4)) * n)
        else:
            uc.mem_write(r1, bytes(uc.mem_read(r0, n * 4)))
    else:
        print(f"!! unhandled SWI {num:#x} at {sym(pc)} caller={sym(uc.reg_read(UC_ARM_REG_LR))}")
        state["stop"] = f"swi {num:#x}"
        uc.emu_stop()


mu.hook_add(UC_HOOK_INTR, swi)

# --- run -------------------------------------------------------------------------
# Start right after the C runtime's CP15 setup, autoload and BSS clearing (the ds9.bin image
# already contains their result): the code at 0x020008dc is the tail of _start.
if not RTMODE:
    install_hle()
RWATCH = os.environ.get("CTW_RWATCH", "")            # "0x2006fcc,12": report data reads of this range (code checksums)
if RWATCH:
    _ra, _rn = (int(x, 0) for x in RWATCH.split(","))
    _rseen = collections.Counter()

    def _rwatch(uc, access, address, size, value, user):
        pc = uc.reg_read(UC_ARM_REG_PC)
        _k = (pc, frames_now() // 50)
        _rseen[_k] += 1
        if _rseen[_k] <= 1:
            print(f"[rwatch] frame {frames_now()} read {address:#x} size {size} at pc={pc:#x} ({sym(pc)}) "
                  f"lr={uc.reg_read(UC_ARM_REG_LR):#x} ({sym(uc.reg_read(UC_ARM_REG_LR))})")
    mu.hook_add(UC_HOOK_MEM_READ, _rwatch, begin=_ra, end=_ra + _rn - 1)

WATCH = os.environ.get("CTW_WATCH", "")              # "0x22351e4:a2,a4" = on entry print halfwords at r0+offset
if WATCH:
    _wa, _wo = WATCH.split(":")
    _wa = int(_wa, 16)
    _woffs = [int(x, 16) for x in _wo.split(",")]
    _wn = [0]

    def _watch(uc, address, size, user):
        _wn[0] += 1
        if _wn[0] <= 6 or _wn[0] % 40 == 0:
            r0 = uc.reg_read(UC_ARM_REG_R0)
            vals = [struct.unpack("<H", uc.mem_read(r0 + o, 2))[0] for o in _woffs]
            print(f"[watch] frame {frames_now()} call {_wn[0]} this={r0:#x} " +
                  " ".join(f"+{o:#x}={v}" for o, v in zip(_woffs, vals)))
    mu.hook_add(UC_HOOK_CODE, _watch, begin=_wa, end=_wa)

TAPS = []
for _t in os.environ.get("CTW_TAP", "").split(";"):
    if _t:
        _f, _xy = _t.split(":")
        TAPS.append((int(_f), int(_xy.split(",")[0]), int(_xy.split(",")[1])))
PRESS = int(os.environ.get("CTW_PRESS", "0"))       # from this frame on, pulse A+Start (testing only)
COV = [p for p in os.environ.get("CTW_COV", "").split(",") if p]
cov_log = []
if COV:                                      # log the first call of every function whose name has one of these parts
    _hooks = {}

    STEADY_FROM = int(os.environ.get("CTW_COVSTEADY", "0"))      # count every call from this frame on
    steady = collections.Counter()

    def _cov_hit(uc, address, size, name):
        if STEADY_FROM:
            if frames_now() >= STEADY_FROM:
                steady[name] += 1
                if os.environ.get("CTW_LR"):                   # who called it?
                    steady[name + "  <- " + sym(uc.reg_read(UC_ARM_REG_LR))] += 1
            return
        cov_log.append((frames_now(), name))
        h = _hooks.pop(address, None)
        if h is not None:
            uc.hook_del(h)

    for _a, _n in names.items():
        if any(p in _n for p in COV) and 0x02000000 <= _a < 0x02150000:
            _hooks[_a & ~1] = mu.hook_add(UC_HOOK_CODE, _cov_hit, user_data=_n, begin=_a & ~1, end=_a & ~1)
    for _r in csv.DictReader(open(SYMS)):                # "@overlay_000" selects a whole overlay
        if _r["bank"].startswith("overlay") and ("@" + _r["bank"]) in COV and int(_r["bytes"]) > 0 \
                and not _r["symbol"].startswith("."):
            _a = int(_r["address"], 16) & ~1
            _hooks[_a] = mu.hook_add(UC_HOOK_CODE, _cov_hit, user_data=_r["bank"][-3:] + ":" + _r["symbol"].split("\t")[0],
                                     begin=_a, end=_a)
    print(f"coverage hooks: {len(_hooks)}")


def frames_now():
    return globals().get("frames", 0)


DUMP_EVERY = int(os.environ.get("CTW_DUMP", "0"))
FRAME_DIR = os.environ.get("CTW_FRAMES", str(Path(__file__).resolve().parents[1] / "frames"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
mu.reg_write(UC_ARM_REG_CPSR, 0x10)          # USER mode: the same restrictions as on the 3DS
mu.reg_write(UC_ARM_REG_SP, 0x027E3B80)
mu.reg_write(UC_ARM_REG_R0, 0)
state["resume"] = 0x020008DC
next_vblank = VBLANK_INSNS if not RTMODE else 1 << 62      # RT mode: the C runtime owns the frame timing
SLICE = 30_000
frames = 0
spin = collections.Counter()

# --- snapshots: CTW_SAVE="file@frame" writes the whole machine once, CTW_LOAD="file" continues from it --------
import pickle
import zlib

_SNAP_SKIP = {"rom", "segs", "names", "sorted_addrs", "HLE", "mu", "TRACE", "bank_map", "bank_buf", "vram_mapped",
              "entry", "_bss", "COV", "_hooks", "cov_log", "steady", "gx_sites", "first_hits", "seen_funcs", "GXE",
              "REC", "REC_PATH", "REC_FROM", "REC_COUNT", "REC_STEP", "REC_FRAMES", "REC_TEX", "GXLOG_PATH", "ARMI_SYMS",
              "IOSITES", "ios_w", "ios_r", "ios_mode"}
_SNAP_REGS = [UC_ARM_REG_R0 + i for i in range(13)] + [UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR]


def snapshot_save(path):
    mem = []
    for b, e, perm in mu.mem_regions():
        if 0x06000000 <= b < 0x07000000:
            continue                                   # VRAM windows live in the bank buffers
        mem.append((b, bytes(mu.mem_read(b, e - b + 1))))
    gl = {}
    for k, v in list(globals().items()):
        if k.startswith("__") or k in _SNAP_SKIP:
            continue
        if isinstance(v, (dict, list, tuple, set, int, float, str, bool, bytes, bytearray, collections.Counter,
                          collections.deque, np_ndarray, gxmod.GX)):
            try:
                pickle.dumps(v)
                gl[k] = v
            except Exception:
                pass
    snap = {"mem": mem, "regs": [mu.reg_read(r) for r in _SNAP_REGS], "globals": gl,
            "banks": [bytes(m[:]) for m in bank_map]}
    with open(path, "wb") as f:
        f.write(zlib.compress(pickle.dumps(snap, protocol=4), 1))
    print(f"[snapshot] saved {path} at frame {frames}")


def snapshot_load(path):
    snap = pickle.loads(zlib.decompress(open(path, "rb").read()))
    g = globals()
    for k, v in snap["globals"].items():
        if k in _SNAP_SKIP or k in ("MAX_INSN", "DUMP_EVERY", "FRAME_DIR", "TAPS", "PRESS", "SAVE_AT", "SAVE_PATH",
                                    "LOAD_PATH", "COV",
                 "WATCH", "PROFILE", "STEADY_FROM", "snap_done"):
            continue                                   # command-line choices of this run win
        g[k] = v
    for b, data in snap["mem"]:
        mu.mem_write(b, data)
    for m, data in zip(bank_map, snap["banks"]):
        m[:] = data
    remap_vram()
    for r, v in zip(_SNAP_REGS, snap["regs"]):
        mu.reg_write(r, v)
    print(f"[snapshot] loaded {path}: frame {g['frames']} insn {state['insn']:,}")


try:
    from numpy import ndarray as np_ndarray
except Exception:                                      # numpy is always there, this keeps the tuple valid
    np_ndarray = ()

_save = os.environ.get("CTW_SAVE", "")
SAVE_PATH, SAVE_AT = (_save.split("@")[0], int(_save.split("@")[1])) if _save else ("", 0)
LOAD_PATH = os.environ.get("CTW_LOAD", "")
snap_done = False
if LOAD_PATH:
    snapshot_load(LOAD_PATH)


def install_armi():
    """CTW_ARMI=1: patch the functions recorded in iosites.json so they run in the ARM interpreter (the 3DS design).
    CTW_ARMI_CATS limits the register categories that qualify a function."""
    import json
    import armi_patch
    import isthumb
    cats_ok = set(os.environ.get("CTW_ARMI_CATS", "gx,gxstat,dma,divsqrt,vramcnt").split(","))
    rec = json.loads((HERE.parent / "iosites.json").read_text())                   # seen at run time (mode is exact)
    static = json.loads((HERE.parent / "iosites_static.json").read_text())         # literals in the code (mode guessed)
    size_of = {}
    for r in csv.DictReader(open(SYMS)):
        if r["bank"] == "main" and not r["symbol"].startswith("."):
            size_of[int(r["address"], 16)] = int(r["bytes"])
    cand = {}
    for name, e in static.items():
        cand[name] = {"addr": e["addr"], "cats": set(e["cats"]), "thumb": None}
    for name, e in rec.items():
        c = cand.setdefault(name, {"addr": e["addr"], "cats": set(), "thumb": None})
        c["cats"] |= set(e["cats"])
        c["thumb"] = bool(e.get("thumb"))
    never = ("init_cp15", "OSi_Do", "OS_Irq", "OS_Halt", "OS_Wait")
    funcs, skipped = [], []
    for name, c in cand.items():
        if not c["cats"] & cats_ok:
            continue
        a = c["addr"]
        if name in HLE or a not in size_of or name.startswith(never):
            skipped.append(name)
            continue
        thumb = c["thumb"]
        if thumb is None:
            thumb = isthumb.is_thumb(a, bytes(mu.mem_read(a, size_of[a])))
        funcs.append({"name": name, "start": a & ~1, "size": size_of[a], "thumb": thumb})
    funcs.sort(key=lambda f: f["name"])
    if os.environ.get("CTW_ARMI_RANGE"):               # bisection aid: "lo:hi" over the name-sorted list
        _lo, _hi = (int(x) for x in os.environ["CTW_ARMI_RANGE"].split(":"))
        funcs = funcs[_lo:_hi]
        print("[armi] range", _lo, _hi, [f["name"].split("(")[0] for f in funcs])
    print(f"[armi] {len(funcs)} functions from iosites.json; skipped (HLE'd / unknown): {skipped}")
    global ARMI_SYMS
    ARMI_SYMS = armi_patch.install(mu, funcs, flush=flush_code_cache, trace=bool(os.environ.get("CTW_ARMI_TRACE")))


ARMI_SYMS = {}
if os.environ.get("CTW_ARMI"):
    install_armi()


# --- RT mode: the C runtime (runtime/rt.c, armi.c) runs inside Unicorn next to the game ------------------------------
RT_BASE, RT_INFO, RT_STACK, RT_SHADOW = 0x10000000, 0x10F00000, 0x10E00000, 0x10100000
RT_SYMS = {}
strict_hits = collections.Counter()
rt_stats = collections.Counter()


strict_funcs = {}
rt_ring = collections.deque(maxlen=24)


def rt_dump_ring():
    if rt_ring:
        print("   last entries into patched functions (kind, function/id, caller lr, frame):")
        for k, f, lr, fr in rt_ring:
            print(f"     {k:5s} {f:#x} {sym(f) if k == 'armi' else ''}  lr={lr:#x} {sym(lr)}  frame {fr}")


def _save_strict():
    """functions found by the strict check (native code touching side-effect registers): they join the interpreted set"""
    import json
    p = HERE.parent / "iosites_rt.json"
    old = json.loads(p.read_text()) if p.exists() else {}
    for k, v in strict_funcs.items():
        o = old.setdefault(k, {"addr": v["addr"], "cats": [], "thumb": v["thumb"]})
        o["cats"] = sorted(set(o["cats"]) | set(v["cats"]))
        o["thumb"] = v["thumb"]
    p.write_text(json.dumps(old, indent=1))


def rt_setup():
    import rt_build
    global RT_SYMS
    image, RT_SYMS = rt_build.build()
    mu.mem_map(RT_BASE, 0x01000000)
    mu.mem_write(RT_BASE, image)
    prep = (HERE.parent / "build" / "ctw_prep.bin").read_bytes()
    (_m, _v, entry_pc, entry_sp, nseg, npatch, nshadow, nfix, nfuncs, funcs_addr, _tb, _ts) = \
        struct.unpack_from("<4s11I", prep, 0)
    p = struct.calcsize("<4s11I") + (24 if _v >= 2 else 0)          # version 2: + ROM identity (mkimg.py)
    segs_t = [struct.unpack_from("<3I", prep, p + 12 * i) for i in range(nseg)]
    p += 12 * nseg
    patch_t = [struct.unpack_from("<3I", prep, p + 12 * i) for i in range(npatch)]
    p += 12 * npatch
    shadow_t = [(struct.unpack_from("<I", prep, p + 20 * i)[0], prep[p + 20 * i + 4:p + 20 * i + 20]) for i in range(nshadow)]
    p += 20 * nshadow
    fix_t = [struct.unpack_from("<II", prep, p + 8 * i) for i in range(nfix)]
    a, n, off = segs_t[-1]                                   # trampoline area (stubs, descriptors)
    mu.mem_write(a, prep[off:off + n])
    if not LOAD_PATH:                                        # fresh start: the checksum reference word (tools/boom.py)
        import boom
        for a, n, off in segs_t[:-1]:
            if a <= boom.BOOM_EXPECT < a + n:
                o = off + boom.BOOM_EXPECT - a
                mu.mem_write(boom.BOOM_EXPECT, prep[o:o + 4])
    for a, n, off in patch_t:
        mu.mem_write(a, prep[off:off + n])
    flush_code_cache()
    flags_addr = RT_SHADOW + 0x408000 + 0x1000
    bits_addr = flags_addr + 0x40800 + 0x1000
    for g, data in shadow_t:
        mu.mem_write(RT_SHADOW + (g << 4), data)
        mu.mem_write(flags_addr + g, b"\1")
    fixaddr = RT_INFO + 0x1000
    mu.mem_write(fixaddr, b"".join(struct.pack("<II", a, k) for a, k in fix_t))
    resume = bool(LOAD_PATH)
    start = [0] * 18
    irq = [0] * 18
    has_irq = 0
    if resume:
        # the Python model keeps IME/IE/DISPSTAT in `state`, the C runtime reads them from the IO window
        mu.mem_write(0x04000208, struct.pack("<I", state["ime"] & 1))
        mu.mem_write(0x04000210, struct.pack("<I", state["ie"]))
        mu.mem_write(0x04000004, struct.pack("<H", state["dispstat"] & 0xFFFF))
        start = [mu.reg_read(UC_ARM_REG_R0 + i) for i in range(13)] + [mu.reg_read(UC_ARM_REG_SP), mu.reg_read(UC_ARM_REG_LR),
                 state["resume"], mu.reg_read(UC_ARM_REG_CPSR) & 0xF0000000, state["vI"]]
        c = state.get("irq_ctx")
        if c:
            has_irq = 1
            irq = list(c[:13]) + [c[13], c[14], c[15], c[16] & 0xF0000000, c[17]]
    info = struct.pack("<9I", entry_pc, entry_sp, funcs_addr, nfuncs, RT_SHADOW, flags_addr, bits_addr, fixaddr, nfix)
    info += struct.pack("<I18II18III", 1 if resume else 0, *start, has_irq, *irq, state.get("if", 0),
                        save["type"])
    mu.mem_write(RT_INFO, info)
    mu.reg_write(UC_ARM_REG_CPSR, 0x10)
    mu.reg_write(UC_ARM_REG_SP, RT_STACK)
    state["resume"] = RT_SYMS["rt_sim_main"]

    if os.environ.get("CTW_RTDBG"):                          # ring of the last entries into patched functions
        def _ent(uc, address, size, user):
            frame = uc.reg_read(UC_ARM_REG_R0)
            f = uc.reg_read(UC_ARM_REG_R1)
            if address == RT_SYMS["armi_enter"]:
                fn = u32(f)
                rt_ring.append(("armi", fn, u32(frame + 52), frames_now()))
            else:
                rt_ring.append(("hle", u32(f), u32(frame + 48), frames_now()))
        mu.hook_add(UC_HOOK_CODE, _ent, begin=RT_SYMS["armi_enter"], end=RT_SYMS["armi_enter"])
        mu.hook_add(UC_HOOK_CODE, _ent, begin=RT_SYMS["hle_enter"], end=RT_SYMS["hle_enter"])

    def _strict(uc, access, address, size, value, user):
        pc = uc.reg_read(UC_ARM_REG_PC)
        if pc >= RT_BASE:
            return
        c = io_cat(address - 0x04000000)
        if c:
            if (c, pc) not in strict_hits:
                print(f"!! native IO access: {c} {'write' if access == UC_MEM_WRITE else 'read'} "
                      f"{address:#x} at pc={pc:#x} ({sym(pc)}) frame {frames_now()}")
                _i = bisect.bisect_right(sorted_addrs, pc & ~1) - 1
                if _i >= 0:
                    _base = sorted_addrs[_i]
                    _e = strict_funcs.setdefault(names[_base], {"addr": _base & ~1, "cats": [], "thumb": 0})
                    if c not in _e["cats"]:
                        _e["cats"].append(c)
                    _e["thumb"] = (uc.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
                    _save_strict()
            strict_hits[(c, pc)] += 1
    mu.hook_add(UC_HOOK_MEM_READ, _strict, begin=0x04000000, end=0x04000FFF)
    mu.hook_add(UC_HOOK_MEM_WRITE, _strict, begin=0x04000000, end=0x04000FFF)


def rt_on_frame():
    global frames
    frames += 1
    touch_state["down"] = False
    for tf, tx, ty in TAPS:
        if tf <= frames < tf + 8:
            touch_state.update(down=True, x=tx, y=ty)
    if REC and frames >= REC_FROM and (frames - REC_FROM) % REC_STEP == 0 and len(REC_FRAMES) < REC_COUNT:
        try:
            rec_capture()
        except Exception as e:
            print(f"[rec] capture failed: {e!r}")
        if len(REC_FRAMES) >= REC_COUNT:
            state["stop"] = True
    if DUMP_EVERY and frames % DUMP_EVERY == 0:
        try:
            os.makedirs(FRAME_DIR, exist_ok=True)
            inf = dump_frame(os.path.join(FRAME_DIR, f"f{frames:05d}.png"))
            print(f"[frame {frames}] dumped  {inf}")
        except Exception as e:
            print(f"[frame {frames}] dump failed: {e!r}")


def rt_hostcall(n):
    r = [mu.reg_read(UC_ARM_REG_R0 + i) for i in range(3)]
    out0 = out1 = 0
    rt_stats[n] += 1
    if n == 1:                                              # pal_ticks
        t = state["insn"]
        out0, out1 = t & 0xFFFFFFFF, t >> 32
    elif n == 2:                                            # pal_idle(until)
        state["insn"] = max(state["insn"], r[0] | (r[1] << 32))
    elif n == 3:                                            # pal_present
        rt_on_frame()
    elif n == 4:                                            # pal_keys
        out0 = 0x03FF
        if PRESS and frames_now() > PRESS and (frames_now() // 15) % 2 == 0:
            out0 &= ~0x0009
    elif n == 5:
        out0 = 0xFF
    elif n == 6:                                            # pal_touch
        out0 = (1 if touch_state["down"] else 0) | (touch_state["x"] << 8) | (touch_state["y"] << 16)
    elif n == 7:                                            # pal_rom_read(src, dst, len)
        mu.mem_write(r[1], rom[r[0]:r[0] + r[2]].ljust(r[2], b"\xff"))
    elif n == 8:                                            # pal_save_read(off, dst, len)
        mu.mem_write(r[1], bytes(save["data"][r[0]:r[0] + r[2]]))
    elif n == 9:                                            # pal_save_write(off, src, len)
        save["data"][r[0]:r[0] + r[2]] = bytes(mu.mem_read(r[1], r[2]))
    elif n == 10:                                           # pal_vram_remap
        for i in range(7):
            vramcnt[i] = mu.mem_read(0x04000240 + i, 1)[0]
        vramcnt[7] = mu.mem_read(0x04000248, 1)[0]
        vramcnt[8] = mu.mem_read(0x04000249, 1)[0]
        state["vram_dirty"] = True
        mu.emu_stop()
    elif n == 11:
        GXF.fifo(r[0])
    elif n == 12:
        GXF.port(r[0], r[1])
    elif n == 13:                                           # pal_log(msg, a, b)
        s = bytes(mu.mem_read(r[0], 64)).split(b"\0")[0].decode("latin1")
        print(f"[rt] {s} {r[1]:#x} {r[2]:#x}")
    elif n == 14:
        flush_code_cache()
    elif n == 15:
        t = _time.localtime()
        out0 = [t.tm_year - 2000, t.tm_mon, t.tm_mday, (t.tm_wday + 1) % 7, t.tm_hour, t.tm_min, t.tm_sec][r[0]]
    elif n == 16:                                           # pal_gx_fifo_block(ptr, count)
        for w in struct.unpack(f"<{r[1]}I", bytes(mu.mem_read(r[0], r[1] * 4))):
            GXF.fifo(w)
    elif n == 17:                                           # pal_radio_step(dir, index, vehicle): no extra stations
        out0 = 0
    else:
        print(f"!! unknown host call {n}")
        state["stop"] = f"hostcall {n}"
        mu.emu_stop()
    mu.reg_write(UC_ARM_REG_R0, out0 & 0xFFFFFFFF)
    mu.reg_write(UC_ARM_REG_R1, out1 & 0xFFFFFFFF)


if RTMODE:
    rt_setup()


def armi_dump_trace():
    """after a crash inside the interpreter: print the last guest instructions it executed"""
    if "armi_trace" not in ARMI_SYMS:
        return
    tr = struct.unpack("<128I", bytes(mu.mem_read(ARMI_SYMS["armi_trace"], 512)))
    pos = struct.unpack("<I", bytes(mu.mem_read(ARMI_SYMS["armi_trace_pos"], 4)))[0]
    regs = struct.unpack("<16I", bytes(mu.mem_read(ARMI_SYMS["armi_last_regs"], 64)))
    print("   last guest instructions (oldest first):")
    for i in range(min(pos, 40), 0, -1):
        e = tr[(pos - i) & 127]
        a = e & ~1
        raw = bytes(mu.mem_read(a, 4))
        print(f"     {a:#x} {'T' if e & 1 else 'A'} {raw.hex()} {sym(a)}")
    print("   regs before the last one:", " ".join(f"r{i}={v:#x}" for i, v in enumerate(regs[:15])))
while state["insn"] < MAX_INSN and not state["stop"]:
    try:
        mu.emu_start(state["resume"], 0xFFFFFFF0, count=SLICE)
    except UcError as e:
        pc = mu.reg_read(UC_ARM_REG_PC)
        print(f"!! CPU error {e} at pc={pc:#x} ({sym(pc)}) lr={mu.reg_read(UC_ARM_REG_LR):#x}")
        if 0x10000000 <= pc < 0x10010000:                # armi_fatal(what, pc, opcode)
            try:
                _w = bytes(mu.mem_read(mu.reg_read(UC_ARM_REG_R0), 48)).split(b"\0")[0].decode("latin1")
                _gp = mu.reg_read(UC_ARM_REG_R1)
                print(f"!! armi fatal: {_w} at guest pc={_gp:#x} ({sym(_gp)}) opcode={mu.reg_read(UC_ARM_REG_R2):#x}")
            except Exception as _ex:
                print("!! armi fatal (unreadable):", _ex)
        armi_dump_trace()
        dump_trace()
        if RTMODE:
            rt_dump_ring()
        break
    if os.environ.get("CTW_DBG") and state["insn"] < 2_000_000:
        print(f"slice end pc={mu.reg_read(UC_ARM_REG_PC):#x} {sym(mu.reg_read(UC_ARM_REG_PC))} at_hle={state.get('at_hle')} "
              f"halt={state.get('halt')} vram={state.get('vram_dirty')} insn={state['insn']}")
    if not PROFILE:                                   # no per-block counting: charge a nominal cost per slice
        state["insn"] += SLICE // 8 if (state.get("at_hle") or state.get("halt") or state.get("vram_dirty")) else SLICE
    clear_finished_dma()
    if state.pop("vram_dirty", False):
        remap_vram()
    pc = mu.reg_read(UC_ARM_REG_PC)
    if state.pop("resume_set", False):
        pass                                          # an HLE hook or IRQ return chose where to continue
    else:
        state["resume"] = resume_pc()
    spin[pc // 64] += 1
    if state.pop("halt", False):                      # OS_Halt: sleep until the next interrupt source fires
        state["insn"] = max(state["insn"], next_vblank)
        state["at_hle"] = True
    if state["insn"] >= next_vblank:
        next_vblank = state["insn"] + VBLANK_INSNS
        frames += 1
        mu.mem_write(0x027FFC3C, struct.pack("<I", frames))      # VBlank counter: the ARM7 maintains it on real DS
        touch_state["down"] = False
        for tf, tx, ty in TAPS:                                  # scripted screen taps: "frame:x,y;frame:x,y"
            if tf <= frames < tf + 8:
                touch_state.update(down=True, x=tx, y=ty)
        if REC and frames >= REC_FROM and (frames - REC_FROM) % REC_STEP == 0 and len(REC_FRAMES) < REC_COUNT:
            try:
                rec_capture()
            except Exception as e:
                print(f"[rec] capture failed: {e!r}")
            if len(REC_FRAMES) >= REC_COUNT:
                state["stop"] = True
        if DUMP_EVERY and frames % DUMP_EVERY == 0:
            try:
                os.makedirs(FRAME_DIR, exist_ok=True)
                inf = dump_frame(os.path.join(FRAME_DIR, f"f{frames:05d}.png"))
                print(f"[frame {frames}] dumped  {inf}")
            except Exception as e:                    # never let the picture code stop the boot
                print(f"[frame {frames}] dump failed: {e!r}")
        if state["dispstat"] & 8:                    # VBlank IRQ enabled in DISPSTAT
            state["if"] |= 1
    # Interrupts and callbacks are delivered only at HLE calls, because that is the only place the 3DS
    # build (native code, no preemption) can do it.
    if state.pop("at_hle", False):
        try_irq()
    if SAVE_AT and frames >= SAVE_AT and not snap_done:
        snap_done = True
        snapshot_save(SAVE_PATH)

def dump_threads():
    """Print every OS thread: state, saved pc/lr and the named code addresses found on its stack."""
    info = 0x021F94E4
    cur = u32(info + 4)
    t, seen = u32(info + 8), set()
    print(f"\nthreads (current={cur:#x}):")
    while t and t not in seen:
        seen.add(t)
        st = struct.unpack("<H", mu.mem_read(t + 0x64, 2))[0]
        pc, lr, sp = u32(t + 0x40), u32(t + 0x3C), u32(t + 0x38)
        print(f"  thread {t:#x} state={st} pc={pc:#x} {sym(pc)} lr={lr:#x} {sym(lr)} sp={sp:#x}")
        names, n = [], 0
        try:
            for k in range(0, 0x300, 4):
                w = u32(sp + k)
                if 0x02000000 <= (w & ~1) < 0x02150000 and w & 0xFF000000 == 0x02000000:
                    s = sym(w)
                    if "+" in s and s not in names and not s.startswith("0x"):
                        names.append(s)
                        n += 1
                        if n >= 14:
                            break
        except UcError:
            pass
        print("     stack:", "; ".join(names))
        t = u32(t + 0x68)


if REC and REC_FRAMES:
    rec_write()
try:
    dump_threads()
except Exception as e:
    print("thread dump failed:", repr(e))
if COV and STEADY_FROM:
    print(f"\ncalls per frame window from frame {STEADY_FROM} ({frames - STEADY_FROM} frames):")
    for n, c in steady.most_common(90):
        print(f"  steady {c:7d}  {n}")
if cov_log:
    print(f"\nfirst calls ({len(cov_log)}):")
    for f, n in cov_log:
        print(f"  frame {f:5d}  {n}")
if RTMODE:
    print("\nRT host calls:", dict(sorted(rt_stats.items())))
    print("native IO hits (category, pc) -> count:", len(strict_hits))
    if "armi_pool_stat" in RT_SYMS:
        _used, _peak = struct.unpack("<II", mu.mem_read(RT_SYMS["armi_pool_stat"], 8))
        print(f"armi host blocks: in use {_used}, peak {_peak}")
print(f"\nstopped: {state['stop'] or 'instruction budget'}  insn={state['insn']:,} frames={frames}")
pc = mu.reg_read(UC_ARM_REG_PC)
print(f"final pc={pc:#x} {sym(pc)}  lr={mu.reg_read(UC_ARM_REG_LR):#x} {sym(mu.reg_read(UC_ARM_REG_LR))}")
print(f"thread switches={state['switches']} irqs delivered={state['irqs']} vI={state['vI']:#x}")
r16 = lambda o: struct.unpack("<H", mu.mem_read(0x04000000 + o, 2))[0]
r32 = lambda o: struct.unpack("<I", mu.mem_read(0x04000000 + o, 4))[0]
print(f"DISPCNT A={r32(0):#010x} B={r32(0x1000):#010x} POWCNT1={r16(0x304):#06x} "
      f"VRAMCNT={[hex(mu.mem_read(0x04000240 + i, 1)[0]) for i in range(9)]}")
print("BGCNT A=", [hex(r16(0x08 + 2 * i)) for i in range(4)], " B=", [hex(r16(0x1008 + 2 * i)) for i in range(4)])
oam = bytes(mu.mem_read(0x07000000, 0x800))
print("OAM main used:", sum(1 for i in range(128) if oam[i * 8 + 1] & 3 != 2 and any(oam[i * 8:i * 8 + 6])),
      " sub used:", sum(1 for i in range(128) if oam[0x400 + i * 8 + 1] & 3 != 2 and any(oam[0x400 + i * 8:0x400 + i * 8 + 6])))
if IOSITES:
    def _by_fn(counter):
        agg = collections.defaultdict(collections.Counter)
        for (cat, pc), n in counter.items():
            agg[cat][sym(pc).split("+")[0]] += n
        return agg
    for title, ctr in (("WRITES", ios_w), ("READS", ios_r)):
        print(f"\nIOSITES {title} (side-effect registers, by function):")
        for cat, fns in sorted(_by_fn(ctr).items()):
            print(f"  [{cat}] " + "; ".join(f"{f} x{n}" for f, n in fns.most_common(60)))
    # accumulate every function seen touching side-effect registers (merged over runs) for the 3DS patch list
    _jp = HERE.parent / "iosites.json"
    try:
        import json
        _acc = json.loads(_jp.read_text()) if _jp.exists() else {}
        for ctr in (ios_w, ios_r):
            for (cat, pc), n in ctr.items():
                _name = sym(pc).split("+")[0]
                _e = _acc.setdefault(_name, {"cats": {}, "count": 0})
                _e["thumb"] = ios_mode.get(pc, 0)
                _e["addr"] = sorted_addrs[bisect.bisect_right(sorted_addrs, pc & ~1) - 1]
                _e["cats"][cat] = _e["cats"].get(cat, 0) + n
                _e["count"] += n
        _jp.write_text(json.dumps(_acc, indent=1, sort_keys=True))
        print(f"[iosites] {len(_acc)} functions recorded in {_jp}")
    except Exception as ex:                                  # never lose the run's output over this
        print("[iosites] json not written:", ex)
print("\nGX port write counts:", {hex(o): c for o, c in sorted(io_writes.items()) if 0x400 <= o < 0x700})
print("\nfunctions writing geometry-engine ports (0x400-0x6ff):")
fn_counts = collections.Counter()
for s, c in gx_sites.items():
    fn_counts[s.split("+")[0]] += c
for s, c in fn_counts.most_common(40):
    print(f"  {c:7d} {s}")
tot = sum(func_insn.values()) or 1
gx_tot = sum(c for f, c in func_insn.items() if f.startswith(GX_FUNCS))
print(f"\nsteady-state instructions measured (after 150M): {tot:,}; in GX-writing candidates: {gx_tot:,} ({100*gx_tot//tot}%)")
print("top functions by executed instructions:")
for f, c in func_insn.most_common(25):
    print(f"  {c:9,} {100*c/tot:5.1f}%  {f}")
print("\nSWI calls:")
for (n, caller), c in swi_calls.most_common(25):
    print(f"  swi {n:#04x} x{c}  from {caller}")
print("\nIO registers written (offset, count, last):")
for off, c in sorted(io_writes.items(), key=lambda kv: -kv[1])[:40]:
    print(f"  {off:#06x} {regname(off):<24} x{c:<7} last={io_last_write[off]:#x}")
print("\nIO registers read:")
for off, c in sorted(io_reads.items(), key=lambda kv: -kv[1])[:25]:
    print(f"  {off:#06x} {regname(off):<24} x{c}")
print("\nDMA transfers (channel, timing) -> count:", dict(dma_stats), " gx words:", len(gx_dma_words))
print("HLE calls:", dict(HLE_CALLS.most_common(12)))
print(f"ROM reads: {len(rom_reads)}, bytes {sum(l for _, l in rom_reads):,}; first: {rom_reads[:6]}")
print(f"last ROM reads: {[(hex(a), l) for a, l in rom_reads[-14:]]}")
_fat, _ovt = struct.unpack_from("<I", rom, 0x48)[0], struct.unpack_from("<I", rom, 0x50)[0]
_ovn = struct.unpack_from("<I", rom, 0x54)[0] // 32
_loaded = []
for _i in range(_ovn):
    _fid = struct.unpack_from("<I", rom, _ovt + _i * 32 + 24)[0]
    _st, _en = struct.unpack_from("<II", rom, _fat + _fid * 8)
    if any(_st <= a < _en for a, _ in rom_reads):
        _loaded.append(_i)
print("overlays read from the ROM:", _loaded)
print(f"\nfirst-hit functions ({len(first_hits)} total), last 60:")
for insn, a in first_hits[-60:]:
    print(f"  {insn:>11,} {names[a]}")
print("\nhottest code regions at slice ends:")
for blk, c in spin.most_common(6):
    print(f"  {blk*64:#x} {sym(blk*64)} x{c}")
