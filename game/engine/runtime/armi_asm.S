@ armi_asm.S - assembly glue for the interpreter: native calls and the common entry of the patched functions
@ (no C preprocessor directives here: probe5 pulls this file in with .include)
@
@ Stacks: the interpreter's C code (armi_enter and everything it calls, e.g. the IO model and pal_*) runs on a
@ host block from a free-list pool (armi_free, ARMI_BLOCK_SIZE = 0x8000 bytes each, see armi.h).  Guest code -
@ the interpreted function's own pushes and every native call it makes - uses the real guest stack.  Only 56
@ bytes below the guest sp are touched by the entry itself (the same space the function would use anyway).
    .syntax unified
    .arm
    .text

@ void armi_call_native(u32 *regs, u32 target)
@ r0-r3 come from regs[0..3]; sp = regs[13] (guest stack, where stack arguments already are); r0/r1 are stored
@ back.  r6 keeps the host sp: if the guest thread is switched out inside the call, r6 is saved and restored
@ with the guest context like any callee-saved register.
    .global armi_call_native
    .type armi_call_native, %function
armi_call_native:
    push    {r4-r7, lr}
    mov     r4, r0
    mov     r5, r1
    mov     r6, sp
    ldr     sp, [r4, #52]
    ldmia   r4, {r0-r3}
    blx     r5
    mov     sp, r6
    stmia   r4, {r0, r1}
    pop     {r4-r7, pc}
    .size armi_call_native, .-armi_call_native

@ common entry of every interpreted function: ip = &ArmiFunc, lr = caller's lr, sp = caller's sp (guest)
    .global armi_common_entry
    .type armi_common_entry, %function
armi_common_entry:
    sub     sp, sp, #56
    stmia   sp, {r0-r12, lr}            @ guest r0-r12, lr, briefly below the guest sp
    mov     r4, sp                      @ r4 = that save area
    add     r5, sp, #56                 @ r5 = guest sp at the call
    mov     r6, ip                      @ r6 = ArmiFunc
    ldr     r0, =armi_free
    ldr     r7, [r0]                    @ r7 = block (free-list head)
    cmp     r7, #0
    beq     armi_pool_empty
    ldr     r1, [r7]
    str     r1, [r0]                    @ pop it
    ldr     r0, =armi_pool_stat
    ldr     r1, [r0]
    add     r1, r1, #1
    str     r1, [r0]
    ldr     r2, [r0, #4]                @ peak
    cmp     r1, r2
    strhi   r1, [r0, #4]
    add     sp, r7, #0x8000             @ host stack = top of the block
    sub     sp, sp, #64                 @ regs14 (56 bytes) + block pointer + guest sp
    mov     r12, sp
    ldmia   r4!, {r0-r3, r8-r10}
    stmia   r12!, {r0-r3, r8-r10}
    ldmia   r4!, {r0-r3, r8-r10}
    stmia   r12!, {r0-r3, r8-r10}
    str     r7, [sp, #56]
    str     r5, [sp, #60]               @ guest sp at the call (r5 is overwritten when r4-r11 are restored)
    mov     r0, sp
    mov     r1, r6
    mov     r2, r5
    bl      armi_enter                  @ armi_enter(regs14, func, entry_sp)
    ldr     r7, [sp, #56]               @ give the block back
    ldr     r0, =armi_free
    ldr     r1, [r0]
    str     r1, [r7]
    str     r7, [r0]
    ldr     r0, =armi_pool_stat
    ldr     r1, [r0]
    sub     r1, r1, #1
    str     r1, [r0]
    ldr     lr, [sp, #52]               @ caller's lr
    ldr     r12, [sp, #60]              @ guest sp as at the call
    ldr     r1, [sp, #4]
    ldr     r0, [sp, #0]                @ results
    add     r2, sp, #16
    ldmia   r2, {r4-r11}                @ callee-saved registers as they were at the call
    mov     sp, r12
    bx      lr

armi_pool_empty:
    ldr     r0, =armi_pool_msg
    mov     r1, r6
    mov     r2, #0
    bl      armi_fatal
1:  b       1b
    .ltorg
    .size armi_common_entry, .-armi_common_entry

    .section .rodata
armi_pool_msg:
    .asciz  "armi block pool empty"
    .text
