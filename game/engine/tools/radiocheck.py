"""radiocheck.py ROM : test of the RadioForward / RadioBackward entry patches (extra radio stations), in Unicorn.

A: the pristine game image (no patches at all): call cAudioManager::RadioForward/RadioBackward.
B: the prepared image (build/ctw_prep.bin: all patches, trampolines) + the compiled runtime (rt.c, rt_asm.S ... built
   by rt_build.py): the same call goes patch -> stub -> hle_common_entry -> hle_enter -> radio_step -> rt_resume ->
   StationForward/Back -> the rest of the original function.
For every start state the two must end in the same state (registers the caller may rely on, the stack, the
cWavStream and cAudioManager fields, the calls made to PlaySfx / StopChannel / OS_GetTick).  Then the "handled by
the platform" path (host call 17 answers 1): only the retune timer may change.
PlaySfx, StopChannel and OS_GetTick are mocked by hooks in both runs (they need the sound driver / the timers).
Run after mkimg.py (the prepared image must be current); prints RESULT: PASS or FAIL."""
import struct, sys, itertools
from pathlib import Path
from unicorn import *
from unicorn.arm_const import *
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ds9image import build_segments
import rt_build

rom = Path(sys.argv[1]).read_bytes()
prep = (HERE.parent / "build" / "ctw_prep.bin").read_bytes()
RT_BASE = 0x10000000
SENT = 0x0E000000                    # return address of the test call (ARM)
MGR, WAV = 0x021818E4, 0x021818E4 + 0x29D8
PLAYER, REF, VEH = 0x02340AA0, 0x027E0100, 0x02302000    # the weak reference node in the DTCM, as the game's null reference is
SP0 = 0x023F0000
PLAYSFX, STOPCH, GETTICK = 0x020110B4, 0x0200FDA0, 0x02136358
TICK = 0x123456789                    # what OS_GetTick returns (64 bit)

