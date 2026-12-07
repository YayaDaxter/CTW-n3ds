/* armi.c - ARMv5TE user-mode interpreter (ARM + Thumb) for guest functions that touch DS hardware registers. */
#include "armi.h"

ArmiConfig armi_cfg;


typedef struct Cpu {
    u32 r[16];             /* r[15] is not used; pc is kept separately */
    u32 pc;                /* address of the instruction being executed */
    u32 n, z, c, v;
    u32 thumb;
    const ArmiFunc *cur;
    u32 stack_low;         /* lowest legal sp (0 = not checked; interpreted code runs on the real guest stack) */
} Cpu;

#define IS_IO(a) (((a) >> 24) == 4u)

static inline u32 popcnt(u32 x)
{
    x = x - ((x >> 1) & 0x55555555u);
    x = (x & 0x33333333u) + ((x >> 2) & 0x33333333u);
    x = (x + (x >> 4)) & 0x0F0F0F0Fu;
    return (x * 0x01010101u) >> 24;
}

/* ---- code fetch (entry patches are hidden behind the shadow copy) --------------------------------------- */
static inline u32 fetch16(u32 a)
{
    u32 off = a - ARMI_RAM_BASE;
    if (off < ARMI_RAM_SIZE && armi_cfg.shadow_flags[off >> 4])
        return *(const u16 *)(armi_cfg.shadow_mem + off);
    return *(const u16 *)a;
}

static inline u32 fetch32(u32 a)
{
    u32 off = a - ARMI_RAM_BASE;
    if (off < ARMI_RAM_SIZE && armi_cfg.shadow_flags[off >> 4])
        return *(const u32 *)(armi_cfg.shadow_mem + off);
    return *(const u32 *)a;
}

/* ---- host stack blocks (used by armi_common_entry in armi_asm.S) ---------------------------------------- */
u32 *armi_free;
u32 armi_pool_stat[2];                     /* [0] blocks in use, [1] peak (updated by the assembly) */

void armi_pool_init(void *mem, u32 size)
{
    u8 *base = (u8 *)(((u32)mem + 7) & ~7u);
    u32 n = (size - (u32)(base - (u8 *)mem)) / ARMI_BLOCK_SIZE;
    armi_free = 0;
    for (int i = (int)n - 1; i >= 0; i--) {
        u32 *b = (u32 *)(base + (u32)i * ARMI_BLOCK_SIZE);
        *b = (u32)armi_free;
        armi_free = b;
    }
    armi_pool_stat[0] = armi_pool_stat[1] = 0;
}

/* ---- function table ------------------------------------------------------------------------------------- */
void armi_index(void)
{
    for (u32 i = 0; i < ARMI_RAM_SIZE / 16; i++)
        armi_cfg.entry_bits[i] = 0;
    for (u32 i = 0; i < armi_cfg.nfuncs; i++) {
        if (armi_cfg.funcs[i].end == armi_cfg.funcs[i].start)
            continue;                                       /* an overlay function that is not loaded (rt.c) */
        u32 off = armi_cfg.funcs[i].start - ARMI_RAM_BASE;
        armi_cfg.entry_bits[off >> 4] |= (u8)(1u << ((off >> 1) & 7));
    }
}

static inline int is_entry(u32 a)
{
    u32 off = a - ARMI_RAM_BASE;
    if (off >= ARMI_RAM_SIZE)
        return 0;
    return (armi_cfg.entry_bits[off >> 4] >> ((off >> 1) & 7)) & 1;
}

const ArmiFunc *armi_find_containing(u32 addr)
{
    u32 lo = 0, hi = armi_cfg.nfuncs;
    while (lo < hi) {
        u32 mid = (lo + hi) >> 1;
        if (armi_cfg.funcs[mid].start <= addr)
            lo = mid + 1;
        else
            hi = mid;
    }
    if (lo == 0)
        return 0;
    const ArmiFunc *f = &armi_cfg.funcs[lo - 1];
    return addr < f->end ? f : 0;
}

/* ---- memory access -------------------------------------------------------------------------------------- */
static inline u32 ld32(u32 a)
{
    if (IS_IO(a))
        return armi_io_read(a, 4);
    u32 v = *(const u32 *)(a & ~3u);
    unsigned rot = (a & 3u) * 8;
    return rot ? (v >> rot) | (v << (32 - rot)) : v;
}

static inline u32 ld16(u32 a)
{
    if (IS_IO(a))
        return armi_io_read(a, 2);
    return *(const u16 *)(a & ~1u);
}

static inline u32 ld8(u32 a)
{
    if (IS_IO(a))
        return armi_io_read(a, 1);
    return *(const u8 *)a;
}

static inline void st32(u32 a, u32 v)
{
    if (IS_IO(a))
        armi_io_write(a, v, 4);
    else
        *(u32 *)(a & ~3u) = v;
}

