; quirk: a continuation pushed for the code that follows ("pea after.l", then a loop that saves a register around a
; quirk: call with MOVEM, then RTS): the RTS takes the pushed address, code nothing else reaches, and only the code
; quirk: there returns to the caller. The pea is a call by hand of the code after it, coming back to the continuation
; frames: 180
; expect-log: problems:\s+0$

OBJECTS equ $FF8000

case_init:
        lea     OBJECTS, a0
        moveq   #7, d7
.each:  move.w  d7, (a0)
        move.w  d7, 2(a0)
        lea     $10(a0), a0
        dbf     d7, .each
        rts

case_vblank:
        rts

case_frame:
        bsr.w   update_all
        addq.l  #1, STATE
        rts

update_all:
        pea     after_update.l
        lea     OBJECTS, a0
        moveq   #7, d7
.each:  movem.l d7, -(a7)
        jsr     update_one
        lea     $10(a0), a0
        movem.l (a7)+, d7
        dbf     d7, .each
        rts

        nop
after_update:
        lea     OBJECTS, a0
        moveq   #0, d0
        moveq   #7, d7
.sum:   add.w   2(a0), d0
        lea     $10(a0), a0
        dbf     d7, .sum
        ext.l   d0
        add.l   d0, STATE
        rts

update_one:
        move.w  (a0), d0
        add.w   d0, 2(a0)
        andi.w  #$FFF, 2(a0)
        rts
