; quirk: code the program copies to the work RAM and calls there: the C takes it from a reference run (--jumps
; quirk: --ram-code) and runs it on the translated instructions
; frames: 120
; jumps: run
; expect-log: problems:\s+0$

RAM_ROUTINE equ $FF2000

case_init:
        lea     routine_start(pc), a0
        lea     RAM_ROUTINE, a1
        move.w  #(routine_end-routine_start)/2-1, d0
.copy:  move.w  (a0)+, (a1)+
        dbf     d0, .copy
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        jsr     RAM_ROUTINE
        move.l  d0, STATE
        rts

routine_start:
        addi.l  #$2468, d0
        ror.l   #3, d0
        rts
routine_end:
