; quirk: exception vectors that point at no code (a divide by zero's), with divisions by a constant and by a
; quirk: register that is never zero: the C has no call of what is not code
; frames: 120
; vector 5 = $0540800C
; vector 6 = $0640800C
; vector 7 = $0740800C
; expect-log: problems:\s+0$
; forbid-c: func_40800C

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        andi.l  #$7FFFF, d0
        divu.w  #$16, d0
        swap    d0
        move.w  FRAMES+2, d1
        ori.w   #1, d1
        move.l  STATE, d2
        andi.l  #$FFFF, d2
        divu.w  d1, d2
        add.l   d2, d0
        addi.l  #$1234, d0
        add.l   d0, STATE
        rts
