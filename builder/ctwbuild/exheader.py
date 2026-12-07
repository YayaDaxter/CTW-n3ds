"""Read and check the exheader of our .cia (makerom -target t, NoCrypto NCCH) - standard library only.

CIA: header (0x2020) | cert chain | ticket | TMD | content 0 = the NCCH | meta, each section aligned to 64 bytes.
Ticket / TMD: signature (type 0x10004: 0x100 bytes) padded to 64, then the body: ticket title id at +0x9C, TMD
title id at +0x4C, TMD content chunk 0 at +0xC4+64*0x24 (id, index, type, size u64, SHA-256), all big-endian.
NCCH: header 0x200 ('NCCH' at 0x100, exheader SHA-256 0x160, program id 0x118, flags 0x188..0x18F, ExeFS offset /
size 0x1A0 in 0x200 units; ExeFS: 10 x (name[8], offset, size), SHA-256s from 0xC0 in reverse order, files from
0x200: .code, banner 'CBMD', icon 'SMDH' 0x36C0 bytes, flags at 0x2028), exheader at +0x200:
    0x000 codeset name[8], 0x00D flags, 0x010/0x020/0x030 text/ro/data (address, pages, size), 0x01C stack size,
    0x03C bss size, 0x1C0 save data size
    0x200 program id, 0x20C flag1 (bit 0 L2 cache, bit 1 804 MHz), 0x20D flag2 (New 3DS memory mode, 1 = 124 MB),
          0x20E flag0 (bits 0-1 ideal processor, 2-3 affinity mask), 0x20F priority, 0x210 resource limits (u16),
          0x248 file system access bits (bit 7 DirectSdmc, bit 15 DirectSdmcWrite), 0x250 services (34 x 8 bytes)
    0x370 ARM11 kernel capabilities (28 x u32): 0b11110 = SVC mask (bits 24-26 index, 0-23 one bit per SVC),
          0b111111110 = kernel flags (bits 8-11 memory type, bit 13 access to core 2)
There is no CPU-id range in a 3DS exheader (the 0b1110 'thread priority / CPU id' descriptor is the Switch's
format; on the 3DS 0b1110 is interrupt info).  What a thread may use beyond core 0/1 is the core-2 kernel flag
(bit 13); core 3 has no field of its own, so a thread on core 3 is checked only on the console (trace lines).

The data segment the loader maps: data address .. data address + data size + bss, rounded up to a page.  It must
cover the DS address range the ELF reserves (.dsram NOLOAD up to 0x02800000 in ds.ld), which makerom takes from
the RW PT_LOAD's memsz - filesz (checked here against the ELF, so the linker script needs no change)."""
import hashlib
import struct

NO_CRYPTO = 0x04
SVC_NEEDED = {0x01: "ControlMemory", 0x08: "CreateThread", 0x27: "DuplicateHandle",
              0x54: "FlushProcessDataCache", 0x70: "ControlProcessMemory", 0x7B: "Backdoor"}
SVC_MAX = 0x7F          # the kernel's per-process SVC mask: 0x00..0x7F (console test34b/c: 0x80/0x94 -> HOME ErrDisp)
SAVE_SIZE = 4 << 20     # ctw.rsf SaveDataSize (2026-12-05): the title's own save archive (save:/ctw.sav 0x80000,
                        # ctw_backup.sav, ctw_backup_old.sav, settings.txt) - the product keeps no save on the SD card
SERVICES_NEEDED = ("APT:U", "gsp::Gpu", "hid:USER", "ir:rst", "fs:USER", "dsp::DSP", "cfg:u", "ptm:u", "ptm:sysm")


class ExheaderError(Exception):
    pass


def _align(x):
    return (x + 63) & ~63


def _sig_body(blob):
    """offset of the body after a signature (type 0x10000-0x10005: RSA-4096/2048, ECDSA; plus padding to 64)"""
    kind, = struct.unpack_from(">I", blob, 0)
    size = {0x10000: 0x200, 0x10001: 0x100, 0x10002: 0x3C, 0x10003: 0x200, 0x10004: 0x100, 0x10005: 0x3C}.get(kind)
    if size is None:
        raise ExheaderError(f"unknown signature type {kind:#x}")
    return _align(4 + size)


