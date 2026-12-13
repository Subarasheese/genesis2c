; quirk: an interrupt's handler that reads memory through a register the interrupted code set and keeps (A6):
; quirk: what the registers carry goes in globals
; frames: 120
; expect-log: problems:\s+0$

TABLE equ WORK

case_init:
        lea     TABLE, a6
        move.l  #$1111, (a6)
        rts

case_vblank:
        move.l  (a6), d0
        rol.l   #1, d0
        addq.l  #1, d0
        move.l  d0, (a6)
        rts

case_frame:
        move.l  STATE, d0
        add.l   (a6), d0
        move.l  d0, STATE
        rts