static inline void st16(u32 a, u32 v)
{
    if (IS_IO(a))
        armi_io_write(a, v & 0xFFFF, 2);
    else
        *(u16 *)(a & ~1u) = (u16)v;
}

static inline void st8(u32 a, u32 v)
{
    if (IS_IO(a))
        armi_io_write(a, v & 0xFF, 1);
    else
        *(u8 *)a = (u8)v;
}

/* ---- flags / arithmetic --------------------------------------------------------------------------------- */
static inline u32 add_f(Cpu *c, u32 a, u32 b, u32 cin, int set)
{
    u64 t = (u64)a + b + cin;
    u32 res = (u32)t;
    if (set) {
        c->n = res >> 31;
        c->z = res == 0;
        c->c = (u32)(t >> 32);
        c->v = ((a ^ res) & (b ^ res)) >> 31;
    }
    return res;
}

static inline u32 sub_f(Cpu *c, u32 a, u32 b, u32 cin, int set)   /* a - b - (1 - cin) */
{
    return add_f(c, a, ~b, cin, set);
}

static inline void nz(Cpu *c, u32 res)
{
    c->n = res >> 31;
    c->z = res == 0;
}

static inline u32 ror32(u32 x, u32 n)
{
    n &= 31;
    return n ? (x >> n) | (x << (32 - n)) : x;
}

static int cond_pass(const Cpu *c, u32 cond)
{
    switch (cond) {
    case 0: return c->z;
    case 1: return !c->z;
    case 2: return c->c;
    case 3: return !c->c;
    case 4: return c->n;
    case 5: return !c->n;
    case 6: return c->v;
    case 7: return !c->v;
    case 8: return c->c && !c->z;
    case 9: return !c->c || c->z;
    case 10: return c->n == c->v;
    case 11: return c->n != c->v;
    case 12: return !c->z && c->n == c->v;
    case 13: return c->z || c->n != c->v;
    default: return 1;
    }
}

/* ---- control transfer ----------------------------------------------------------------------------------- */
static void native_call(Cpu *c, u32 target)
{
    c->r[15] = 0;
    armi_call_native(c->r, target);
}

/* leave the current function by a call (retaddr valid) or by a jump (retaddr == 0, lr kept) */
static void transfer(Cpu *c, u32 target, u32 retaddr, u32 ret_thumb)
{
    u32 a = target & ~1u;
    if (retaddr) {
        c->r[14] = retaddr | ret_thumb;
        if (is_entry(a)) {
            c->cur = armi_find_containing(a);
            c->pc = a;
            c->thumb = target & 1;
            return;
        }
        native_call(c, target);
        c->pc = retaddr;
        c->thumb = ret_thumb;
        return;
    }
    /* jump */
    if (a == ARMI_RET_MAGIC) {
        c->pc = a;
        return;
    }
    if (a >= c->cur->start && a < c->cur->end) {           /* stays inside the function */
        c->pc = a;
        c->thumb = target & 1;
        return;
    }
    const ArmiFunc *f = armi_find_containing(a);
    if (f) {                                                /* tail call / return into another interpreted function */
        c->cur = f;
        c->pc = a;
        c->thumb = target & 1;
        return;
    }
    native_call(c, target);                                 /* tail call into native code: return to our caller */
    u32 lr = c->r[14];
    c->pc = lr & ~1u;
    c->thumb = lr & 1;
    c->cur = armi_find_containing(c->pc & ~1u) ? armi_find_containing(c->pc & ~1u) : c->cur;
}

static inline void bx(Cpu *c, u32 t)
{
    transfer(c, t, 0, 0);
}

static void check_sp(Cpu *c, u32 pc, u32 op)
{
    if (c->r[13] < c->stack_low)
        armi_fatal("virtual stack overflow", pc, op);
}

