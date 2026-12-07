/* armi_sim.c - host hooks when the interpreter runs inside the Unicorn test harness: IO accesses are plain
 * volatile accesses that boot.py's memory hooks turn into register emulation. */
#include "armi.h"

u32 armi_io_read(u32 addr, int size)
{
    if (size == 4)
        return *(volatile u32 *)addr;
    if (size == 2)
        return *(volatile u16 *)addr;
    return *(volatile u8 *)addr;
}

void armi_io_write(u32 addr, u32 value, int size)
{
    if (size == 4)
        *(volatile u32 *)addr = value;
    else if (size == 2)
        *(volatile u16 *)addr = (u16)value;
    else
        *(volatile u8 *)addr = (u8)value;
}

u32 armi_swi(u32 number, u32 *regs)
{
    (void)number;
    (void)regs;
    return 1;                      /* not handled */
}

void armi_fatal(const char *what, u32 pc, u32 opcode)
{
    register u32 r0 asm("r0") = (u32)what;
    register u32 r1 asm("r1") = pc;
    register u32 r2 asm("r2") = opcode;
    asm volatile(".inst 0xe7f000f0" :: "r"(r0), "r"(r1), "r"(r2));   /* udf: boot.py reports r0-r2 */
    for (;;) {}
}
