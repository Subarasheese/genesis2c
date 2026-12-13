; quirk: compiled code that keeps a function pointer in a register its callees keep (A5) across a call of a
; quirk: function that itself calls through another register (A2), then calls through the kept one
; frames: 120
; jumps: run
; expect-log: problems:\s+0$
; expect-log: compiled:.*kept in memory

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, -(sp)
        jsr     c_dispatch
        addq.l  #4, sp
        move.l  d0, STATE
        rts

; d0 = c_dispatch(long @8)
c_dispatch:
        link    a6, #0
        movem.l d2/a2/a5, -(sp)
        lea     add_some, a5
        btst    #0, FRAMES+3
        beq.s   .keep
        lea     turn_some, a5
.keep:
        move.l  8(a6), -(sp)
        jsr     c_apply_twice
        addq.l  #4, sp
        move.l  d0, -(sp)
        jsr     (a5)
        addq.l  #4, sp
        movem.l (sp)+, d2/a2/a5
        unlk    a6
        rts

; d0 = add_some(add_some(long @8)), through A2
c_apply_twice:
        link    a6, #0
        movem.l a2, -(sp)
        lea     add_some, a2
        move.l  8(a6), -(sp)
        jsr     (a2)
        move.l  d0, (sp)
        jsr     (a2)
        addq.l  #4, sp
        movem.l (sp)+, a2
        unlk    a6
        rts

; d0 = long @8 + $321
add_some:
        link    a6, #0
        move.l  8(a6), d0
        addi.l  #$321, d0
        unlk    a6
        rts

; d0 = long @8 turned
turn_some:
        link    a6, #0
        move.l  8(a6), d0
        swap    d0
        not.l   d0
        unlk    a6
        rts
