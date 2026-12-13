; quirk: the skeleton alone: a loop that waits for the vertical blank, a counter in the work RAM
; frames: 120
; expect-log: problems:\s+0$
; expect-log: gotos:\s+0,

case_init:
        move.l  #$12345678, STATE
        rts

case_frame:
        move.l  STATE, d0
        rol.l   #3, d0
        addq.l  #1, d0
        move.l  d0, STATE
        rts

case_vblank:
        rts
