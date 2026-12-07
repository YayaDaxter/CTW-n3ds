@ rt_asm.S - glue between patched guest functions and the C runtime
    .syntax unified
    .arm
    .text

@ Entered from a stub: ip = &HleDesc, lr = the caller's return address (bit 0 = Thumb), r0-r11 and sp are the
@ guest's.  hle_enter returns {r0 = result, r1 = 1 when rt_jump must be taken instead of returning}.
    .global hle_common_entry
    .type hle_common_entry, %function
@ The 13-word frame goes on the guest stack; the C code runs on the static hle_stack (64 KB, rt.c).  HLE handlers
@ never nest and never stay live across rt_resume, so one stack is enough (hle_enter checks this).
hle_common_entry:
    push    {r0-r11, lr}
    mov     r4, sp                      @ frame pointer (the guest's r4 is in the frame)
    ldr     sp, =hle_stack
    add     sp, sp, #0x10000            @ top of hle_stack (8-byte aligned)
    mov     r0, r4
    mov     r1, ip
    add     r2, r4, #52
    bl      hle_enter
    mov     sp, r4
    cmp     r1, #0
    bne     1f
    str     r0, [sp]
    pop     {r0-r11, lr}
    bx      lr
1:  ldr     r0, =rt_jump
    b       rt_resume
    .ltorg
    .size hle_common_entry, .-hle_common_entry

@ void rt_resume(const GuestCtx *ctx) - never returns: r0-r12, sp, lr, pc come from the context
    .global rt_resume
    .type rt_resume, %function
rt_resume:
    ldr     sp, [r0, #52]
    ldr     lr, [r0, #56]
    ldr     r1, [r0, #60]
    str     r1, [sp, #-4]!
    ldr     r12, [r0, #48]
    ldmia   r0, {r0-r11}
    ldr     pc, [sp], #4
    .size rt_resume, .-rt_resume

@ void rt_enter_guest(const GuestCtx *ctx) - same thing; used for the very first entry
    .global rt_enter_guest
    .type rt_enter_guest, %function
rt_enter_guest:
    b       rt_resume
    .size rt_enter_guest, .-rt_enter_guest
