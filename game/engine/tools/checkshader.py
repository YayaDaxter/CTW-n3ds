#!/usr/bin/env python3
"""checkshader.py FILE.shbin... - every mapped component of every vertex shader output must be written.

The real PICA200 hangs (the command list never completes) on a draw whose shader leaves a mapped output
component unwritten; emulators accept it.  picasso maps `.out name texcoord0` with all four components.
Only straight-line shaders are understood (no calls/jumps): every instruction up to END counts."""
import struct
import sys


def check(path):
    d = open(path, 'rb').read()
    n = struct.unpack_from('<I', d, 4)[0]
    offs = struct.unpack_from('<%dI' % n, d, 8)
    p = 8 + 4 * n
    assert d[p:p + 4] == b'DVLP', path
    _ver, coff, csz, ooff, ocnt = struct.unpack_from('<IIIII', d, p + 4)
    code = struct.unpack_from('<%dI' % csz, d, p + coff)
    opd = [struct.unpack_from('<I', d, p + ooff + 8 * i)[0] for i in range(ocnt)]
    bad = 0
    for e in offs:
        assert d[e:e + 4] == b'DVLE', path
        mainoff, endoff = struct.unpack_from('<II', d, e + 8)
        ooff2, ocnt2 = struct.unpack_from('<II', d, e + 0x28)
        written = {}
        for w in code[mainoff:endoff]:
            op = w >> 26
            if op in (0x21, 0x22) or 0x24 <= op <= 0x2d:        # nop, end, flow control
                continue
            if op >= 0x30:                                      # madd
                dst, desc = (w >> 24) & 0x1f, w & 0x1f
            else:
                dst, desc = (w >> 21) & 0x1f, w & 0x7f
            if dst < 0x10:
                written[dst] = written.get(dst, 0) | (opd[desc] & 0xf)
        for i in range(ocnt2):
            _typ, reg, mask, _pad = struct.unpack_from('<HHHH', d, e + ooff2 + 8 * i)
            # opdesc mask bits are x=8 y=4 z=2 w=1, the output map mask is x=1 y=2 z=4 w=8
            got = written.get(reg, 0)
            got = ((got & 8) >> 3) | ((got & 4) >> 1) | ((got & 2) << 1) | ((got & 1) << 3)
            if mask & ~got:
                print('%s: output o%d: mapped components %x, written %x  <-- the real GPU hangs' %
                      (path, reg, mask, got))
                bad += 1
    print('%s: %s' % (path, 'outputs ok' if not bad else '%d BAD output(s)' % bad))
    return bad


if __name__ == '__main__':
    sys.exit(1 if sum(check(f) for f in sys.argv[1:]) else 0)