/* ---- ARM: shifter operand ------------------------------------------------------------------------------- */
static u32 arm_shift(Cpu *c, u32 insn, u32 pc, u32 *carry)
{
    u32 rm = insn & 15;
    u32 type = (insn >> 5) & 3;
    u32 val = rm == 15 ? pc + 8 : c->r[rm];
    u32 amt;
    *carry = c->c;
    if (insn & 0x10) {                           /* shift by register */
        if (rm == 15)
            val = pc + 12;
        amt = c->r[(insn >> 8) & 15] & 0xFF;
        if (amt == 0)
            return val;
        switch (type) {
        case 0:
            if (amt < 32) { *carry = (val >> (32 - amt)) & 1; return val << amt; }
            *carry = amt == 32 ? (val & 1) : 0;
            return 0;
        case 1:
            if (amt < 32) { *carry = (val >> (amt - 1)) & 1; return val >> amt; }
            *carry = amt == 32 ? (val >> 31) : 0;
            return 0;
        case 2:
            if (amt < 32) { *carry = (val >> (amt - 1)) & 1; return (u32)((s32)val >> amt); }
            *carry = val >> 31;
            return (u32)((s32)val >> 31);
        default:
            amt &= 31;
            if (amt == 0) { *carry = val >> 31; return val; }
            *carry = (val >> (amt - 1)) & 1;
            return ror32(val, amt);
        }
    }
    amt = (insn >> 7) & 31;
    switch (type) {
    case 0:
        if (amt == 0)
            return val;
        *carry = (val >> (32 - amt)) & 1;
        return val << amt;
    case 1:
        if (amt == 0) { *carry = val >> 31; return 0; }
        *carry = (val >> (amt - 1)) & 1;
        return val >> amt;
    case 2:
        if (amt == 0) { *carry = val >> 31; return (u32)((s32)val >> 31); }
        *carry = (val >> (amt - 1)) & 1;
        return (u32)((s32)val >> amt);
    default:
        if (amt == 0) {                           /* RRX */
            *carry = val & 1;
            return (c->c << 31) | (val >> 1);
        }
        *carry = (val >> (amt - 1)) & 1;
        return ror32(val, amt);
    }
}

static inline s32 sx16(u32 v, int hi)
{
    return hi ? (s32)v >> 16 : (s16)v;
}

