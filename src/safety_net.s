@ Own code inside the runtime, in place of the vendor's warm-boot-timeout handler (172 bytes at 0x200c180c, reached only through one literal,
@ which now points to `tick` like the 100 ms system tick does). CPU0, Thumb-2, privileged mode.
@
@ to_rom   go to ROM mode now: note 0xdeadbeef in the always-on register e0, then reset the chip in the order that the vendor's own
@          "force boot" uses. The loader sees the note and returns to the ROM.
@ tick     runs every 100 ms, passes on to the vendor's tick. Every 64th time: has any CPU set its crash flag? Or has the firmware been running
@          for 10 minutes without completing a single admin command of the host (the timer is still armed)?  ->  to_rom
@ disarm   runs when an admin command of the host has been completed, passes on to the vendor's completion routine. Switches the timer off.
@
@ always-on registers (they survive a chip reset, not a power-off):  0xc00400e0 = e0, the note;  0xc00400e4 = e4, "armed" = 0xc00400e0

    .syntax unified
    .thumb
    .section .text, "ax", %progbits

@ Vendor routines, reached through veneers in ARM code (hence blx). The linker gets their addresses, see tests/test_build.py:
@   V_RESET 0x200d1100 (which reset)   V_DELAY 0x200d11e0   V_PLL 0x200d1308 (which clock)   V_HOLD 0x200d0cc8 (which CPU, 1 = hold)

    .thumb_func
to_rom:                                 @ 0x200c180c
    cpsid   if
    ldr     r3, note
    ldr     r2, force_rom
    str     r2, [r3]
    movs    r0, #2                      @ reset NVMe
    blx     V_RESET
    movs    r0, #1                      @ reset NAND controller
    blx     V_RESET
    movs    r0, #20
    blx     V_DELAY
    movs    r0, #3                      @ 333 MHz, the clock that the ROM expects
    blx     V_PLL
    movs    r0, #1                      @ hold CPU 1, 2, 3
    movs    r1, #1
    blx     V_HOLD
    movs    r0, #2
    movs    r1, #1
    blx     V_HOLD
    movs    r0, #3
    movs    r1, #1
    blx     V_HOLD
    movs    r0, #4                      @ reset the CPUs: the ROM starts
    blx     V_RESET
1:  b       1b

    .thumb_func
tick:                                   @ 0x200c184c
    ldr     r3, tick_count
    ldr     r2, [r3]
    lsls    r1, r2, #26                 @ every 64th tick only
    bne     out
    ldr     r3, crash_flags             @ one word per CPU, bit 28 = crashed
    ldr     r0, [r3, #0]
    ldr     r1, [r3, #4]
    orrs    r0, r1
    ldr     r1, [r3, #8]
    orrs    r0, r1
    ldr     r1, [r3, #12]
    orrs    r0, r1
    lsls    r0, r0, #3
    bmi     to_rom
    ldr     r1, limit
    cmp     r2, r1
    blo     out
    ldr     r3, note
    ldr     r2, [r3, #4]
    cmp     r2, r3                      @ still armed?
    beq     to_rom
out:
    ldr     r3, vendor_tick
    bx      r3
    nop

note:           .word 0xc00400e0
force_rom:      .word 0xdeadbeef
tick_count:     .word 0x00081d08
crash_flags:    .word 0x000b47c8
limit:          .word 6000              @ x 100 ms
vendor_tick:    .word 0x00001f69

    .thumb_func
disarm:                                 @ 0x200c1894, r0 = the command, kept for the vendor's routine
    ldr     r3, note2
    ldr     r2, [r3, #4]
    cmp     r2, r3
    bne     1f
    movs    r2, #0
    str     r2, [r3, #4]
1:  ldr     r3, vendor_done
    bx      r3

note2:          .word 0xc00400e0
vendor_done:    .word 0x0000ba75
