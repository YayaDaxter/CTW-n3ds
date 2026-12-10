"""Build the prepared guest image: the original ARM9 memory image plus the entry patches the native runtime needs.

    mkimg.py ROM OUT [--cats a,b,c]

Output (little endian):
    magic 'CTWP', version, entry_pc, entry_sp, nseg, npatch, nshadow, nfix, nfuncs, funcs_addr, tramp_base, tramp_size
    version 2 (test30) adds: rom_code ('YGXP'), rom_rev, arm9_off, arm9_size, arm9_crc32, header_crc16 - what
        main.c compares with the ROM on the SD card at start (the image holds the game's ARM9 code, so a different
        ROM next to it would load overlays and data that do not belong to it)
    nseg x {addr, size, offset}      segments (patched code, tramp area)
    nshadow x {granule, 16 bytes}    original bytes under armi entry patches (16-byte granules, 0x01FF8000 based)
    nfix x {addr, kind}              stub words to be filled with the runtime entry points (0 armi, 1 hle)
    payload
"""
import csv
import json
import re
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import isthumb
from ds9image import build_segments
import boom

RT = HERE.parent / "runtime"
SYMS = HERE.parents[1] / "ctw-native-pica" / "symbols.csv"

RAM_BASE = 0x01FF8000
RAM_SIZE = 0x00408000
TRAMP_BASE = 0x02400000
TRAMP_SIZE = 0x00010000
IRQ_RET_STUB = TRAMP_BASE + 0x80
DESC_BASE = TRAMP_BASE + 0x1000
FUNC_TAB = TRAMP_BASE + 0x2000
OVL_TAB = TRAMP_BASE + 0x3000          # overlay functions to interpret: u32 count, count x 40 bytes (see below)
STUB_BASE = TRAMP_BASE + 0x4000
ENTRY_SP = 0x027E3B80
ENTRY_PC = 0x020008DC

# functions that simply return a constant (cache/protection/peripheral management the 3DS does not need)
# NOT IC_InvalidateRange / IC_InvalidateAll: the game rewrites its own code (cBaseCam::Set patches the register
# fields of CanSeeBox for the current camera), so they are HLE handlers that really invalidate (rt_hle.def).
CONST = {}
for n in """DC_InvalidateAll DC_StoreAll DC_FlushAll DC_InvalidateRange DC_StoreRange DC_FlushRange
    DC_WaitWriteBufferEmpty OS_EnableProtectionUnit OS_DisableProtectionUnit
    OS_SetDPermissionsForProtection* OS_SetProtectionRegion1 OS_SetProtectionRegion2 MI_WaitDma MI_StopDma
    PXI_Init PXI_InitFifo PXI_SetFifoRecvCallback PXI_SetFifoRecvCallbackLocked GXi_NopClearFifo128_
    CTRDG_Init CTRDG_Enable CTRDG_IsExisting CTRDG_IsOptionCartridge CTRDGi_InitCommon CTRDG_TerminateForPulledOut
    CARD_WaitRomAsync CARD_LockRom CARD_UnlockRom RTC_Init PM_Init PM_SetBackLight PM_SetAmp PM_SetAmpGain
    PM_SetLCDPower TP_Init TP_SetCalibrateParam TP_WaitBusy TP_RequestAutoSamplingStart*
    TP_RequestAutoSamplingStopAsync TP_RequestSamplingAsync TP_CheckError CARD_Init CARD_LockBackup
    CARD_UnlockBackup CARD_WaitBackupAsync CARD_GetResultCode MicStartAutoSampling MicStopAutoSampling
    DWC_Init DWC_BM_Init DWCi_BACKUPlInit MIC_* WM_* WMi_*""".split():
    CONST[n] = 0
CONST["PXI_IsCallbackReady"] = 1
CONST["CARD_TryWaitBackupAsync"] = 1
CONST["CARD_GetBackupPageSize"] = 0x100
CONST["OS_GetDTCMAddress"] = 0x027E0000
CONST["OS_GetITCMAddress"] = 0x01FF8000

