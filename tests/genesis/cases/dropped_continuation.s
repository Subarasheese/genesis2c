; quirk: a pushed continuation that one way throws away ("addq.l #4,a7") and then runs on into the continuation's
; quirk: own code, while the other ways reach it through RTSs of routines they branch to: the drop returns as if it
; quirk: took the pushed address, and the caller goes on past the drop
; frames: 180
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        bsr.w   pick
        rts

pick:
        pea     after_pick.l
        move.l  FRAMES, d0
        btst    #0, d0
        bne.w   handler_odd
        btst    #2, d0
        bne.w   handler_four
        addq.l  #4, a7
        addq.l  #7, STATE
        clr.w   WORK
after_pick:
        move.l  STATE, d1
        lsr.l   #2, d1
        add.l   d1, STATE
        rts

handler_odd:
        addq.l  #3, STATE
        rts

handler_four:
        move.w  #$55, WORK
        addi.l  #$40, STATE
        rts