/* ---- ARM instruction ------------------------------------------------------------------------------------ */
static void step_arm(Cpu *c)
{
    u32 pc = c->pc;
    u32 insn = fetch32(pc);
    u32 *r = c->r;
    u32 cond = insn >> 28;
    c->pc = pc + 4;                                 /* default: fall through */

    if (cond == 15) {
        if ((insn & 0x0E000000) == 0x0A000000) {    /* BLX imm */
            u32 off = (u32)((s32)(insn << 8) >> 6) + ((insn >> 23) & 2);
            transfer(c, (pc + 8 + off) | 1, pc + 4, 0);
            return;
        }
        if ((insn & 0x0D70F000) == 0x0550F000)      /* PLD */
            return;
        armi_fatal("ARM unconditional opcode", pc, insn);
        return;
    }
    if (!cond_pass(c, cond))
        return;

    switch ((insn >> 25) & 7) {
    case 0:
    case 1: {
        int imm = (insn >> 25) & 1;
        if (!imm && (insn & 0x90) == 0x90) {        /* multiplies, swap, halfword transfers */
            u32 sh = (insn >> 5) & 3;
            if (sh == 0) {
                if ((insn & 0x0FC000F0) == 0x00000090) {          /* MUL/MLA */
                    u32 rd = (insn >> 16) & 15, rn = (insn >> 12) & 15, rs = (insn >> 8) & 15, rm = insn & 15;
                    u32 res = r[rm] * r[rs];
                    if (insn & 0x00200000)
                        res += r[rn];
                    r[rd] = res;
                    if (insn & 0x00100000)
                        nz(c, res);
                    return;
                }
                if ((insn & 0x0F8000F0) == 0x00800090) {          /* UMULL/UMLAL/SMULL/SMLAL */
                    u32 rdhi = (insn >> 16) & 15, rdlo = (insn >> 12) & 15, rs = (insn >> 8) & 15, rm = insn & 15;
                    u64 res;
                    if (insn & 0x00400000)
                        res = (u64)((s64)(s32)r[rm] * (s64)(s32)r[rs]);
                    else
                        res = (u64)r[rm] * (u64)r[rs];
                    if (insn & 0x00200000)
                        res += ((u64)r[rdhi] << 32) | r[rdlo];
                    r[rdlo] = (u32)res;
                    r[rdhi] = (u32)(res >> 32);
                    if (insn & 0x00100000) {
                        c->n = (u32)(res >> 63);
                        c->z = res == 0;
                    }
                    return;
                }
                if ((insn & 0x0FB00FF0) == 0x01000090) {          /* SWP/SWPB */
                    u32 rn = (insn >> 16) & 15, rd = (insn >> 12) & 15, rm = insn & 15;
                    u32 a = r[rn];
                    u32 old, nv = r[rm];
                    if (insn & 0x00400000) { old = ld8(a); st8(a, nv); }
                    else { old = ld32(a); st32(a, nv); }
                    r[rd] = old;
                    return;
                }
                armi_fatal("ARM multiply class", pc, insn);
                return;
            }
            /* halfword / signed / doubleword transfers */
            u32 rn = (insn >> 16) & 15, rd = (insn >> 12) & 15;
            u32 off = (insn & 0x00400000) ? (((insn >> 4) & 0xF0) | (insn & 15)) : r[insn & 15];
            u32 base = rn == 15 ? pc + 8 : r[rn];
            u32 a = (insn & 0x01000000) ? ((insn & 0x00800000) ? base + off : base - off) : base;
            u32 wb = (insn & 0x00800000) ? base + off : base - off;
            int load = (insn >> 20) & 1;
            int writeback = !(insn & 0x01000000) || (insn & 0x00200000);
            if (!load && sh >= 2) {                    /* LDRD (sh=2) / STRD (sh=3) with L=0 */
                if (sh == 2) {
                    r[rd] = ld32(a);
                    r[rd + 1] = ld32(a + 4);
                } else {
                    st32(a, r[rd]);
                    st32(a + 4, r[rd + 1]);
                }
                if (writeback)
                    r[rn] = wb;
            } else if (load) {
                u32 v;
                if (sh == 1)      v = ld16(a);
                else if (sh == 2) v = (u32)(s32)(s8)ld8(a);
                else              v = (u32)(s32)(s16)ld16(a);
                if (writeback && rn != rd)
                    r[rn] = wb;
                r[rd] = v;
            } else {
                st16(a, r[rd]);
                if (writeback)
                    r[rn] = wb;
            }
            return;
        }
        if (!imm && (insn & 0x0F900000) == 0x01000000) {  /* miscellaneous (TST..CMN encodings without S) */
            u32 op = (insn >> 4) & 15;
            if ((insn & 0x0FFFFFF0) == 0x012FFF10) {       /* BX */
                bx(c, r[insn & 15]);
                return;
            }
            if ((insn & 0x0FFFFFF0) == 0x012FFF30) {       /* BLX reg */
                u32 t = r[insn & 15];
                transfer(c, t, pc + 4, 0);
                return;
            }
            if ((insn & 0x0FFF0FF0) == 0x016F0F10) {       /* CLZ */
                u32 v = r[insn & 15];
                r[(insn >> 12) & 15] = v ? (u32)__builtin_clz(v) : 32;
                return;
            }
            if ((insn & 0x0F900FF0) == 0x01000050) {       /* QADD/QSUB/QDADD/QDSUB */
                u32 rd = (insn >> 12) & 15, rn = (insn >> 16) & 15, rm = insn & 15;
                s64 a = (s32)r[rm], b = (s32)r[rn];
                if (insn & 0x00400000) {                   /* doubled operand */
                    b *= 2;
                    if (b > 0x7FFFFFFF) b = 0x7FFFFFFF;
                    if (b < -0x80000000LL) b = -0x80000000LL;
                }
                s64 res = (insn & 0x00200000) ? a - b : a + b;
                if (res > 0x7FFFFFFF) res = 0x7FFFFFFF;
                if (res < -0x80000000LL) res = -0x80000000LL;
                r[rd] = (u32)res;
                return;
            }
            if (op >= 8 && (insn & 0x0F900090) == 0x01000080) {   /* SMLAxy/SMLAWy/SMULWy/SMLALxy/SMULxy */
                u32 rd = (insn >> 16) & 15, rn = (insn >> 12) & 15, rs = (insn >> 8) & 15, rm = insn & 15;
                u32 y = (insn >> 6) & 1, x = (insn >> 5) & 1;
                u32 kind = (insn >> 21) & 3;
                s64 prod;
                switch (kind) {
                case 0:                                        /* SMLAxy */
                    prod = (s64)sx16(r[rm], x) * sx16(r[rs], y) + (s32)r[rn];
                    r[rd] = (u32)prod;
                    return;
                case 1:                                        /* SMLAWy / SMULWy */
                    prod = ((s64)(s32)r[rm] * sx16(r[rs], y)) >> 16;
                    if (!x)
                        prod += (s32)r[rn];
                    r[rd] = (u32)prod;
                    return;
                case 2: {                                      /* SMLALxy */
                    s64 acc = (s64)(((u64)r[rd] << 32) | r[rn]);
                    acc += (s64)sx16(r[rm], x) * sx16(r[rs], y);
                    r[rn] = (u32)acc;
                    r[rd] = (u32)((u64)acc >> 32);
                    return;
                }
                default:                                       /* SMULxy */
                    r[rd] = (u32)((s64)sx16(r[rm], x) * sx16(r[rs], y));
                    return;
                }
            }
            if ((insn & 0x0FB0FFF0) == 0x0100F000) {       /* MRS rd (not used in user code) */
                armi_fatal("MRS", pc, insn);
                return;
            }
            if ((insn & 0x0FB00000) == 0x01200000 || (insn & 0x0FB00000) == 0x03200000) {
                armi_fatal("MSR", pc, insn);
                return;
            }
            armi_fatal("ARM misc", pc, insn);
            return;
        }
        if (imm && (insn & 0x0FB00000) == 0x03200000) {
            armi_fatal("MSR imm", pc, insn);
            return;
        }
        /* data processing */
        u32 opc = (insn >> 21) & 15, s = (insn >> 20) & 1;
        u32 rn = (insn >> 16) & 15, rd = (insn >> 12) & 15;
        u32 op2, carry;
        if (imm) {
            u32 rot = ((insn >> 8) & 15) * 2;
            op2 = ror32(insn & 255, rot);
            carry = rot ? (op2 >> 31) : c->c;
        } else {
            op2 = arm_shift(c, insn, pc, &carry);
        }
        u32 a = rn == 15 ? pc + ((!imm && (insn & 0x10)) ? 12 : 8) : r[rn];
        u32 res = 0;
        int logical = 0, write = 1;
        switch (opc) {
        case 0:  res = a & op2; logical = 1; break;
        case 1:  res = a ^ op2; logical = 1; break;
        case 2:  res = sub_f(c, a, op2, 1, s); break;
        case 3:  res = sub_f(c, op2, a, 1, s); break;
        case 4:  res = add_f(c, a, op2, 0, s); break;
        case 5:  res = add_f(c, a, op2, c->c, s); break;
        case 6:  res = sub_f(c, a, op2, c->c, s); break;
        case 7:  res = sub_f(c, op2, a, c->c, s); break;
        case 8:  res = a & op2; logical = 1; write = 0; break;
        case 9:  res = a ^ op2; logical = 1; write = 0; break;
        case 10: res = sub_f(c, a, op2, 1, 1); write = 0; break;
        case 11: res = add_f(c, a, op2, 0, 1); write = 0; break;
        case 12: res = a | op2; logical = 1; break;
        case 13: res = op2; logical = 1; break;
        case 14: res = a & ~op2; logical = 1; break;
        default: res = ~op2; logical = 1; break;
        }
        if (logical && s) {
            nz(c, res);
            c->c = carry;
        }
        if (write) {
            if (rd == 15) {
                bx(c, res);                             /* mov pc, x: no interworking before v5 data ops, but code uses bx */
                return;
            }
            r[rd] = res;
            if (rd == 13)
                check_sp(c, pc, insn);
        }
        return;
    }
    case 2:
    case 3: {                                          /* LDR/STR/LDRB/STRB */
        int reg = (insn >> 25) & 1;
        if (reg && (insn & 0x10)) {                    /* media/undefined */
            armi_fatal("ARM undefined", pc, insn);
            return;
        }
        u32 rn = (insn >> 16) & 15, rd = (insn >> 12) & 15;
        u32 off;
        if (reg) {
            u32 carry;
            off = arm_shift(c, insn & ~0x10u, pc, &carry);
        } else {
            off = insn & 0xFFF;
        }
        u32 base = rn == 15 ? pc + 8 : r[rn];
        u32 a = (insn & 0x01000000) ? ((insn & 0x00800000) ? base + off : base - off) : base;
        u32 wb = (insn & 0x00800000) ? base + off : base - off;
        int writeback = !(insn & 0x01000000) || (insn & 0x00200000);
        if (insn & 0x00100000) {                        /* load */
            u32 v = (insn & 0x00400000) ? ld8(a) : (rn == 15 ? fetch32(a & ~3u) : ld32(a));
            if (writeback && rn != rd)
                r[rn] = wb;
            if (rd == 15) {
                bx(c, v);
                return;
            }
            r[rd] = v;
            if (rd == 13)
                check_sp(c, pc, insn);
        } else {
            u32 v = rd == 15 ? pc + 8 : r[rd];
            if (insn & 0x00400000) st8(a, v);
            else st32(a, v);
            if (writeback)
                r[rn] = wb;
        }
        return;
    }
    case 4: {                                          /* LDM/STM */
        u32 rn = (insn >> 16) & 15, list = insn & 0xFFFF;
        u32 n = (u32)popcnt(list);
        u32 base = r[rn];
        u32 start;
        u32 pre = (insn >> 24) & 1, up = (insn >> 23) & 1;
        if (up) start = pre ? base + 4 : base;
        else    start = pre ? base - 4 * n : base - 4 * n + 4;
        u32 wb = up ? base + 4 * n : base - 4 * n;
        u32 a = start;
        if (insn & 0x00400000) {
            armi_fatal("LDM/STM with S bit", pc, insn);
            return;
        }
        if (insn & 0x00100000) {                        /* LDM */
            u32 newpc = 0; int haspc = 0;
            for (u32 i = 0; i < 16; i++) {
                if (!(list & (1u << i)))
                    continue;
                u32 v = ld32(a);
                a += 4;
                if (i == 15) { newpc = v; haspc = 1; }
                else r[i] = v;
            }
            if ((insn & 0x00200000) && !(list & (1u << rn)))
                r[rn] = wb;
            if (list & (1u << 13))
                check_sp(c, pc, insn);
            if (haspc)
                bx(c, newpc);
        } else {                                        /* STM */
            for (u32 i = 0; i < 16; i++) {
                if (!(list & (1u << i)))
                    continue;
                st32(a, i == 15 ? pc + 8 : r[i]);
                a += 4;
            }
            if (insn & 0x00200000)
                r[rn] = wb;
            if (rn == 13)
                check_sp(c, pc, insn);
        }
        return;
    }
    case 5: {                                          /* B / BL */
        u32 off = (u32)((s32)(insn << 8) >> 6);
        u32 target = pc + 8 + off;
        if (insn & 0x01000000)
            transfer(c, target, pc + 4, 0);
        else
            bx(c, target);
        return;
    }
    case 6:
        armi_fatal("coprocessor load/store", pc, insn);
        return;
    default:
        if ((insn & 0x0F000000) == 0x0F000000) {       /* SWI */
            r[15] = 0;
            u32 num = insn & 0xFFFFFF;
            if (armi_swi(num >> 16 ? num >> 16 : num, r))
                armi_fatal("SWI", pc, insn);
            return;
        }
        armi_fatal("coprocessor", pc, insn);
        return;
    }
}

