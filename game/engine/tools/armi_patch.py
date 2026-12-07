"""Entry patches for the ARM interpreter (armi).

install(mu, funcs) is used by the Unicorn harness (boot.py, CTW_ARMI=1); the same patch layout is what the 3DS
runtime writes into the reserved DS address range.

funcs: list of dicts {name, start, size, thumb}
"""
import struct
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
RT = HERE.parents[0] / "runtime"
BUILD = RT / "build"
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
from toolchain import tool  # noqa: E402  (devkitARM location: $DEVKITARM, /opt/devkitpro, or the Windows folder)

RAM_BASE = 0x01FF8000          # ITCM + main RAM
RAM_SIZE = 0x00408000
PATCH_BYTES = 12

# guest layout of the harness image
IMG_BASE = 0x10000000
FUNC_TAB = 0x10010000
SHADOW = 0x10100000
FLAGS = SHADOW + RAM_SIZE + 0x1000
ENTRY_BITS = FLAGS + RAM_SIZE // 16 + 0x1000
POOL = 0x10600000              # host stack blocks of the interpreter (free list built here, see armi_pool_init)
POOL_BLOCK, POOL_N = 0x8000, 24
STUBS = 0x10700000
REGION_END = 0x10800000


def build(trace=False):
    """compile runtime/armi.c + armi_sim.c + armi_asm.S for the harness; returns (bin_bytes, symbols)"""
    BUILD.mkdir(exist_ok=True)
    tag = "_trace" if trace else ""
    elf = BUILD / f"armi_sim{tag}.elf"
    srcs = [RT / "armi.c", RT / "armi_sim.c", RT / "armi_asm.S"]
    newest = max(p.stat().st_mtime for p in srcs + [RT / "armi.h", RT / "armi_sim.ld"])
    if not elf.exists() or elf.stat().st_mtime < newest:
        cmd = [tool("arm-none-eabi-gcc"), "-marm", "-march=armv5te", "-mtune=arm946e-s", "-O2",
               "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-nostdlib", "-Wall", "-Wextra",
               "-Wno-unused-parameter", "-T", str(RT / "armi_sim.ld"), "-Wl,--no-warn-rwx-segments"]
        if trace:
            cmd.append("-DARMI_TRACE")
        cmd += ["-o", str(elf)] + [str(s) for s in srcs]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise SystemExit("armi build failed:\n" + r.stdout + r.stderr)
    binf = BUILD / f"armi_sim{tag}.bin"
    subprocess.run([tool("arm-none-eabi-objcopy"), "-O", "binary", str(elf), str(binf)], check=True)
    nm = subprocess.run([tool("arm-none-eabi-nm"), str(elf)], capture_output=True, text=True, check=True)
    syms = {}
    for line in nm.stdout.splitlines():
        p = line.split()
        if len(p) == 3:
            syms[p[2]] = int(p[0], 16)
    return binf.read_bytes(), syms


def thumb_patch(addr, stub):
    if addr % 4 == 0:
        return struct.pack("<HHHHI", 0xB501, 0x4801, 0x4700, 0x46C0, stub)       # push {r0,lr}; ldr r0,[pc,#4]; bx r0
    return struct.pack("<HHHI", 0xB501, 0x4800, 0x4700, stub)                    # + word right behind


def arm_patch(addr, stub):
    return struct.pack("<II", 0xE51FF004, stub)                                    # ldr pc,[pc,#-4]; .word stub


def make_stub(func_ptr, common, thumb):
    # thumb entry: the entry patch pushed {r0,lr}; restore them first
    code = b""
    if thumb:
        code += struct.pack("<I", 0xE8BD4001)                                      # pop {r0, lr}
    code += struct.pack("<I", 0xE59FC000)                                          # ldr ip,[pc,#0]  -> word at +8 from here
    code += struct.pack("<I", 0xE59FF000)                                          # ldr pc,[pc,#0]  -> word at +8 from here
    code += struct.pack("<II", func_ptr, common)
    return code


