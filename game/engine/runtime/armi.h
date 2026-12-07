/* armi: a small ARM9 (ARMv5TE, user mode) interpreter used for the guest functions that touch DS hardware
 * registers with inline loads/stores.  Everything else runs natively; interpreted functions call native code
 * through armi_call_native().  The same source is built for the 3DS (armv6k) and for the Unicorn test harness
 * (armv5te).
 *
 * Memory model: guest addresses are real host addresses (the 3DSX reserves the DS address range).  Only the
 * IO window 0x04000000-0x04FFFFFF is special: loads/stores there go through armi_io_read/armi_io_write. */
#ifndef ARMI_H
#define ARMI_H

#include <stdint.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int8_t s8;
typedef int16_t s16;
typedef int32_t s32;
typedef uint64_t u64;
typedef int64_t s64;

#define ARMI_RET_MAGIC 0xFFFF0000u   /* link-register value that means "return to the native caller" */
#define ARMI_PATCH_BYTES 12          /* bytes at a function entry replaced by the entry patch */
#define ARMI_RAM_BASE 0x01FF8000u    /* ITCM (32 KB) directly followed by the 4 MB main RAM */
#define ARMI_RAM_SIZE 0x00408000u

typedef struct ArmiFunc {
    u32 start;      /* address of the first instruction (Thumb bit clear) */
    u32 end;        /* one past the last byte of the function (literal pools included) */
    u32 entry;      /* start | 1 for Thumb functions */
    u32 reserved;
} ArmiFunc;

/* configuration, filled in by the host before the first call */
typedef struct ArmiConfig {
    ArmiFunc *funcs;     /* sorted by start */
    u32 nfuncs;
    u8 *shadow_mem;      /* ARMI_RAM_SIZE bytes: copy of the original code bytes under entry patches */
    u8 *shadow_flags;    /* ARMI_RAM_SIZE/16 bytes: 1 where the 16-byte granule has shadow bytes */
    u8 *entry_bits;      /* ARMI_RAM_SIZE/16 bytes: bit per halfword, set at function entries */
    u32 trace;           /* debug: print every executed instruction address (host dependent) */
} ArmiConfig;

extern ArmiConfig armi_cfg;

/* ---- host hooks ---------------------------------------------------------------------------------------- */
u32 armi_io_read(u32 addr, int size);              /* size 1, 2, 4 */
void armi_io_write(u32 addr, u32 value, int size);
u32 armi_swi(u32 number, u32 *regs);               /* guest SWI (BIOS call); may change regs; returns 0 if handled */
void armi_fatal(const char *what, u32 pc, u32 opcode);

/* ---- assembly helpers ----------------------------------------------------------------------------------- */
/* run native guest code on the guest stack (sp = regs[13]): r0-r3 from regs[0..3], target bit0 = Thumb.
 * On return regs[0] = r0 and regs[1] = r1. */
void armi_call_native(u32 *regs, u32 target);

/* host stacks for interpreter activations (armi_asm.S).  One block per live activation; a guest thread can be
 * suspended inside an interpreted function, so blocks are kept in a free list, not used LIFO. */
#define ARMI_BLOCK_SIZE 0x8000
#define ARMI_BLOCKS 24             /* what the runtime gives the pool (24 x 32 KB) */
void armi_pool_init(void *mem, u32 size);  /* carve 'mem' into blocks; call before the first interpreted call */
extern u32 armi_pool_stat[2];      /* [0] blocks in use, [1] peak */

/* ---- API ------------------------------------------------------------------------------------------------ */
void armi_index(void);                              /* build entry_bits from funcs (call after filling cfg) */
/* called by armi_common_entry on a host block: regs14 = guest r0..r12, lr; entry_sp = guest sp at the call */
void armi_enter(u32 *regs14, const ArmiFunc *f, u32 entry_sp);
const ArmiFunc *armi_find_containing(u32 addr);

#endif