def cia_parts(data):
    """(ticket title id, TMD title id, content 0 SHA-256 from the TMD, the NCCH) of a CIA (3dbrew CIA/Ticket/TMD)"""
    hsize, _, _, cert, tik, tmd, _, csize = struct.unpack_from("<IHHIIIIQ", data, 0)
    o_tik = _align(hsize) + _align(cert)
    o_tmd = o_tik + _align(tik)
    off = o_tmd + _align(tmd)
    t = data[o_tik:o_tik + tik]
    tik_id = t[_sig_body(t) + 0x9C:_sig_body(t) + 0xA4]
    m = data[o_tmd:o_tmd + tmd]
    b = _sig_body(m)
    tmd_id = m[b + 0x4C:b + 0x54]
    rec = b + 0xC4 + 64 * 0x24                          # header 0xC4, 64 content info records, then content chunks
    _, _, _, size = struct.unpack_from(">IHHQ", m, rec)
    n = data[off:off + csize]
    if n[0x100:0x104] != b"NCCH":
        raise ExheaderError("content 0 of the CIA is not an NCCH")
    return (int.from_bytes(tik_id, "big"), int.from_bytes(tmd_id, "big"), size, m[rec + 16:rec + 48], n)


def ncch_of_cia(data):
    """the NCCH (content 0) of a CIA"""
    return cia_parts(data)[4]


def exefs_files(n):
    """{name: bytes} of the NCCH's ExeFS, each checked against its SHA-256 in the ExeFS header"""
    off, size = (x * 0x200 for x in struct.unpack_from("<II", n, 0x1A0))
    ex = n[off:off + size]
    files = {}
    for i in range(10):
        name, foff, fsize = struct.unpack_from("<8sII", ex, 16 * i)
        name = name.rstrip(b"\0").decode("ascii", "replace")
        if not name:
            continue
        f = ex[0x200 + foff:0x200 + foff + fsize]
        if hashlib.sha256(f).digest() != ex[0xC0 + 32 * (9 - i):0xC0 + 32 * (10 - i)]:
            raise ExheaderError(f"ExeFS file {name}: SHA-256 does not match the ExeFS header")
        files[name] = f
    return files


