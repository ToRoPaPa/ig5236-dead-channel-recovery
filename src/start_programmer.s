@ Own code inside the start programmers. Thumb-2.
@
@ entry   0x2015026c, in place of the vendor's "clear warm boot flags". The programmer overwrites the register e0 while it starts, which would hide
@         what the last chip reset left there. So e0 is first copied to ec, and f0 records which of the two callers did it.
@ f2      0x20153158, in place of a repair routine that nobody calls any more. Called by the handler of admin command 0xf2 with r0 = buffer, r1 = cdw12:
@             0xc00400e0   returns the 8 always-on registers
@             0x4d41524b   writes KEY to e0 (the guarded loader starts the runtime only with it) and ARM to e4 (the safety timer), then returns the registers
@             other        returns 4 KiB of controller memory from that address

    .syntax unified
    .thumb

    .section .entry, "ax", %progbits
    .thumb_func
entry:
    ldr     r3, =0xc00400e0
    movw    r2, #0x26e5                 @ return address of the first caller, 0x26e0
    cmp     lr, r2
    bne     2f
    ldr     r0, [r3]
    str     r0, [r3, #0x0c]
    ldr     r0, =0x53415641
    str     r0, [r3, #0x10]
    ldr     r2, =0xc0032014             @ what the vendor's routine at 0xbfb0 did for this caller
    ldr     r3, [r2]
    bic     r3, r3, #3
    str     r3, [r2]
    bx      lr
2:  ldr     r0, [r3, #0x10]
    cbnz    r0, 1f
    ldr     r0, [r3]
    str     r0, [r3, #0x0c]
    ldr     r0, =0x53415642
    str     r0, [r3, #0x10]
1:  movs    r0, #0
    str     r0, [r3]
    bx      lr
    .ltorg

    .section .f2, "ax", %progbits
    .thumb_func
f2:
    push    {r4, lr}
    ldr     r3, regs
    cmp     r1, r3
    beq     3f
    ldr     r2, write_key
    cmp     r1, r2
    beq     2f
    mov.w   r2, #0x1000
    ldr     r12, memcpy
    blx     r12
    pop     {r4, pc}
2:  movs    r2, #0
    str     r2, [r3, #0x0c]
    str     r2, [r3, #0x10]
    ldr     r2, arm
    str     r2, [r3, #4]
    ldr     r2, key
    str     r2, [r3]
3:  movs    r2, #0
1:  ldr     r4, [r3, r2]
    str     r4, [r0, r2]
    adds    r2, #4
    cmp     r2, #32
    bne     1b
    pop     {r4, pc}
    .balign 4, 0
regs:           .word 0xc00400e0
write_key:      .word 0x4d41524b
memcpy:         .word 0x20169860
arm:            .word 0xc00400e0
key:            .word 0x47374b31
