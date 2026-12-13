; quirk: a jump by an offset records in the ROM hold ("move.w $24(a0),d0" then "jmp modes(pc,d0.w)" over a table
; quirk: of branches), the record picked by an index the code reads from the RAM: the words past the ones the index
; quirk: takes, read as more offsets, lead into data that reads as code (twenty ORIs) before an invalid word. No case
; quirk: of the jump goes there, and no function starts there
; frames: 120
; jumps: run
; expect-log: problems:\s+0$
; forbid-log: no code at

PICK equ WORK

case_init:
        rts

case_vblank:
        rts

case_frame:
        eori.w  #2, PICK
        bsr.w   by_record
        rts

by_record:
        lea     records(pc), a0
        adda.w  PICK, a0
        move.w  $24(a0), d0
        jmp     modes(pc,d0.w)
modes:  bra.w   mode_a
        bra.w   mode_b
mode_a: addq.l  #1, STATE
        rts
mode_b: addq.l  #3, STATE
        move.l  STATE, d1
        lsr.l   #1, d1
        eor.l   d1, STATE
        rts

        even
records:
        dc.b    $11, $11, $11, $11, $11, $11
        dc.b    $11, $11, $11, $11, $11, $11
        dc.b    $11, $11, $11, $11, $11, $11
        dc.b    $11, $11, $11, $11, $11, $11
        dc.b    $11, $11, $11, $11, $11, $11
        dc.b    $11, $11, $11, $11, $11, $11
        dc.w    0
        dc.w    4
        dc.w    words_like_code-modes
        dc.w    $1C42
words_like_code:
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.w    $1C42
        dc.w    $1C42
