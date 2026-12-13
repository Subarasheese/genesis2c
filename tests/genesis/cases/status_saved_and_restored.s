; quirk: the status register read into a data register and written back from it ("move sr,d0 ... move d0,sr"),
; quirk: and pushed by a routine that returns with it on the stack, for its caller to pop: the code never leaves supervisor mode
; frames: 120
; expect-log: problems:\s+0$
; forbid-log: may leave supervisor mode

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d3
        move.w  #$2700, sr
        addq.l  #1, d3
        move    sr, d0
        movea.w a0, a5
        move    d0, sr
        move.w  #$2300, sr
        jsr     mask_interrupts
        rol.l   #2, d3
        move    (sp)+, sr
        move.l  d3, STATE
        rts

mask_interrupts:
        movea.l (sp)+, a0
        move    sr, -(sp)
        move.l  a0, -(sp)
        move.w  #$2700, sr
        rts

