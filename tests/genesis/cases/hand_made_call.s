; quirk: a call made by hand: the return address pushed ("pea back(pc)") and the routine branched to
; frames: 120
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        pea     .back(pc)
        bra.w   twist
.back:
        addq.l  #1, d0
        move.l  d0, STATE
        rts

twist:
        eori.l  #$0F0F0F0F, d0
        rol.l   #4, d0
        rts
