; quirk: compiled functions that end by branching to an epilogue they share (MOVEM back, UNLK, RTS), which ends
; quirk: each one's LINK frame
; frames: 120
; expect-log: problems:\s+0$
; expect-log: compiled:.*kept in memory

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, -(sp)
        jsr     c_first
        addq.l  #4, sp
        move.l  d0, -(sp)
        jsr     c_second
        addq.l  #4, sp
        move.l  d0, -(sp)
        jsr     c_third
        addq.l  #4, sp
        move.l  d0, STATE
        jsr     c_fourth
        rts

c_first:
        link    a6, #-4
        movem.l d2-d3/a2, -(sp)
        move.l  8(a6), d0
        addi.l  #$1357, d0
        move.l  d0, -4(a6)
        bra.w   epilogue

c_second:
        link    a6, #-4
        movem.l d2-d3/a2, -(sp)
        move.l  8(a6), d0
        rol.l   #3, d0
        move.l  d0, -4(a6)
        btst    #0, FRAMES+3
        beq.w   epilogue
        not.l   -4(a6)
        bra.w   epilogue

c_third:
        link    a6, #-4
        movem.l d2-d3/a2, -(sp)
        move.l  8(a6), d0
        eor.l   d0, -4(a6)
        move.l  d0, -4(a6)
        bra.w   epilogue

; the epilogue the three share: the result from the frame's local
epilogue:
        move.l  -4(a6), d0
        movem.l (sp)+, d2-d3/a2
        unlk    a6
        rts

c_fourth:
        link    a6, #0
        unlk    a6
        rts
