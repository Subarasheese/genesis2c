; quirk: a jump into another instruction's operand: the word after "move.w #$4E71, d0" is run as a NOP of its own
; frames: 120
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d1
        btst    #0, FRAMES+3
        bne.s   inside
both:
        move.w  #$4E71, d0
        addq.l  #3, d1
        move.l  d1, STATE
        rts
inside  equ both+2
