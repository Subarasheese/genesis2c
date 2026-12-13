; quirk: a loop over objects entered in two places (a branch into its middle skips the first object's update):
; quirk: the C copies the small block at the top for one way in, and what the copies read and write stays each
; quirk: object's own field (a node's note goes by its id: one nobody kept would lend its field to a new node)
; frames: 180
; expect-log: problems:\s+0$

OBJECTS equ $FF8000

case_init:
        lea     OBJECTS, a2
        moveq   #7, d1
.each:  move.w  d1, (a2)
        move.w  d1, 4(a2)
        lsl.w   #4, 4(a2)
        move.w  #3, 6(a2)
        lea     $20(a2), a2
        dbf     d1, .each
        rts

case_vblank:
        rts

case_frame:
        lea     OBJECTS, a2
        bsr.w   walk
        lea     OBJECTS+$40, a2
        bsr.w   walk
        rts

walk:
        moveq   #5, d1
        btst    #0, FRAMES+3
        beq.s   .middle
.top:   addq.w  #1, 4(a2)
        subq.w  #1, 6(a2)
.middle:
        move.w  4(a2), d0
        add.w   6(a2), d0
        move.w  d0, 8(a2)
        ext.l   d0
        add.l   d0, STATE
        lea     $20(a2), a2
        dbf     d1, .top
        rts
