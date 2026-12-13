; quirk: a bytecode interpreter: each opcode word indexes a table of long handler addresses ("jmp (a3)"), the
; quirk: handlers go back to the fetch, and the script's pointer lives in A6
; frames: 120
; jumps: run
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        lea     script, a6
        move.l  STATE, d4
        lea     handlers(pc), a1
fetch:
        move.w  (a6)+, d0
        movea.l (a1,d0.w), a3
        jmp     (a3)
op_add:
        move.w  (a6)+, d1
        ext.l   d1
        add.l   d1, d4
        bra.s   fetch
op_rotate:
        rol.l   #5, d4
        bra.s   fetch
op_frames:
        add.l   FRAMES, d4
        bra.s   fetch
op_end:
        move.l  d4, STATE
        rts
handlers:
        dc.l    op_end, op_add, op_rotate, op_frames
script:
        dc.w    4, $123, 8, 12, 4, -5, 8, 8, 12, 0