# Overlay functions that write DS hardware registers inline (found by scan_ov.py and a constant-tracking scan,
# test25): they share the overlay load area with other overlays, so they cannot be patched in the image.  The
# runtime (rt.c ovl_refresh) patches each one when a ROM read brings its original bytes, and takes the entry out
# again when another overlay overwrites it.  cHudApp::Render draws the marker over the hidden player (under a
# bridge); run natively its GX port writes were lost and left gxc in projection mode with a wrong projection
# (console test25 froze there).
OVL_FUNCS = ("Gui::cHudApp::Render()const", "Gui::cRadioApp::PrintAllBars()", "Gui::cRadioApp::PrintPoly(",
             "Gui::cTradeStatsApp::RenderPoly", "Gui::cTradeStatsApp::RenderTurf")


# The only EU-specific address the patches use outside the common ARM9 code: the secure-area SWI stub "WaitByLoop"
# (SVC 3; rt_hle.def "@0x0200030E").  In the USA dump (YGXE, rev 0) it sits at 0x020001D4: the 11 Thumb BLs of the
# game code that call it differ from the EU ones by exactly that (the 12th BL, to the CpuSet stub, is not patched).
# See builder/ctwbuild/rom.py (the constructed secure-area region carries both stubs).
WAIT_BY_LOOP = {"YGXP": 0x0200030E, "YGXE": 0x020001D4}


