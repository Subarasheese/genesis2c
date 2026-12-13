; quirk: pushed continuations inside each other: "pea outer_done.l", and on one way of the code that follows a
; quirk: second "pea inner_done.l" before its RTS. That RTS goes to inner_done, whose RTS goes to outer_done, whose
; quirk: RTS returns to the caller. The inner pea is a call of its own, coming back at its continuation
; frames: 180
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        bsr.w   chained
        rts

chained:
        pea     outer_done.l
        move.l  FRAMES, d0
        btst    #1, d0
        beq.s   .inner
        addq.l  #1, STATE
        rts
.inner: pea     inner_done.l
        addq.l  #5, STATE
        rts

        nop
inner_done:
        move.l  STATE, d1
        lsl.l   #1, d1
        eor.l   d1, STATE
        rts

        nop
outer_done:
        addi.l  #$100, STATE
        rts
