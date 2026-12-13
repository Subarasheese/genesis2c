; quirk: the horizontal blank's handler reads memory through the registers the interrupted code keeps (A1, A2)
; frames: 120
; vector 28 = hblank
; expect-log: problems:\s+0$

LINES  equ WORK
SCROLL equ WORK+$10

case_init:
        lea     LINES, a1
        lea     SCROLL, a2
        move.w  #$8014, VDP_CONTROL         ; the horizontal interrupt on
        move.w  #$8A1F, VDP_CONTROL         ; every 32 lines
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        add.w   (a1), d0
        add.w   (a2), d0
        move.l  d0, STATE
        clr.w   (a1)
        rts

hblank:
        addq.w  #1, (a1)
        move.w  (a1), d7
        add.w   d7, (a2)
        rte