/* ---- Thumb instruction ---------------------------------------------------------------------------------- */
static void step_thumb(Cpu *c)
{
    u32 pc = c->pc;
    u32 op = fetch16(pc);
    u32 *r = c->r;
    c->pc = pc + 2;

    switch (op >> 11) {
    case 0: case 1: case 2: {                                  /* LSL/LSR/ASR imm */
        u32 imm = (op >> 6) & 31, v = r[(op >> 3) & 7], rd = op & 7, res;
        u32 kind = op >> 11;
        if (kind == 0) {
            if (imm == 0) res = v;
            else { c->c = (v >> (32 - imm)) & 1; res = v << imm; }
        } else if (kind == 1) {
            if (imm == 0) { c->c = v >> 31; res = 0; }
            else { c->c = (v >> (imm - 1)) & 1; res = v >> imm; }
        } else {
            if (imm == 0) { c->c = v >> 31; res = (u32)((s32)v >> 31); }
            else { c->c = (v >> (imm - 1)) & 1; res = (u32)((s32)v >> imm); }
        }
        r[rd] = res;
        nz(c, res);
        return;
    }
    case 3: {                                                  /* ADD/SUB reg / imm3 */
        u32 rd = op & 7, a = r[(op >> 3) & 7];
        u32 b = (op & 0x400) ? ((op >> 6) & 7) : r[(op >> 6) & 7];
        r[rd] = (op & 0x200) ? sub_f(c, a, b, 1, 1) : add_f(c, a, b, 0, 1);
        return;
    }
    case 4: {                                                  /* MOV imm8 */
        u32 rd = (op >> 8) & 7;
        r[rd] = op & 255;
        nz(c, r[rd]);
        return;
    }
    case 5:                                                    /* CMP imm8 */
        sub_f(c, r[(op >> 8) & 7], op & 255, 1, 1);
        return;
    case 6: {                                                  /* ADD imm8 */
        u32 rd = (op >> 8) & 7;
        r[rd] = add_f(c, r[rd], op & 255, 0, 1);
        return;
    }
    case 7: {                                                  /* SUB imm8 */
        u32 rd = (op >> 8) & 7;
        r[rd] = sub_f(c, r[rd], op & 255, 1, 1);
        return;
    }
    case 8: {
        if ((op & 0x0400) == 0) {                              /* ALU */
            u32 rd = op & 7, a = r[rd], b = r[(op >> 3) & 7], res = 0;
            int write = 1;
            switch ((op >> 6) & 15) {
            case 0: res = a & b; nz(c, res); break;
            case 1: res = a ^ b; nz(c, res); break;
            case 2: {                                          /* LSL reg */
                u32 amt = b & 255;
                if (amt == 0) res = a;
                else if (amt < 32) { c->c = (a >> (32 - amt)) & 1; res = a << amt; }
                else { c->c = amt == 32 ? (a & 1) : 0; res = 0; }
                nz(c, res); break;
            }
            case 3: {                                          /* LSR reg */
                u32 amt = b & 255;
                if (amt == 0) res = a;
                else if (amt < 32) { c->c = (a >> (amt - 1)) & 1; res = a >> amt; }
                else { c->c = amt == 32 ? (a >> 31) : 0; res = 0; }
                nz(c, res); break;
            }
            case 4: {                                          /* ASR reg */
                u32 amt = b & 255;
                if (amt == 0) res = a;
                else if (amt < 32) { c->c = (a >> (amt - 1)) & 1; res = (u32)((s32)a >> amt); }
                else { c->c = a >> 31; res = (u32)((s32)a >> 31); }
                nz(c, res); break;
            }
            case 5: res = add_f(c, a, b, c->c, 1); break;      /* ADC */
            case 6: res = sub_f(c, a, b, c->c, 1); break;      /* SBC */
            case 7: {                                          /* ROR */
                u32 amt = b & 255;
                if (amt == 0) res = a;
                else if ((amt & 31) == 0) { c->c = a >> 31; res = a; }
                else { c->c = (a >> ((amt & 31) - 1)) & 1; res = ror32(a, amt); }
                nz(c, res); break;
            }
            case 8: res = a & b; nz(c, res); write = 0; break; /* TST */
            case 9: res = sub_f(c, 0, b, 1, 1); break;         /* NEG */
            case 10: res = sub_f(c, a, b, 1, 1); write = 0; break;
            case 11: res = add_f(c, a, b, 0, 1); write = 0; break;
            case 12: res = a | b; nz(c, res); break;
            case 13: res = a * b; nz(c, res); break;           /* MUL */
            case 14: res = a & ~b; nz(c, res); break;
            default: res = ~b; nz(c, res); break;
            }
            if (write)
                r[rd] = res;
            return;
        }
        /* hi-register operations / BX / BLX */
        u32 rd = (op & 7) | ((op >> 4) & 8);
        u32 rm = (op >> 3) & 15;
        u32 vm = rm == 15 ? pc + 4 : r[rm];
        switch ((op >> 8) & 3) {
        case 0: {                                              /* ADD */
            u32 vd = rd == 15 ? pc + 4 : r[rd];
            u32 res = vd + vm;
            if (rd == 15) { bx(c, res | 1); return; }
            r[rd] = res;
            if (rd == 13) check_sp(c, pc, op);
            return;
        }
        case 1:                                                /* CMP */
            sub_f(c, rd == 15 ? pc + 4 : r[rd], vm, 1, 1);
            return;
        case 2:                                                /* MOV */
            if (rd == 15) { bx(c, vm | 1); return; }
            r[rd] = vm;
            if (rd == 13) check_sp(c, pc, op);
            return;
        default:
            if (op & 0x80)                                     /* BLX reg */
                transfer(c, vm, (pc + 2), 1);
            else
                bx(c, vm);
            return;
        }
    }
    case 9: {                                                  /* LDR rd,[pc,#imm] */
        u32 a = ((pc + 4) & ~3u) + ((op & 255) << 2);
        r[(op >> 8) & 7] = fetch32(a);                         /* literal pool: may sit under an entry patch */
        return;
    }
    case 10: case 11: {                                        /* load/store register offset */
        u32 rd = op & 7, a = r[(op >> 3) & 7] + r[(op >> 6) & 7];
        switch ((op >> 9) & 7) {
        case 0: st32(a, r[rd]); break;
        case 1: st16(a, r[rd]); break;
        case 2: st8(a, r[rd]); break;
        case 3: r[rd] = (u32)(s32)(s8)ld8(a); break;
        case 4: r[rd] = ld32(a); break;
        case 5: r[rd] = ld16(a); break;
        case 6: r[rd] = ld8(a); break;
        default: r[rd] = (u32)(s32)(s16)ld16(a); break;
        }
        return;
    }
    case 12: st32(r[(op >> 3) & 7] + (((op >> 6) & 31) << 2), r[op & 7]); return;
    case 13: r[op & 7] = ld32(r[(op >> 3) & 7] + (((op >> 6) & 31) << 2)); return;
    case 14: st8(r[(op >> 3) & 7] + ((op >> 6) & 31), r[op & 7]); return;
    case 15: r[op & 7] = ld8(r[(op >> 3) & 7] + ((op >> 6) & 31)); return;
    case 16: st16(r[(op >> 3) & 7] + (((op >> 6) & 31) << 1), r[op & 7]); return;
    case 17: r[op & 7] = ld16(r[(op >> 3) & 7] + (((op >> 6) & 31) << 1)); return;
    case 18: st32(r[13] + ((op & 255) << 2), r[(op >> 8) & 7]); return;
    case 19: r[(op >> 8) & 7] = ld32(r[13] + ((op & 255) << 2)); return;
    case 20: r[(op >> 8) & 7] = ((pc + 4) & ~3u) + ((op & 255) << 2); return;
    case 21: r[(op >> 8) & 7] = r[13] + ((op & 255) << 2); return;
    case 22: case 23: {
        if ((op & 0xFF00) == 0xB000) {                         /* ADD/SUB sp,#imm7 */
            u32 imm = (op & 0x7F) << 2;
            r[13] = (op & 0x80) ? r[13] - imm : r[13] + imm;
            check_sp(c, pc, op);
            return;
        }
        if ((op & 0x0600) == 0x0400) {                         /* PUSH/POP */
            u32 list = op & 0xFF;
            if (op & 0x0800) {                                 /* POP */
                u32 a = r[13];
                for (u32 i = 0; i < 8; i++)
                    if (list & (1u << i)) { r[i] = ld32(a); a += 4; }
                u32 newpc = 0;
                if (op & 0x100) { newpc = ld32(a); a += 4; }
                r[13] = a;
                if (op & 0x100)
                    bx(c, newpc);
            } else {                                           /* PUSH */
                u32 n = (u32)popcnt(list) + ((op >> 8) & 1);
                u32 a = r[13] - 4 * n;
                r[13] = a;
                check_sp(c, pc, op);
                for (u32 i = 0; i < 8; i++)
                    if (list & (1u << i)) { st32(a, r[i]); a += 4; }
                if (op & 0x100)
                    st32(a, r[14]);
            }
            return;
        }
        armi_fatal("Thumb misc", pc, op);
        return;
    }
    case 24: case 25: {                                        /* STMIA/LDMIA */
        u32 rn = (op >> 8) & 7, list = op & 0xFF, a = r[rn];
        if (op & 0x0800) {
            for (u32 i = 0; i < 8; i++)
                if (list & (1u << i)) { r[i] = ld32(a); a += 4; }
            if (!(list & (1u << rn)))
                r[rn] = a;
        } else {
            for (u32 i = 0; i < 8; i++)
                if (list & (1u << i)) { st32(a, r[i]); a += 4; }
            r[rn] = a;
        }
        return;
    }
    case 26: case 27: {                                        /* conditional branch / SWI */
        u32 cond = (op >> 8) & 15;
        if (cond == 15) {
            r[15] = 0;
            if (armi_swi(op & 255, r))
                armi_fatal("SWI", pc, op);
            return;
        }
        if (cond == 14) {
            armi_fatal("Thumb undefined", pc, op);
            return;
        }
        if (cond_pass(c, cond))
            bx(c, (pc + 4 + (u32)((s32)(s8)(op & 255) * 2)) | 1);
        return;
    }
    case 28: {                                                 /* B */
        u32 off = (u32)((s32)((op & 0x7FF) << 21) >> 20);
        bx(c, (pc + 4 + off) | 1);
        return;
    }
    case 30: {                                                 /* BL / BLX pair */
        u32 op2 = fetch16(pc + 2);
        u32 hi = (u32)((s32)((op & 0x7FF) << 21) >> 9);
        u32 target = pc + 4 + hi + ((op2 & 0x7FF) << 1);
        c->pc = pc + 4;
        if ((op2 & 0xF800) == 0xF800) {                        /* BL */
            transfer(c, target | 1, pc + 4, 1);
        } else if ((op2 & 0xF800) == 0xE800) {                 /* BLX imm -> ARM */
            transfer(c, target & ~3u, pc + 4, 1);
        } else {
            armi_fatal("Thumb BL pair", pc, op);
        }
        return;
    }
    default:
        armi_fatal("Thumb opcode", pc, op);
        return;
    }
}