def parse(data):
    """dict of the exheader fields we check (data: a .cia or an .cxi/.app NCCH)"""
    cia = None
    if data[0x100:0x104] == b"NCCH":
        n = data
    else:
        tik_id, tmd_id, csize, chash, n = cia_parts(data)
        cia = {"ticket_id": tik_id, "tmd_id": tmd_id, "content_ok": csize == len(n)
               and hashlib.sha256(n).digest() == chash}
    flags = n[0x188:0x190]
    exefs = exefs_files(n)
    icon, banner = exefs.get("icon", b""), exefs.get("banner", b"")
    e = n[0x200:0x600]
    seg = {}
    for name, o in (("text", 0x10), ("ro", 0x20), ("data", 0x30)):
        addr, pages, size = struct.unpack_from("<III", e, o)
        seg[name] = (addr, size)
    bss, = struct.unpack_from("<I", e, 0x3C)
    svcs, kflags, other = set(), None, []
    for i in range(28):
        v, = struct.unpack_from("<I", e, 0x370 + 4 * i)
        if v == 0xFFFFFFFF:
            continue
        if v >> 27 == 0b11110:
            idx = v >> 24 & 7
            svcs |= {24 * idx + b for b in range(24) if v >> b & 1}
        elif v >> 23 == 0b111111110:
            kflags = v
        else:
            other.append(v)
    fs_bits, = struct.unpack_from("<Q", e, 0x248)
    return {
        "nocrypto": bool(flags[7] & NO_CRYPTO),
        "program_id": struct.unpack_from("<Q", n, 0x118)[0],
        "name": e[:8].rstrip(b"\0").decode("ascii", "replace"),
        "text": seg["text"], "ro": seg["ro"], "data": seg["data"], "bss": bss,
        "data_end": (seg["data"][0] + seg["data"][1] + bss + 0xFFF) & ~0xFFF,
        "stack": struct.unpack_from("<I", e, 0x1C)[0],
        "save_size": struct.unpack_from("<Q", e, 0x1C0)[0],
        "l2": bool(e[0x20C] & 1), "mhz804": bool(e[0x20C] & 2), "n3ds_mode": e[0x20D] & 15,
        "ideal": e[0x20E] & 3, "affinity": e[0x20E] >> 2 & 3, "priority": e[0x20F],
        "max_cpu": struct.unpack_from("<H", e, 0x210)[0],
        "fs_bits": fs_bits & 0xFFFFFFFFFFFFFF,
        "services": [e[0x250 + 8 * i:0x258 + 8 * i].rstrip(b"\0").decode("ascii", "replace")
                     for i in range(34) if e[0x250 + 8 * i]],
        "svcs": svcs, "kernel_flags": kflags, "other_caps": other,
        "cia": cia, "exheader_hash_ok": hashlib.sha256(e).digest() == n[0x160:0x180],
        "exefs": sorted(exefs), "icon_ok": len(icon) == 0x36C0 and icon[:4] == b"SMDH",
        "smdh_flags": struct.unpack_from("<I", icon, 0x2028)[0] if len(icon) == 0x36C0 else None,
        "banner_ok": banner[:4] == b"CBMD",
    }


def elf_loads(path):
    """[(vaddr, filesz, memsz, flags)] of the PT_LOAD segments of an ARM ELF"""
    with open(path, "rb") as f:
        d = f.read()
    if d[:4] != b"\x7fELF" or d[4] != 1:
        raise ExheaderError(f"{path} is not an ELF32 file")
    phoff, = struct.unpack_from("<I", d, 0x1C)
    phentsize, phnum = struct.unpack_from("<HH", d, 0x2A)
    out = []
    for i in range(phnum):
        p_type, _, vaddr, _, filesz, memsz, pflags, _ = struct.unpack_from("<8I", d, phoff + i * phentsize)
        if p_type == 1:
            out.append((vaddr, filesz, memsz, pflags))
    return out


