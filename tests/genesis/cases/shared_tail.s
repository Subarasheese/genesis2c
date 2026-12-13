; quirk: routines that branch into a tail they share, which returns for each of them
; frames: 120
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        jsr     tail_a
        jsr     tail_b
        move.l  d0, STATE
        rts

tail_a:
        addi.l  #$101, d0
        bra.s   common_tail
tail_b:
        ror.l   #3, d0
        btst    #2, FRAMES+3
        bne.s   common_tail
        not.l   d0
common_tail:
        move.l  FRAMES, d1
        eor.l   d1, d0
        rts
