; quirk: a division by a constant in a program whose divide-by-zero vector goes to a handler that never returns:
; quirk: the division keeps its check for zero, the call of the handler on a way the program never goes (taken out,
; quirk: a game of this shape had its C copied otherwise, and a copy's field note, by the id of a node nobody kept,
; quirk: was lent to a new node: a word at $5E read as the bytes at $DE; the decompiler now stops on such a note)
; frames: 180
; jumps: run
; vector 5 = error_trap
; vector 6 = error_trap
; vector 7 = error_trap
; expect-log: problems:\s+0$
; expect-c: 0xCu == 0u \? d0 : m68k_divu

OBJECTS equ $FF8000
SCALED  equ WORK

case_init:
        lea     OBJECTS, a2
        moveq   #3, d1
.each:  move.w  d1, d0
        andi.w  #1, d0
        addq.w  #1, d0
        add.w   d0, d0
        move.w  d0, (a2)
        move.w  d1, d0
        mulu.w  #$1234, d0
        move.w  d0, $5E(a2)
        move.b  d1, $48(a2)
        ori.b   #4, $48(a2)
        move.w  d1, $80(a2)
        lsl.w   #3, $80(a2)
        lea     $100(a2), a2
        dbf     d1, .each
        rts

case_vblank:
        rts

case_frame:
        jsr     scaled_step
        jsr     objects_loop
        rts

scaled_step:
        move.l  FRAMES, d0
        andi.l  #$FFFF, d0
        divu.w  #12, d0
        move.w  d0, SCALED
        ext.l   d0
        add.l   d0, STATE
        rts

objects_loop:
        lea     OBJECTS+$100, a2
        moveq   #2, d0
.each:
        move.w  d0, -(sp)
        move.w  (a2), d0
        andi.w  #$FFE, d0
        beq.s   .settle
        add.w   d0, d0
        movea.l routines-4(pc,d0.w), a0
        move.w  $80(a2), d0
        cmp.w   $A8(a2), d0
        beq.s   .call
        blt.s   .down
        addq.w  #2, $A8(a2)
        bra.s   .call
.down:  subq.w  #1, $A8(a2)
.call:  jsr     (a0)
.settle:
        bclr    #4, $DE(a2)
        bne.s   .next
        bsr.w   mark
.next:  move.w  (sp)+, d0
        lea     $100(a2), a2
        dbf     d0, .each
        rts

routines:
        dc.l    sign_walker, field_mixer

sign_walker:
        btst    #2, $48(a2)
        beq.s   .out
        tst.w   $5E(a2)
        bmi.s   .negative
        subi.w  #$301, $5E(a2)
        bra.s   .add
.negative:
        addi.w  #$207, $5E(a2)
.add:   move.w  $5E(a2), d1
        ext.l   d1
        add.l   d1, STATE
.out:   rts

field_mixer:
        move.w  $A8(a2), d1
        add.w   $5E(a2), d1
        move.w  d1, $5E(a2)
        ext.l   d1
        eor.l   d1, STATE
        rts

mark:
        bset    #4, $DE(a2)
        move.b  $DE(a2), d1
        add.b   d1, STATE+3
        rts

error_trap:
        nop
        bra.s   error_trap
