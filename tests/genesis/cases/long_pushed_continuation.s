; quirk: a pushed continuation whose code runs long before its RTS (120 instructions and a loop): the code that
; quirk: follows the pea is still a call by hand of it, however far its RTS
; frames: 180
; expect-log: problems:\s+0$

case_init:
        rts

case_vblank:
        rts

case_frame:
        bsr.w   long_run
        rts

long_run:
        pea     long_done.l
        moveq   #0, d0
        moveq   #0, d1
        moveq   #0, d2
        moveq   #0, d3
        moveq   #0, d4
        moveq   #0, d5
        moveq   #0, d6
        addi.l  #1, d0
        addi.l  #2, d1
        addi.l  #3, d2
        addi.l  #4, d3
        addi.l  #5, d4
        addi.l  #6, d5
        addi.l  #7, d6
        addi.l  #8, d0
        addi.l  #9, d1
        addi.l  #10, d2
        addi.l  #11, d3
        addi.l  #12, d4
        addi.l  #13, d5
        addi.l  #14, d6
        addi.l  #15, d0
        addi.l  #16, d1
        addi.l  #17, d2
        addi.l  #18, d3
        addi.l  #19, d4
        addi.l  #20, d5
        addi.l  #21, d6
        addi.l  #22, d0
        addi.l  #23, d1
        addi.l  #24, d2
        addi.l  #25, d3
        addi.l  #26, d4
        addi.l  #27, d5
        addi.l  #28, d6
        addi.l  #29, d0
        addi.l  #30, d1
        addi.l  #31, d2
        addi.l  #32, d3
        addi.l  #33, d4
        addi.l  #34, d5
        addi.l  #35, d6
        addi.l  #36, d0
        addi.l  #37, d1
        addi.l  #38, d2
        addi.l  #39, d3
        addi.l  #40, d4
        addi.l  #41, d5
        addi.l  #42, d6
        addi.l  #43, d0
        addi.l  #44, d1
        addi.l  #45, d2
        addi.l  #46, d3
        addi.l  #47, d4
        addi.l  #48, d5
        addi.l  #49, d6
        addi.l  #50, d0
        addi.l  #51, d1
        addi.l  #52, d2
        addi.l  #53, d3
        addi.l  #54, d4
        addi.l  #55, d5
        addi.l  #56, d6
        addi.l  #57, d0
        addi.l  #58, d1
        addi.l  #59, d2
        addi.l  #60, d3
        addi.l  #61, d4
        addi.l  #62, d5
        addi.l  #63, d6
        addi.l  #64, d0
        addi.l  #65, d1
        addi.l  #66, d2
        addi.l  #67, d3
        addi.l  #68, d4
        addi.l  #69, d5
        addi.l  #70, d6
        addi.l  #71, d0
        addi.l  #72, d1
        addi.l  #73, d2
        addi.l  #74, d3
        addi.l  #75, d4
        addi.l  #76, d5
        addi.l  #77, d6
        addi.l  #78, d0
        addi.l  #79, d1
        addi.l  #80, d2
        addi.l  #81, d3
        addi.l  #82, d4
        addi.l  #83, d5
        addi.l  #84, d6
        addi.l  #85, d0
        addi.l  #86, d1
        addi.l  #87, d2
        addi.l  #88, d3
        addi.l  #89, d4
        addi.l  #90, d5
        addi.l  #91, d6
        addi.l  #92, d0
        addi.l  #93, d1
        addi.l  #94, d2
        addi.l  #95, d3
        addi.l  #96, d4
        addi.l  #97, d5
        addi.l  #98, d6
        addi.l  #99, d0
        addi.l  #100, d1
        addi.l  #101, d2
        addi.l  #102, d3
        addi.l  #103, d4
        addi.l  #104, d5
        addi.l  #105, d6
        addi.l  #106, d0
        addi.l  #107, d1
        addi.l  #108, d2
        addi.l  #109, d3
        addi.l  #110, d4
        addi.l  #111, d5
        addi.l  #112, d6
        addi.l  #113, d0
        addi.l  #114, d1
        addi.l  #115, d2
        addi.l  #116, d3
        addi.l  #117, d4
        addi.l  #118, d5
        addi.l  #119, d6
        addi.l  #120, d0
        moveq   #3, d7
.loop:  add.l   d0, d1
        add.l   d2, d3
        add.l   d4, d5
        dbf     d7, .loop
        add.l   d1, d3
        add.l   d5, d3
        add.l   d6, d3
        add.l   d3, STATE
        rts

        nop
long_done:
        move.l  STATE, d0
        swap    d0
        eor.l   d0, STATE
        rts