/* ---- activation ---------------------------------------------------------------------------------------- */
#ifdef ARMI_TRACE
u32 armi_trace[128];                 /* ring of the last executed guest pcs (bit0: Thumb); armi_trace_pos below */
u32 armi_trace_pos;
u32 armi_last_regs[16];
#endif

/* Runs on a host block from the pool in armi_asm.S, never on the guest stack.  The interpreted function itself
 * uses the real guest stack (sp = the sp at the call), exactly like the native code would. */
void armi_entry_hook(u32 what, u32 lr);
void armi_time_hook(int enter);
u32 armi_steps;                     /* interpreted instructions so far (statistics) */

void armi_enter(u32 *regs14, const ArmiFunc *f, u32 entry_sp)
{
    Cpu c;
    armi_entry_hook(f->start, regs14[13]);
    armi_time_hook(1);
    for (u32 i = 0; i < 13; i++)
        c.r[i] = regs14[i];
    c.r[13] = entry_sp;
    c.stack_low = 0;
    c.r[14] = ARMI_RET_MAGIC;
    c.r[15] = 0;
    c.n = c.z = c.c = c.v = 0;
    c.cur = f;
    c.pc = f->start;
    c.thumb = f->entry & 1;
    for (;;) {
        if (c.pc == ARMI_RET_MAGIC)
            break;
#ifdef ARMI_TRACE
        armi_trace[armi_trace_pos++ & 127] = c.pc | c.thumb;
        for (int i = 0; i < 16; i++)
            armi_last_regs[i] = c.r[i];
#endif
        armi_steps++;
        if (c.thumb)
            step_thumb(&c);
        else
            step_arm(&c);
    }
    armi_time_hook(0);
    regs14[0] = c.r[0];
    regs14[1] = c.r[1];
}

