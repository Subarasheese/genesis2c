; quirk: a routine that drops its caller's return address and returns ("addq.l #4,sp; rts"): it returns past its
; quirk: caller, to the caller's caller
; frames: 120
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d2
        jsr     outer
        addq.l  #2, d2
        move.l  d2, STATE
        rts

outer:
        jsr     inner
        eori.l  #$F0F0, d2
        rts

inner:
        addq.l  #5, d2
        btst    #1, FRAMES+3
        beq.s   .normal
        addq.l  #4, sp
.normal:
        rts
