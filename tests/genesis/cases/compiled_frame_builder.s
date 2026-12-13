; quirk: a routine that builds its caller's frame: it pops its return address into a register, pushes on the
; quirk: caller's stack (LINK, MOVEM), pushes the address back and returns; the caller ends the frame in an
; quirk: epilogue it branches to
; frames: 120
; expect-log: problems:\s+0$
; expect-log: compiled:.*kept in memory

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, -(sp)
        jsr     c_sender
        addq.l  #4, sp
        move.l  d0, -(sp)
        jsr     c_other_sender
        addq.l  #4, sp
        move.l  d0, STATE
        jsr     c_spare_a
        jsr     c_spare_b
        jsr     c_spare_c
        rts

; builds the frame of the function that calls it
build_frame:
        movea.l (sp)+, a0
        link    a6, #-4
        movem.l d2-d4, -(sp)
        move.l  a0, -(sp)
        rts

; d0 = c_sender(long @8)
c_sender:
        jsr     build_frame
        move.l  8(a6), d0
        addi.l  #$2222, d0
        move.l  d0, -4(a6)
        bra.w   sender_end

; d0 = c_other_sender(long @8)
c_other_sender:
        jsr     build_frame
        move.l  8(a6), d0
        ror.l   #3, d0
        move.l  d0, -4(a6)
        bra.w   sender_end

sender_end:
        move.l  -4(a6), d0
        movem.l (sp)+, d2-d4
        unlk    a6
        rts

c_spare_a:
        link    a6, #0
        unlk    a6
        rts

c_spare_b:
        link    a6, #0
        unlk    a6
        rts

c_spare_c:
        link    a6, #0
        unlk    a6
        rts