def make(patched):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.ctl_set_cpu_model(UC_CPU_ARM_946)                 # ARMv5TE like the DS (as tools/boot.py)
    mu.mem_map(0x01FF8000, 0x808000)
    mu.mem_map(0x04000000, 0x10000)
    mu.mem_map(SENT, 0x1000)
    segs, _, _ = build_segments(rom)
    info = {"calls": [], "host": [], "radio_answer": 0, "radio_args": None}
    if not patched:
        for a, d in segs:
            mu.mem_write(a, d)
    else:
        (_m, _v, epc, esp, nseg, npatch, nshadow, nfix, nfuncs, funcs, tb, ts) = struct.unpack_from("<4s11I", prep, 0)
        p = struct.calcsize("<4s11I") + (24 if _v >= 2 else 0)      # version 2: + ROM identity (mkimg.py)
        segs_t = [struct.unpack_from("<3I", prep, p + 12 * i) for i in range(nseg)]; p += 12 * nseg
        patch_t = [struct.unpack_from("<3I", prep, p + 12 * i) for i in range(npatch)]; p += 12 * npatch
        p += 20 * nshadow
        fix_t = [struct.unpack_from("<II", prep, p + 8 * i) for i in range(nfix)]
        for a, n, off in segs_t:
            mu.mem_write(a, prep[off:off + n])
        for a, n, off in patch_t:
            mu.mem_write(a, prep[off:off + n])
        image, syms = rt_build.build()
        mu.mem_map(RT_BASE, 0x01000000)
        mu.mem_write(RT_BASE, image)
        for a, k in fix_t:
            mu.mem_write(a, struct.pack("<I", syms["armi_common_entry"] if k == 0 else syms["hle_common_entry"]))
        info["syms"] = syms

        def on_intr(uc, intno, user):
            pc = uc.reg_read(UC_ARM_REG_PC)
            insn = struct.unpack("<I", uc.mem_read(pc - 4, 4))[0]
            n = insn & 0xFFFF
            if (insn & 0x0FFF0000) != 0x0FFE0000:
                r = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(3)]
                msg = bytes(uc.mem_read(r[0], 80)).split(b"\0")[0] if RT_BASE <= r[0] < RT_BASE + 0x1000000 else b""
                raise RuntimeError(f"exception {intno} at pc {pc:#x} insn {insn:#x} r0-r2 {[hex(x) for x in r]} {msg}")
            r = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(3)]
            info["host"].append(n)
            out0 = out1 = 0
            if n == 1:
                out0 = 768000                       # pal_ticks: game_cycles() = 128000 -> OS tick 1000 -> 1 ms
            elif n == 5:
                out0 = 0xFF
            elif n == 4:
                out0 = 0x3FF
            elif n == 13:                           # pal_log: the handler reports presses without a usable car radio
                info["logs"] = info.get("logs", 0) + 1
            elif n == 17:
                info["radio_args"] = (r[0] - (1 << 32) if r[0] >> 31 else r[0], r[1], r[2])
                out0 = info["radio_answer"]
            uc.reg_write(UC_ARM_REG_R0, out0)
            uc.reg_write(UC_ARM_REG_R1, out1)
        mu.hook_add(UC_HOOK_INTR, on_intr)

    def mock(uc, address, size, user):
        name, ret = user
        regs = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
        sp = uc.reg_read(UC_ARM_REG_SP)
        st = struct.unpack("<3I", uc.mem_read(sp, 12))
        info["calls"].append((name, tuple(regs), st) if name != "OS_GetTick" else (name,))
        lr = uc.reg_read(UC_ARM_REG_LR)
        if name == "OS_GetTick":
            uc.reg_write(UC_ARM_REG_R0, TICK & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_R1, TICK >> 32)
        else:
            uc.reg_write(UC_ARM_REG_R0, ret)
            uc.reg_write(UC_ARM_REG_R1, 0xDEAD0001)
        uc.reg_write(UC_ARM_REG_R2, 0xDEAD0002)
        uc.reg_write(UC_ARM_REG_R3, 0xDEAD0003)
        uc.reg_write(UC_ARM_REG_R12, 0xDEAD000C)
        info["resume"] = lr                              # continue at the return address (as tools/boot.py does)
        uc.emu_stop()
    for name, a, ret in (("PlaySfx", PLAYSFX, 0x77), ("StopChannel", STOPCH, 0), ("OS_GetTick", GETTICK, 0)):
        mu.hook_add(UC_HOOK_CODE, mock, user_data=(name, ret), begin=a, end=a)
    return mu, info

