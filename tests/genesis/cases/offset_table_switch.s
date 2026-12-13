; quirk: a jump through a table of word offsets read PC-relative (a game's modes), a switch from the ROM alone
; frames: 120
; expect-log: problems:\s+0$
; expect-c: switch \(

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  FRAMES, d0
        andi.w  #3, d0
        add.w   d0, d0
        move.w  .table(pc,d0.w), d1
        jmp     .table(pc,d1.w)
.table: dc.w    .mode0-.table, .mode1-.table, .mode2-.table, .mode3-.table
.mode0: addi.l  #$11, STATE
        rts
.mode1: move.l  STATE, d0
        lsl.l   #1, d0
        move.l  d0, STATE
        rts
.mode2: eori.l  #$5A5A, STATE
        rts
.mode3: subq.l  #7, STATE
        rts
