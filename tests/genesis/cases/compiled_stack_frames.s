; quirk: code a C compiler wrote: LINK frames whose A6 the MOVEM after them saves and puts back, arguments on the
; quirk: stack, results in D0; a routine that reads its arguments through "movea.w sp,a3", and one that saves A6
; quirk: with MOVEM and reads SP so, whose caller reads its own frame after the call
; frames: 120
; expect-log: problems:\s+0$
; expect-log: compiled:.*kept in memory
; forbid-c: \br15\b

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, -(sp)
        move.w  FRAMES+2, -(sp)
        jsr     c_outer
        addq.l  #6, sp
        move.l  d0, STATE
        jsr     c_spare
        rts

; d0 = c_outer(word n @8, long seed @10)
c_outer:
        link    a6, #-4
        movem.l d1-d6/a6, -(sp)
        move.w  8(a6), d1
        ext.l   d1
        move.l  d1, -4(a6)
        ori.l   #$FF0000, -4(a6)
        move.w  #3, -(sp)
        move.w  8(a6), -(sp)
        jsr     word_arguments
        addq.l  #4, sp
        move.l  d0, d2
        move.l  10(a6), -(sp)
        move.l  -4(a6), -(sp)
        jsr     c_pick
        addq.l  #8, sp
        add.l   d2, d0
        move.l  d0, -(sp)
        jsr     c_followed
        addq.l  #4, sp
        add.l   10(a6), d0
        move.l  -4(a6), d1
        eor.l   d1, d0
        movem.l (sp)+, d1-d6/a6
        unlk    a6
        rts

; d0 = (word @4 + word @6) * 5, read through a copy of SP's low word
word_arguments:
        movea.w sp, a3
        move.w  4(a3), d0
        add.w   6(a3), d0
        mulu.w  #5, d0
        rts

; d0 = one of its two arguments, by the frame count's low bit
c_pick:
        link    a6, #0
        movem.l d1-d6/a6, -(sp)
        btst    #0, FRAMES+3
        beq.s   .first
        move.l  12(a6), d0
        bra.s   .done
.first:
        move.l  8(a6), d0
.done:
        movem.l (sp)+, d1-d6/a6
        unlk    a6
        rts

; d0 = its argument turned, with a local; reads SP as a word, so its stack is followed as a variable
c_followed:
        link    a6, #-8
        movem.l d1-d6/a6, -(sp)
        movea.w sp, a3
        move.l  (a3), d1
        move.l  8(a6), d0
        move.l  d0, -8(a6)
        rol.l   #7, d0
        add.l   -8(a6), d0
        movem.l (sp)+, d1-d6/a6
        unlk    a6
        rts

c_spare:
        link    a6, #0
        unlk    a6
        rts
