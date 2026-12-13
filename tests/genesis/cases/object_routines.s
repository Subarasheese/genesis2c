; quirk: objects in the work RAM, each with its routine's address in a field: a loop over them calls through it,
; quirk: and a routine may store the next one there (a jump the ROM alone does not resolve)
; frames: 120
; jumps: run
; expect-log: problems:\s+0$

OBJECTS     equ WORK
OBJECT_SIZE equ $20
COUNT       equ 4

case_init:
        lea     OBJECTS, a0
        moveq   #COUNT-1, d0
.next:  move.l  #walker, (a0)
        move.w  d0, 4(a0)
        lea     OBJECT_SIZE(a0), a0
        dbf     d0, .next
        rts

case_vblank:
        rts

case_frame:
        lea     OBJECTS, a0
        moveq   #COUNT-1, d7
.each:  movea.l (a0), a1
        jsr     (a1)
        lea     OBJECT_SIZE(a0), a0
        dbf     d7, .each
        rts

walker:
        addq.w  #3, 4(a0)
        move.w  4(a0), d0
        ext.l   d0
        add.l   d0, STATE
        cmpi.w  #40, 4(a0)
        blt.s   .stay
        move.l  #jumper, (a0)
.stay:  rts

jumper:
        subq.w  #7, 4(a0)
        move.l  STATE, d0
        rol.l   #3, d0
        move.l  d0, STATE
        tst.w   4(a0)
        bgt.s   .stay
        move.l  #walker, (a0)
.stay:  rts
