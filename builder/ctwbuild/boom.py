"""The game's code checksum ("cBoom"), plain Python port of game/engine/tools/boom.py (which uses numpy).

cBoom::cBoom() adds up every 32-bit word from the ARM9 entry address up to [0x0216ABEC + 0x70] and stores
[0x0216AC0C] - sum; a non-zero result makes the game sabotage itself (FuckUp ~75 s into a new game).  Our entry
patches change the sum, so mkimg.py moves the reference word by the same amount.  The recipe carries that word as
one of our literals; recipe.apply recomputes it here and refuses an output whose word does not balance."""
import array
import struct
import sys

BOOM_FUNC = 0x020379D0
BOOM_EXPECT = 0x0216AC0C
BOOM_END_PTR = 0x0216ABEC + 0x70
HEADER_ENTRY = 0x24
BOOM_LITERALS = (0x027FFE00, 0x0216ABEC, 0x02000C60, 0x02000C64, 0x0216AC0C)


def summed_range(rom, rd32):
    """(start, end) of the checksummed area, or None when this is not the code we know"""
    lits = tuple(rd32(0x02037A3C + 4 * i) for i in range(5))
    if lits != BOOM_LITERALS:
        return None
    start = struct.unpack_from("<I", rom, HEADER_ENTRY)[0]
    end = rd32(BOOM_END_PTR)
    if not (0x02000000 <= start < end <= 0x02400000):
        return None
    return start, end


def word_sum(buf, base, start, end):
    """32-bit wrap-around sum of the little-endian words in [start, end) of a buffer that starts at 'base'"""
    a = array.array("I", bytes(buf[start - base:end - base]))
    if array.array("I").itemsize != 4:
        raise RuntimeError("unsigned int is not 32 bits on this Python")
    if sys.byteorder != "little":
        a.byteswap()
    return sum(a) & 0xFFFFFFFF


def adjusted_reference(old_ref, sum_pristine, sum_patched):
    return (old_ref + sum_patched - sum_pristine) & 0xFFFFFFFF
