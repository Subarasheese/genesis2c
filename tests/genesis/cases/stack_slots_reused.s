; quirk: an assembly routine whose stack holds different things in two loops: an address register in one, a
; quirk: count and the register at other places in the next
; frames: 120
; expect-log: problems:\s+0$

TABLE equ WORK

case_init:
        lea     TABLE, a0
        moveq   #15, d0
.fill:  move.w  d0, (a0)+
        dbf     d0, .fill
        rts

case_vblank:
        rts

case_frame:
        lea     TABLE, a4
        move.l  STATE, d2
        moveq   #7, d3
.first: move.l  a4, -(sp)
        add.w   (a4), d2
        addq.l  #2, a4
        movea.l (sp)+, a5
        add.w   2(a5), d2
        dbf     d3, .first
        moveq   #3, d3
.second:
        move.w  d3, -(sp)
        move.l  a4, -(sp)
        rol.l   #1, d2
        movea.l (sp)+, a4
        move.w  (sp)+, d4
        add.w   d4, d2
        dbf     d3, .second
        move.l  d2, STATE
        rts
