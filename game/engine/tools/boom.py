"""The game's code checksum ("cBoom") and how to keep it happy after our entry patches.

cBoom::cBoom() (0x020379D0, runs once at start-up) adds up every 32-bit word from the ARM9 entry address
([0x027FFE24], the ROM header copy) up to [0x0216ABEC + 0x70] = 0x02158800 and stores
    [0x0216AC0C] = [0x0216AC0C] - sum
The reference value at 0x0216AC0C (0x3F39C474 in YGXP rev 0) lies outside the summed range.  A non-zero result
makes the game sabotage itself later (cPlayer::Process calls FuckUp() about 75 s into a new game).

Any entry patch in the summed range changes the sum, so the image builders add the same change to the reference
value: then [0x0216AC0C] - sum is exactly what it is for the unmodified game.  Only for a fresh start (a snapshot
taken after cBoom ran already holds the result, not the reference)."""
import struct

import numpy as np

BOOM_FUNC = 0x020379D0
BOOM_EXPECT = 0x0216AC0C
BOOM_END_PTR = 0x0216ABEC + 0x70
HEADER_ENTRY = 0x24                     # ARM9 entry address in the ROM header (copied to 0x027FFE00 at start)
# literal pool of cBoom::cBoom in YGXP rev 0: header copy, end-pointer table, two saved globals, reference value
BOOM_LITERALS = (0x027FFE00, 0x0216ABEC, 0x02000C60, 0x02000C64, 0x0216AC0C)


def summed_range(rom, rd32):
    """(start, end) of the checksummed area, or None when this is not the code we know. rd32(addr) reads the
    pristine image."""
    lits = tuple(rd32(0x02037A3C + 4 * i) for i in range(5))
    if lits != BOOM_LITERALS:
        return None
    start = struct.unpack_from("<I", rom, HEADER_ENTRY)[0]
    end = rd32(BOOM_END_PTR)
    if not (0x02000000 <= start < end <= 0x02400000):
        return None
    return start, end


def word_sum(buf, base, start, end):
    """32-bit wrap-around sum of the words in [start, end) of a buffer that starts at guest address 'base'"""
    a = np.frombuffer(bytes(buf[start - base:end - base]), dtype="<u4")
    return int(a.sum(dtype=np.uint64)) & 0xFFFFFFFF


def adjusted_reference(old_ref, sum_pristine, sum_patched):
    return (old_ref + sum_patched - sum_pristine) & 0xFFFFFFFF
