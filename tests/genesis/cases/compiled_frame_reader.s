; quirk: a routine with no frame of its own, called from compiled functions, that reads and writes its caller's
; quirk: locals and arguments through the caller's A6
; frames: 120
; expect-log: problems:\s+0$
; expect-log: compiled:.*kept in memory

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.w  FRAMES+2, -(sp)
        move.l  STATE, -(sp)
        jsr     c_outer
        addq.l  #6, sp
        move.l  d0, STATE
        jsr     c_spare_a
        jsr     c_spare_b
        rts

; d0 = c_outer(long seed @8, word n @12)
c_outer:
        link    a6, #-6
        movem.l d2/a2, -(sp)
        move.l  8(a6), -4(a6)
        move.w  12(a6), -6(a6)
        jsr     mix_callers_locals
        jsr     mix_callers_locals
        move.l  -4(a6), d0
        movem.l (sp)+, d2/a2
        unlk    a6
        rts

; works on the locals of whichever compiled function called it
mix_callers_locals:
        move.w  -6(a6), d1
        ext.l   d1
        move.l  -4(a6), d0
        add.l   d1, d0
        rol.l   #5, d0
        move.l  d0, -4(a6)
        addq.w  #1, -6(a6)
        rts

c_spare_a:
        link    a6, #0
        jsr     c_spare_b
        unlk    a6
        rts

c_spare_b:
        link    a6, #-2
        clr.w   -2(a6)
        jsr     c_spare_c
        unlk    a6
        rts

c_spare_c:
        link    a6, #0
        unlk    a6
        rts