def check(info, elf=None, end=None, program_id=None, extra_svcs=()):
    """list of problems (empty = ok)"""
    bad = []

    def need(cond, msg):
        if not cond:
            bad.append(msg)

    need(info["nocrypto"], "the NCCH is encrypted (expected NoCrypto)")
    need(info["exheader_hash_ok"], "the exheader's SHA-256 in the NCCH header does not match")
    if info["cia"] is not None:
        c = info["cia"]
        need(c["content_ok"], "content 0: size or SHA-256 differs from the TMD")
        need(c["ticket_id"] == c["tmd_id"] == info["program_id"],
             f"title ids differ: ticket {c['ticket_id']:016X}, TMD {c['tmd_id']:016X}, NCCH {info['program_id']:016X}")
    need(".code" in info["exefs"], "no .code in the ExeFS")
    need(info["icon_ok"], "no SMDH icon in the ExeFS (the HOME menu shows no icon/title)")
    need(info["smdh_flags"] is not None and info["smdh_flags"] & 0x1001 == 0x1001,
         "SMDH flags lack 'visible' or 'New 3DS'")
    need(info["banner_ok"], "no CBMD banner in the ExeFS")
    if program_id is not None:
        need(info["program_id"] == program_id, f"program id {info['program_id']:016X}, expected {program_id:016X}")
    if elf:
        loads = elf_loads(elf)
        need(len(loads) == 3, f"{len(loads)} PT_LOAD segments in the ELF (expected code, rodata, data)")
        if len(loads) == 3:
            for name, (vaddr, filesz, memsz, _) in zip(("text", "ro", "data"), loads):
                need(info[name] == (vaddr, filesz),
                     f"{name} {info[name][0]:08X}+{info[name][1]:X}, ELF {vaddr:08X}+{filesz:X}")
            vaddr, filesz, memsz, _ = loads[2]
            need(info["data_end"] == (vaddr + memsz + 0xFFF) & ~0xFFF,
                 f"data+bss end {info['data_end']:08X}, ELF RW segment ends {vaddr + memsz:08X}")
    if end is not None:
        need(info["data_end"] == end, f"data+bss end {info['data_end']:08X}, expected {end:08X}")
    need(info["n3ds_mode"] == 1, f"New 3DS memory mode {info['n3ds_mode']} (expected 1 = 124 MB)")
    need(info["mhz804"], "not 804 MHz")
    need(info["l2"], "L2 cache off")
    need(info["kernel_flags"] is not None and info["kernel_flags"] >> 13 & 1, "no access to core 2 (kernel flags)")
    need(info["kernel_flags"] is not None and info["kernel_flags"] >> 8 & 15 == 1, "memory type is not Application")
    need(info["max_cpu"] >= 0x19, f"max CPU time {info['max_cpu']:#x} (APT_SetAppCpuTimeLimit(80) needs it)")
    for svc, name in list(SVC_NEEDED.items()) + [(s, f"svc {s:#x}") for s in extra_svcs]:
        need(svc in info["svcs"], f"SVC {svc:#04x} {name} not allowed")
    over = sorted(s for s in info["svcs"] if s > SVC_MAX)
    need(not over, "SVCs above 0x7F in the mask (the console's HOME menu cannot launch it): " +
         ", ".join(f"{s:#x}" for s in over))
    for s in SERVICES_NEEDED:
        need(s in info["services"], f"service {s} not allowed")
    need(info["fs_bits"] >> 7 & 1 and info["fs_bits"] >> 15 & 1, "no DirectSdmc + DirectSdmcWrite")
    need(info["stack"] >= 0x4000, f"stack {info['stack']:#x} < 0x4000")
    need(info["save_size"] == SAVE_SIZE,
         f"save data size {info['save_size']:#x} bytes, expected {SAVE_SIZE:#x} (ctw.rsf SystemControlInfo/SaveDataSize)")
    return bad


def describe(info):
    t, r, d = info["text"], info["ro"], info["data"]
    return "\n".join([
        f"title {info['program_id']:016X} '{info['name']}', {'NoCrypto' if info['nocrypto'] else 'encrypted'}",
        f"text {t[0]:08X}+{t[1]:X}  ro {r[0]:08X}+{r[1]:X}  data {d[0]:08X}+{d[1]:X}  bss {info['bss']:X}"
        f"  -> mapped to {info['data_end']:08X}",
        f"New 3DS mode {info['n3ds_mode']} (1 = 124 MB), {'804' if info['mhz804'] else '268'} MHz, "
        f"L2 {'on' if info['l2'] else 'off'}, ideal core {info['ideal']}, affinity {info['affinity']}, "
        f"core 2 {'yes' if info['kernel_flags'] and info['kernel_flags'] >> 13 & 1 else 'no'}, "
        f"max CPU {info['max_cpu']:#x}, priority {info['priority']}, stack {info['stack']:#x}, "
        f"save {info['save_size']} bytes",
        f"SVCs {len(info['svcs'])} incl. " + ", ".join(f"{s:#x}" for s in sorted(info["svcs"]) if s >= 0x70),
        f"services {len(info['services'])}: " + " ".join(info["services"]),
        f"ExeFS {' '.join(info['exefs'])}; SMDH flags "
        + (f"{info['smdh_flags']:#x}" if info["smdh_flags"] is not None else "none")
        + f", banner {'CBMD' if info['banner_ok'] else 'missing'}"
        + ("" if info["cia"] is None else
           f"; ticket/TMD {info['cia']['ticket_id']:016X}, content hash {'ok' if info['cia']['content_ok'] else 'BAD'}"),
    ])