def install(mu, funcs, flush=None, log=print, trace=False):
    image, syms = build(trace)
    mu.mem_map(IMG_BASE, REGION_END - IMG_BASE)
    mu.mem_write(IMG_BASE, image)
    common = syms["armi_common_entry"]
    funcs = sorted(funcs, key=lambda f: f["start"])
    usable = []
    for f in funcs:
        if f["size"] < 16:
            log(f"[armi] skip {f['name']}: only {f['size']} bytes")
            continue
        usable.append(f)
    import boom
    _hdr = bytes(mu.mem_read(0x027FFE00, 0x200))          # ROM header copy (written by the loader)
    _rng = boom.summed_range(_hdr, lambda a: struct.unpack("<I", mu.mem_read(a, 4))[0])
    _pristine = bytes(mu.mem_read(_rng[0], _rng[1] - _rng[0])) if _rng else None
    tab = bytearray()
    flags = bytearray(RAM_SIZE // 16)
    entry_bits = bytearray(RAM_SIZE // 16)
    stub_addr = STUBS
    # shadow copies first (from pristine memory): the interpreter reads whole 16-byte granules from the shadow
    for f in usable:
        off = f["start"] - RAM_BASE
        assert 0 <= off < RAM_SIZE, f
        g0, g1 = off >> 4, (off + PATCH_BYTES - 1) >> 4
        mu.mem_write(SHADOW + (g0 << 4), bytes(mu.mem_read(RAM_BASE + (g0 << 4), (g1 - g0 + 1) << 4)))
        for g in range(g0, g1 + 1):
            flags[g] = 1
    for i, f in enumerate(usable):
        a = f["start"]
        off = a - RAM_BASE
        entry = a | (1 if f["thumb"] else 0)
        tab += struct.pack("<IIII", a, a + f["size"], entry, 0)
        entry_bits[off >> 4] |= 1 << ((off >> 1) & 7)
        # the stub and the patch
        stub = make_stub(FUNC_TAB + 16 * i, common, f["thumb"])
        mu.mem_write(stub_addr, stub)
        patch = thumb_patch(a, stub_addr) if f["thumb"] else arm_patch(a, stub_addr)
        mu.mem_write(a, patch)
        stub_addr += (len(stub) + 7) & ~7
        assert stub_addr < REGION_END
    if _rng:                                               # keep the game's code checksum unchanged (tools/boom.py)
        s0 = boom.word_sum(_pristine, _rng[0], *_rng)
        s1 = boom.word_sum(mu.mem_read(_rng[0], _rng[1] - _rng[0]), _rng[0], *_rng)
        ref = struct.unpack("<I", mu.mem_read(boom.BOOM_EXPECT, 4))[0]
        mu.mem_write(boom.BOOM_EXPECT, struct.pack("<I", boom.adjusted_reference(ref, s0, s1)))
        log(f"[armi] cBoom checksum {_rng[0]:#x}..{_rng[1]:#x}: sum {s0:#010x} -> {s1:#010x}")
    else:
        log("[armi] cBoom checksum code not found (header not loaded yet?)")
    mu.mem_write(FUNC_TAB, bytes(tab))
    mu.mem_write(FLAGS, bytes(flags))
    mu.mem_write(ENTRY_BITS, bytes(entry_bits))
    assert ENTRY_BITS + RAM_SIZE // 16 <= POOL and POOL + POOL_BLOCK * POOL_N <= STUBS
    if "armi_free" in syms:                 # same result as armi_pool_init(POOL, POOL_BLOCK * POOL_N)
        nxt = 0
        for i in reversed(range(POOL_N)):
            b = POOL + i * POOL_BLOCK
            mu.mem_write(b, struct.pack("<I", nxt))
            nxt = b
        mu.mem_write(syms["armi_free"], struct.pack("<I", nxt))
        mu.mem_write(syms["armi_pool_stat"], bytes(8))
    cfg = syms["armi_cfg"]
    mu.mem_write(cfg, struct.pack("<IIIIII", FUNC_TAB, len(usable), SHADOW, FLAGS, ENTRY_BITS, 0))
    if flush:
        flush()
    log(f"[armi] {len(usable)} functions patched, stubs end {stub_addr:#x}")
    return syms