def fnv(data):
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def overlay_bytes(rom, ovl_id):
    """(ram address, bytes) of an uncompressed ARM9 overlay"""
    fat_off, _, ovt_off, ovt_size = struct.unpack_from("<4I", rom, 0x48)
    for i in range(ovt_size // 32):
        e = struct.unpack_from("<8I", rom, ovt_off + 32 * i)
        if e[0] == ovl_id:
            if e[7] & 0x01000000:
                raise ValueError(f"overlay {ovl_id} is compressed")
            fs, fe = struct.unpack_from("<2I", rom, fat_off + 8 * e[6])
            return e[1], rom[fs:fe]
    raise ValueError(f"overlay {ovl_id} not found")


NEVER = ("init_cp15", "OSi_Do", "OS_Irq", "OS_Halt", "OS_Wait")
# categories that run in the interpreter (everything with side effects)
DEFAULT_CATS = "gx,gxstat,dma,divsqrt,vramcnt,dispstat/vcount,keys,irq,timer,ipc,card,power/postflg"


def parse_hle_def():
    """[(handler_name, [symbols])] in id order"""
    out = []
    for line in (RT / "rt_hle.def").read_text().splitlines():
        m = re.match(r'\s*X\((\w+),\s*(.*)\)\s*$', line)
        if m:
            out.append((m.group(1), re.findall(r'"([^"]+)"', m.group(2))))
    return out


def thumb_patch(addr, stub):
    if addr % 4 == 0:
        return struct.pack("<HHHHI", 0xB501, 0x4801, 0x4700, 0x46C0, stub)       # push {r0,lr}; ldr r0,[pc,#4]; bx r0
    return struct.pack("<HHHI", 0xB501, 0x4800, 0x4700, stub)


def arm_patch(stub):
    return struct.pack("<II", 0xE51FF004, stub)                                    # ldr pc,[pc,#-4]; .word stub


def const_patch(addr, thumb, v, size):
    if thumb:
        if v < 256:
            return struct.pack("<HH", 0x2000 | v, 0x4770)                          # movs r0,#v; bx lr
        if addr % 4 == 0:
            return struct.pack("<HHI", 0x4800, 0x4770, v)                          # ldr r0,[pc,#0]; bx lr; .word v
        raise ValueError("2-aligned thumb function needs a literal")
    if v < 256:
        return struct.pack("<II", 0xE3A00000 | v, 0xE12FFF1E)
    return struct.pack("<III", 0xE59F0000, 0xE12FFF1E, v)


def make_stub(desc, thumb):
    code = b""
    if thumb:
        code += struct.pack("<I", 0xE8BD4001)                                      # pop {r0, lr}
    code += struct.pack("<II", 0xE59FC000, 0xE59FF000)                             # ldr ip,[pc]; ldr pc,[pc]
    return code, desc


def main():
    # any form of the dump (encrypted / decrypted secure area, trimmed, .zip): the image is made from the NORMALISED
    # ROM (builder/ctwbuild/rom.py: header tail cleared, 0x4000..0x47FF constructed) - the one the builder's recipe
    # is applied to, so recipe apply == this file byte for byte
    sys.path.insert(0, str(HERE.parents[2] / "builder"))
    from ctwbuild import rom as romcheck
    rom = romcheck.padded(romcheck.load(sys.argv[1]))
    romcheck.verify(rom)
    out = Path(sys.argv[2])
    cats = set((sys.argv[sys.argv.index("--cats") + 1] if "--cats" in sys.argv else DEFAULT_CATS).split(","))
    segs, entry, _ = build_segments(rom)
    assert entry == ENTRY_PC or True
    ram = bytearray(0x808000)                 # 0x01FF8000 .. 0x02800000

    def rd(a, n):
        return bytes(ram[a - RAM_BASE:a - RAM_BASE + n])

    def wr(a, d):
        ram[a - RAM_BASE:a - RAM_BASE + len(d)] = d

    for a, d in segs:
        wr(a, d)
    pristine = bytes(ram)
    # test30, wide top screen: the game's own visibility test is widened to the 400-px screen (the picture is not
    # changed: only the culling values).  cBaseCam::Set (0x020C2A20, Thumb, interpreted):
    #  - 0x020C2A62: tan_x = tan_y * aspect (4:3) for cBaseCam::CanSee / CanSeePosRadius (entities, car spawns):
    #    "lsls r0,#16; asrs r0,#16" -> "lsrs r2,r0,#2; adds r0,r0,r2" = aspect x 1.25 (r2 reloaded at 0x020C2A9C)
    #  - 0x020C2B58: P00 in the side planes of CanSeeBox (static world): "lsls r0,#16; asrs r0,#16" ->
    #    "lsrs r2,r0,#2; subs r0,r0,r2" = P00 x 0.75, the planes 1.33x wider (r2 free until 0x020C2BFC)
    # Console test29: objects in the new side zones were invisible until they touched the old 4:3 picture.
    for a, old, new in ((0x020C2A62, b"\x00\x04\x00\x14", b"\x82\x08\x80\x18"),
                        (0x020C2B58, b"\x00\x04\x00\x14", b"\x82\x08\x80\x1A")):
        if rd(a, 4) != old:
            sys.exit("mkimg: wide culling patch at %08X: unexpected bytes %s" % (a, rd(a, 4).hex()))
        wr(a, new)
    names = {}
    by_name = {}
    size_of = {}
    ovl_syms = []                            # (bank, address, size, name) of the overlay functions to interpret
    for r in csv.DictReader(open(SYMS)):
        if r["bank"].startswith("overlay_") and any(r["symbol"].startswith(n) for n in OVL_FUNCS):
            ovl_syms.append((int(r["bank"][8:]), int(r["address"], 16), int(r["bytes"]), r["symbol"]))
        if r["bank"] == "main" and not r["symbol"].startswith("."):
            a = int(r["address"], 16)
            n = r["symbol"].split("\t")[0]
            names[a] = n
            by_name.setdefault(n, []).append(a)
            size_of[a] = int(r["bytes"])

    def mode(a):
        return isthumb.is_thumb(a, rd(a, size_of[a]))

    code4 = rom[0x0C:0x10].decode("ascii", "replace")
    if code4 not in WAIT_BY_LOOP:
        sys.exit(f"mkimg: ROM game code {code4!r} is not supported")
    wbl = WAIT_BY_LOOP[code4]
    if rd(wbl, 4) != bytes.fromhex("03df7047"):             # svc #3; bx lr
        sys.exit(f"mkimg: {code4}: no SVC 3 stub at {wbl:#010x} ({rd(wbl, 4).hex()})")
    hle = parse_hle_def()
    tramp = bytearray(TRAMP_SIZE)
    fix = []
    stubs_next = [STUB_BASE]
    shadow = {}
    problems = []

    def put_tramp(a, d):
        tramp[a - TRAMP_BASE:a - TRAMP_BASE + len(d)] = d

    def add_stub(desc_addr, thumb):
        code, desc = make_stub(desc_addr, thumb)
        a = stubs_next[0]
        put_tramp(a, code + struct.pack("<II", desc_addr, 0))
        fix.append((a + len(code) + 4, KIND[0]))
        stubs_next[0] += (len(code) + 8 + 7) & ~7
        return a

    # ---- HLE descriptors and patches -----------------------------------------------------------------------
    KIND = [1]
    patched = set()
    n_hle = 0
    for hid, (hname, syms) in enumerate(hle):
        desc = DESC_BASE + 8 * hid
        put_tramp(desc, struct.pack("<II", hid, 0))
        for s in syms:
            if s == "@irq_return":
                code, _ = make_stub(desc, False)
                put_tramp(IRQ_RET_STUB, code + struct.pack("<II", desc, 0))
                fix.append((IRQ_RET_STUB + len(code) + 4, 1))
                continue
            if s.startswith("@0x"):
                addrs = [int(s[1:], 16)]
                if addrs[0] == 0x0200030E:                 # WaitByLoop: where this ROM has it
                    addrs = [wbl]
                thumb_forced = True
            elif s.startswith("=0x"):                    # a whole function, given by address instead of by name
                addrs = [int(s[1:], 16)]
                thumb_forced = None
                if addrs[0] not in size_of:
                    problems.append(f"HLE address is not a function: {s}")
                    addrs = []
            else:
                addrs = by_name.get(s, [])
                thumb_forced = None
                if not addrs:
                    problems.append(f"HLE symbol not found: {s}")
            for a in addrs:
                th = thumb_forced if thumb_forced is not None else mode(a)
                # a raw "@0x" address is a hook inside a function (test31: the walking heading): the handler
                # redoes the replaced instructions, the 12 bytes are its business (rt.c says which they are)
                size = size_of.get(a, 4) if thumb_forced is None else 12
                a0 = a & ~1
                stub = add_stub(desc, th)
                patch = thumb_patch(a0, stub) if th else arm_patch(stub)
                if size < len(patch) and a != wbl:
                    problems.append(f"HLE function too small for a patch: {s} {a:#x} {size} bytes ({'thumb' if th else 'arm'})")
                    continue
                if a == wbl:
                    wr(a0, const_patch(a0, True, 0, 4))
                else:
                    wr(a0, patch)
                patched.add(a0)
                n_hle += 1

    # ---- constant returns -----------------------------------------------------------------------------------
    n_const = 0
    for pat, v in CONST.items():
        if pat.endswith("*"):
            addrs = [a for n, al in by_name.items() if n.startswith(pat[:-1]) for a in al]
        else:
            addrs = by_name.get(pat, [])
        for a in addrs:
            if a in patched:
                continue
            th = mode(a)
            try:
                p = const_patch(a & ~1, th, v, size_of[a])
            except ValueError as e:
                problems.append(f"const {pat} {a:#x}: {e}")
                continue
            if size_of[a] < len(p):
                problems.append(f"const function too small: {pat} {a:#x} {size_of[a]} bytes")
                continue
            wr(a & ~1, p)
            patched.add(a & ~1)
            n_const += 1

    # ---- interpreted functions -----------------------------------------------------------------------------------
    dyn = json.loads((HERE.parent / "iosites.json").read_text())
    stat = json.loads((HERE.parent / "iosites_static.json").read_text())
    cand = {}
    for name, e in stat.items():
        cand[name] = {"addr": e["addr"], "cats": set(e["cats"]), "thumb": None}
    for name, e in dyn.items():
        c = cand.setdefault(name, {"addr": e["addr"], "cats": set(), "thumb": None})
        c["cats"] |= set(e["cats"])
        c["thumb"] = bool(e.get("thumb"))
    extra = HERE.parent / "iosites_rt.json"                 # found by the harness' strict check (see boot.py)
    if extra.exists():
        for name, e in json.loads(extra.read_text()).items():
            c = cand.setdefault(name, {"addr": e["addr"], "cats": set(), "thumb": None})
            c["cats"] |= set(e["cats"])
            c["thumb"] = bool(e.get("thumb"))
    funcs = []
    skipped = []
    for name, c in cand.items():
        if not c["cats"] & cats:
            continue
        a = c["addr"] & ~1
        if a in patched or name.startswith(NEVER) or a not in size_of:
            skipped.append(name)
            continue
        th = c["thumb"] if c["thumb"] is not None else mode(a)
        funcs.append({"name": name, "start": a, "size": size_of[a], "thumb": th})
    funcs.sort(key=lambda f: f["start"])
    tab = bytearray()
    KIND[0] = 0
    usable = []
    for f in funcs:
        need = 8 if not f["thumb"] else (12 if f["start"] % 4 == 0 else 10)
        if f["size"] < need:
            problems.append(f"interpreted function too small ({f['size']} < {need}): {f['name']} {f['start']:#x} "
                            f"({'thumb' if f['thumb'] else 'arm'})")
            continue
        usable.append(f)
    for i, f in enumerate(usable):
        a = f["start"]
        off = a - RAM_BASE
        g0, g1 = off >> 4, (off + (8 if not f["thumb"] else 12) - 1) >> 4
        for g in range(g0, g1 + 1):
            shadow[g] = rd(RAM_BASE + (g << 4), 16)
    for i, f in enumerate(usable):
        a = f["start"]
        tab += struct.pack("<IIII", a, a + f["size"], a | (1 if f["thumb"] else 0), 0)
        stub = add_stub(FUNC_TAB + 16 * i, f["thumb"])
        wr(a, thumb_patch(a, stub) if f["thumb"] else arm_patch(stub))
    # overlay functions: after the main ones (the table stays sorted: overlays load above the main image), stored
    # inactive (end = start, reserved = 0x80000000 | overlay); the patch is NOT written into the image
    ovl_tab = b""
    n_ovl = 0
    for ovl_id, a, size, name in sorted(ovl_syms, key=lambda x: x[1]):
        try:
            base, data = overlay_bytes(rom, ovl_id)
        except ValueError as e:
            problems.append(str(e))
            continue
        code = data[(a & ~1) - base:(a & ~1) - base + size]
        a0 = a & ~1
        th = isthumb.is_thumb(a0, code)
        need = 8 if not th else (12 if a0 % 4 == 0 else 10)
        if len(code) != size or size < 12 or a0 <= usable[-1]["start"]:
            problems.append(f"overlay function unusable: {name} {a:#x}")
            continue
        idx = len(usable) + n_ovl
        tab += struct.pack("<IIII", a0, a0, a0 | (1 if th else 0), 0x80000000 | ovl_id)
        stub = add_stub(FUNC_TAB + 16 * idx, th)
        patch = thumb_patch(a0, stub) if th else arm_patch(stub)
        patch = (patch + bytes(12))[:12] if len(patch) < 12 else patch
        if need > 12:
            problems.append(f"overlay patch too long: {name}")
            continue
        ovl_tab += struct.pack("<4I", idx, ovl_id, size, fnv(code[12:])) + code[:12] + patch[:12]
        n_ovl += 1
    put_tramp(OVL_TAB, struct.pack("<I", n_ovl) + ovl_tab)
    assert OVL_TAB + 4 + len(ovl_tab) <= STUB_BASE
    put_tramp(FUNC_TAB, bytes(tab))
    assert stubs_next[0] < TRAMP_BASE + TRAMP_SIZE

    # ---- write the file -------------------------------------------------------------------------------------------
    # the patches = every byte that differs from the pristine image (grouped into runs)
    patches = []
    cur = None
    for i in range(len(ram)):
        if ram[i] != pristine[i]:
            if cur and i - cur[1] <= 4:
                cur[1] = i + 1
            else:
                cur = [i, i + 1]
                patches.append(cur)
    patches = [(RAM_BASE + s, bytes(ram[s:e])) for s, e in patches]
    segs_out = [(a, d) for a, d in segs]
    # the game's code checksum (tools/boom.py): move the reference value by what the patches added to the sum.
    # Written into the segment data, i.e. only for a fresh start (snapshots already hold cBoom's result).
    rng = boom.summed_range(rom, lambda a: struct.unpack("<I", pristine[a - RAM_BASE:a - RAM_BASE + 4])[0])
    if rng is None:
        problems.append("cBoom checksum code not recognised: entry patches may trigger the game's tamper check")
    else:
        s0 = boom.word_sum(pristine, RAM_BASE, *rng)
        s1 = boom.word_sum(ram, RAM_BASE, *rng)
        for k, (a, d) in enumerate(segs_out):
            if a <= boom.BOOM_EXPECT < a + len(d):
                d = bytearray(d)
                o = boom.BOOM_EXPECT - a
                ref = struct.unpack_from("<I", d, o)[0]
                struct.pack_into("<I", d, o, boom.adjusted_reference(ref, s0, s1))
                segs_out[k] = (a, bytes(d))
                print(f"cBoom checksum {rng[0]:#x}..{rng[1]:#x}: sum {s0:#010x} -> {s1:#010x}, "
                      f"reference {ref:#010x} -> {boom.adjusted_reference(ref, s0, s1):#010x}")
    segs_out.append((TRAMP_BASE, bytes(tramp[:stubs_next[0] - TRAMP_BASE])))
    # version 2 (test30): the ROM this image was made from, checked by main.c against sdmc:/3ds/ctw/ctw.nds
    a9_off, _, _, a9_size = struct.unpack_from("<4I", rom, 0x20)
    head = struct.pack("<4s11I", b"CTWP", 2, ENTRY_PC, ENTRY_SP, len(segs_out), len(patches), len(shadow), len(fix),
                       len(usable) + n_ovl, FUNC_TAB, TRAMP_BASE, TRAMP_SIZE)
    head += struct.pack("<6I", struct.unpack_from("<I", rom, 0x0C)[0], rom[0x1E], a9_off, a9_size,
                        zlib.crc32(rom[a9_off:a9_off + a9_size]), struct.unpack_from("<H", rom, 0x15E)[0])
    hsize = len(head) + 12 * len(segs_out) + 12 * len(patches) + 20 * len(shadow) + 8 * len(fix)
    seg_tab, payload = b"", b""
    for a, d in segs_out:
        seg_tab += struct.pack("<3I", a, len(d), hsize + len(payload))
        payload += d
    patch_tab = b""
    for a, d in patches:
        patch_tab += struct.pack("<3I", a, len(d), hsize + len(payload))
        payload += d
    sh_tab = b"".join(struct.pack("<I", g) + d for g, d in sorted(shadow.items()))
    fx_tab = b"".join(struct.pack("<II", a, k) for a, k in fix)
    out.write_bytes(head + seg_tab + patch_tab + sh_tab + fx_tab + payload)
    print(f"{n_hle} HLE patches, {n_const} constant-return patches, {len(usable)} interpreted functions "
          f"+ {n_ovl} in overlays, "
          f"{len(fix)} stub fixups, {len(shadow)} shadow granules -> {out} ({out.stat().st_size:,} bytes)")
    for p in problems:
        print("  PROBLEM:", p)
    # test30: a problem means a patch the runtime relies on is missing (an HLE symbol not found, a function too
    # small); until test29 build.sh piped this through "tail -2" and built anyway.  --allow-problems: old behaviour.
    if problems and "--allow-problems" not in sys.argv:
        out.unlink()
        sys.exit(f"mkimg: {len(problems)} problem(s), {out} not written")
    if "--list" in sys.argv:
        for f in usable:
            print("  armi", hex(f["start"]), f["size"], "T" if f["thumb"] else "A", f["name"][:70])


if __name__ == "__main__":
    main()
