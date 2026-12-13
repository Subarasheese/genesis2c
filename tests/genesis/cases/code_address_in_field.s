; quirk: a routine's address taken PC-relative ("lea routine(pc),a2") and stored in an object's field, later
; quirk: called through the field (the call's targets from a run): the stored address is code, no table
; frames: 120
; jumps: run
; expect-log: problems:\s+0$

OBJECT equ WORK

case_init:
        lea     OBJECT, a1
        lea     grow(pc), a2
        move.l  a2, $2A(a1)
        rts

case_vblank:
        rts

case_frame:
        lea     OBJECT, a1
        movea.l $2A(a1), a2
        jsr     (a2)
        rts

grow:
        addi.l  #$77, STATE
        btst    #2, FRAMES+3
        beq.s   .stay
        lea     shrink(pc), a2
        move.l  a2, $2A(a1)
.stay:  rts

shrink:
        subi.l  #$31, STATE
        btst    #3, FRAMES+3
        beq.s   .stay
        lea     grow(pc), a2
        move.l  a2, $2A(a1)
.stay:  rts