def run(mu, info, fn, st):
    # game state
    mu.mem_write(MGR, bytes(0x2D00))
    wav = bytearray(0x90)
    wav[0x1E] = st["radio_on"]
    wav[0x1F] = st["index"]
    wav[0x20] = st["index"] & 0xFF
    struct.pack_into("<h", wav, 0x22, -1)
    struct.pack_into("<h", wav, 0x24, 0x2B3)
    struct.pack_into("<i", wav, 0x28, st["sfx"])
    struct.pack_into("<II", wav, 0x64, 0x11111111, 0x2)
    struct.pack_into("<I", wav, 0x80, st["in_vehicle"])
    wav[0x84] = 1
    mu.mem_write(WAV, bytes(wav))
    mu.mem_write(MGR + 0x2C67, b"\xff")
    mu.mem_write(0x027E06F4, struct.pack("<II", 0, PLAYER if st["veh"] else 0))
    mu.mem_write(PLAYER + 0x19C, struct.pack("<I", REF))
    mu.mem_write(REF, struct.pack("<I", VEH if st["veh"] else 0))
    mu.mem_write(VEH + 0x417, bytes([st["veh_station"]]))
    mu.mem_write(SP0 - 0x100, bytes([0xA5]) * 0x200)
    mu.reg_write(UC_ARM_REG_CPSR, 0x10 | 0x20)            # user mode, Thumb (before sp/lr: they are banked)
    regs0 = [0xC0DE0000 + i for i in range(13)]
    regs0[0] = MGR
    for i, v in enumerate(regs0):
        mu.reg_write(UC_ARM_REG_R0 + i, v)
    mu.reg_write(UC_ARM_REG_SP, SP0)
    mu.reg_write(UC_ARM_REG_LR, SENT)
    info["calls"].clear(); info["host"].clear(); info["radio_args"] = None
    pc = fn | 1
    try:
        for _ in range(64):
            info["resume"] = None
            mu.emu_start(pc, SENT, count=2_000_000)
            if info["resume"] is None:
                break
            pc = info["resume"]
            cpsr = mu.reg_read(UC_ARM_REG_CPSR)
            mu.reg_write(UC_ARM_REG_CPSR, (cpsr | 0x20) if pc & 1 else (cpsr & ~0x20))
        else:
            return {"error": "too many mock calls"}
    except UcError as e:
        return {"error": f"{e} at pc {mu.reg_read(UC_ARM_REG_PC):#x}"}
    out = {
        "pc": mu.reg_read(UC_ARM_REG_PC), "thumb": bool(mu.reg_read(UC_ARM_REG_CPSR) & 0x20),
        "sp": mu.reg_read(UC_ARM_REG_SP),
        "r4-r11": tuple(mu.reg_read(UC_ARM_REG_R4 + i) for i in range(8)),
        "wav": bytes(mu.mem_read(WAV, 0x90)), "pending": mu.mem_read(MGR + 0x2C67, 1)[0],
        "mgr_rest": bytes(mu.mem_read(MGR, 0x29D8)) + bytes(mu.mem_read(WAV + 0x90, 0x2D00 - 0x29D8 - 0x90 - 1)),
        "stack_above": bytes(mu.mem_read(SP0, 0x100)), "veh_station": mu.mem_read(VEH + 0x417, 1)[0],
        "calls": list(info["calls"]),
    }
    return out

def unpend(b):
    """the manager's bytes without the "station for the car" byte 0x2C67 (the reference run, the unpatched function
    with "not in a vehicle", still copies the unchanged index 4 into it; the handled path leaves it alone)"""
    o = 0x29D8 + (0x2C67 - 0x29D8 - 0x90)
    return b[:o] + b[o + 1:]


A, IA = make(False)
B, IB = make(True)
print("site bytes, pristine -> prepared image:")
for a in (0x020120A0, 0x020120C4):
    print(f"  {a:#010x}: {bytes(A.mem_read(a, 12)).hex()} -> {bytes(B.mem_read(a, 12)).hex()}   "
          f"(next 24 bytes equal: {bytes(A.mem_read(a + 12, 24)) == bytes(B.mem_read(a + 12, 24))})")
for a in (0x020161C4, 0x02016278):
    print(f"  StationForward/Back {a:#010x}: 180 bytes equal: {bytes(A.mem_read(a, 180)) == bytes(B.mem_read(a, 180))}")

FWD, BACK = 0x020120A0, 0x020120C4
n = bad = 0
for fn, index, in_vehicle, radio_on, sfx, veh, veh_station in itertools.product(
        (FWD, BACK), range(0, 6), (0, 1), (0, 1), (-1, 5), (0, 1), (0, 4, 5, 6)):
    st = dict(index=index, in_vehicle=in_vehicle, radio_on=radio_on, sfx=sfx, veh=veh, veh_station=veh_station)
    ra = run(A, IA, fn, st)
    IB["radio_answer"] = 0
    rb = run(B, IB, fn, st)
    n += 1
    if ra != rb or "error" in ra:
        bad += 1
        if bad <= 5:
            print("MISMATCH", "fwd" if fn == FWD else "back", st, ra.get("error"), rb.get("error"))
            for k in ra:
                if ra.get(k) != rb.get(k):
                    print("   ", k, ra.get(k), "!=", rb.get(k))
    # the platform must have been asked exactly when the game's own function would act and the car has a radio
    # the platform is told of every press; it gets the car only when the game's own function would act and the
    # car has a radio
    expect = VEH if (in_vehicle and radio_on and veh and veh_station < 6) else 0
    if IB["radio_args"] != (1 if fn == FWD else -1, index, expect):
        bad += 1
        print("ASK MISMATCH", st, IB["radio_args"])
    # ... and an answer "handled" without a car must not be obeyed
    if not expect:
        IB["radio_answer"] = 1
        rc = run(B, IB, fn, st)
        IB["radio_answer"] = 0
        if rc != ra:
            bad += 1
            print("MISMATCH (answer 1 without a car)", st)
print(f"pass-through: {n} start states, {bad} mismatches ({IB.get('logs', 0)} runtime log lines for presses without a car radio)")
# what the pristine function did, as a sanity check of the test itself
st = dict(index=4, in_vehicle=1, radio_on=1, sfx=5, veh=1, veh_station=4)
ra = run(A, IA, FWD, st)
print("  example (forward from index 4): index ->", ra["wav"][0x20], "pending", ra["pending"], "calls", [c[0] for c in ra["calls"]],
      "returned to", hex(ra["pc"]), "sp", hex(ra["sp"]))
st = dict(index=0, in_vehicle=1, radio_on=1, sfx=5, veh=1, veh_station=0)
ra = run(A, IA, BACK, st)
print("  example (back from index 0): index ->", ra["wav"][0x20], "pending", ra["pending"], "calls", [c[0] for c in ra["calls"]])

# ---- handled by the platform ----------------------------------------------------------------------------------
bad2 = 0
for fn in (FWD, BACK):
    st = dict(index=4, in_vehicle=1, radio_on=1, sfx=-1, veh=1, veh_station=4)
    IB["radio_answer"] = 1
    before_wav = None
    rb = run(B, IB, fn, st)
    if "error" in rb:
        print("ERROR", rb); bad2 += 1; continue
    IB["radio_answer"] = 0
    # reference: the state as set up, untouched
    wav = bytearray(rb["wav"])
    end = struct.unpack_from("<Q", wav, 0x64)[0]
    struct.pack_into("<II", wav, 0x64, 0x11111111, 0x2)
    ref = run(A, IA, fn, dict(st, in_vehicle=0))        # pristine with "not in a vehicle": the function does nothing
    wav_ref = bytearray(ref["wav"]); struct.pack_into("<I", wav_ref, 0x80, 1)
    # "now" as the game computes it: OS_GetTick() * 64 / 33514 ms, with the runtime's OS_GetTick (h_get_tick):
    # (frames * 1120380 + (pal_ticks - vblank_time) / 6) / 128; the first call is in frame 0 at pal_ticks 768000,
    # the second in frame 1 right at its start (the first call's return delivered a VBlank)
    frames = 0 if fn == FWD else 1
    into = 768000 // 6 if fn == FWD else 0
    now = ((frames * 1120380 + into) // 128 * 64) // 0x82EA
    checks = {"wav": bytes(wav) == bytes(wav_ref), "pending": rb["pending"] == 0xFF, "mgr": unpend(rb["mgr_rest"]) == unpend(ref["mgr_rest"]),
              "sp": rb["sp"] == SP0, "pc": rb["pc"] == SENT and not rb["thumb"], "r4-r11": rb["r4-r11"] == ref["r4-r11"],
              "stack": rb["stack_above"] == ref["stack_above"], "calls": rb["calls"] == [], "retune": end == now + 3000,
              "veh": rb["veh_station"] == 4}
    ok = all(checks.values())
    if not ok:
        print("   failed checks:", [k for k, v in checks.items() if not v])
    print(f"handled ({'forward' if fn == FWD else 'back'}): asked {IB['radio_args']}, retune end {end} ms (expected {now + 3000}), "
          f"index stays {rb['wav'][0x20]}, pending {rb['pending']:#x}, game calls {rb['calls']}, host calls {sorted(set(IB['host']))}: "
          f"{'OK' if ok else 'MISMATCH'}")
    bad2 += not ok
print("RESULT:", "PASS" if not bad and not bad2 else "FAIL")
sys.exit(1 if bad or bad2 else 0)
