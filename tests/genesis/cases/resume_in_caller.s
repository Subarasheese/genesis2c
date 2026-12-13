; quirk: a routine that drops its own return address and branches into its caller ("addq.l #4,sp; bra X"): the
; quirk: caller goes on at X when it does (resume_at)
; frames: 120
; expect-log: problems:\s+0$
; expect-c: resume_at|left_caller

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d2
        jsr     check_bit
        addq.l  #1, d2
        bra.s   frame_done
frame_skip:
        subq.l  #3, d2
        rol.l   #1, d2
frame_done:
        move.l  d2, STATE
        rts

check_bit:
        btst    #0, FRAMES+3
        beq.s   .normal
        addq.l  #4, sp
        bra.w   frame_skip
.normal:
        rts
