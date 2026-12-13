; quirk: the vertical blank's vector points into the work RAM, where the program writes "jmp handler"
; frames: 120
; jumps: run
; vector 30 = $FFFFF0
; expect-log: problems:\s+0$

case_init:
        move.w  #$4EF9, $FFFFF0
        move.l  #vblank, $FFFFF2
        rts

case_vblank:
        addi.l  #$55, STATE
        rts

case_frame:
        move.l  STATE, d0
        rol.l   #1, d0
        move.l  d0, STATE
        rts
