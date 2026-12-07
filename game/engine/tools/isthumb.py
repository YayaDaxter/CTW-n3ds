"""Guess whether a main-binary function is ARM or Thumb code.  usage (self test): isthumb.py ROM"""
import json
import sys
from pathlib import Path

from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB

_arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
_thb = Cs(CS_ARCH_ARM, CS_MODE_THUMB)


def _decoded(cs, addr, data):
    n = 0
    nbranch = 0
    for i in cs.disasm(data, addr):
        n += i.size
        if i.mnemonic.startswith(("bl", "b ", "bx", "pop", "ldm", "push", "stm")):
            nbranch += 1
    return n, nbranch


def is_thumb(addr, data):
    """data = function bytes (literal pool included)"""
    if addr % 4:
        return True
    if len(data) % 4:
        return True
    # ARM: first word condition field is almost always 'always' (0xE) for compiled code
    w0 = int.from_bytes(data[:4], "little")
    arm_ok = (w0 >> 28) in (0xE, 0xF) or (w0 >> 28) <= 0xD
    na, _ = _decoded(_arm, addr, data)
    nt, _ = _decoded(_thb, addr, data)
    # all-always-condition ratio among decoded ARM words (compiled ARM code uses cond=always mostly)
    words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
    always = sum(1 for w in words if (w >> 28) == 0xE) / max(len(words), 1)
    # compiled ARM code is mostly unconditional (cond nibble 0xE); Thumb code read as ARM words is not
    return not (always >= 0.5)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    from ds9image import build_segments
    rom = Path(sys.argv[1]).read_bytes()
    segs, _, _ = build_segments(rom)

    def read(a, n):
        for b, d in segs:
            if b <= a < b + len(d):
                return d[a - b:a - b + n]
    size_of = {}
    import csv
    for r in csv.DictReader(open(here.parents[1] / "ctw-native-pica" / "symbols.csv")):
        if r["bank"] == "main" and not r["symbol"].startswith("."):
            size_of[int(r["address"], 16)] = int(r["bytes"])
    dyn = json.loads((here.parent / "iosites.json").read_text())
    bad = 0
    for name, e in dyn.items():
        a = e["addr"]
        g = is_thumb(a, read(a, size_of[a]))
        if g != bool(e["thumb"]):
            bad += 1
            print("MISMATCH", hex(a), "truth", e["thumb"], "guess", g, name[:60])
    print(f"{len(dyn)} known functions, {bad} mismatches")
