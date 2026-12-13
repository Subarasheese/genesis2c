; quirk: compiled code that pushes a data address as a call's argument ("move.l #table,-(sp)" then "jsr"), the
; quirk: instruction Sonic 3 plants a return address with: the data reads as code (twenty ORIs) before an invalid
; quirk: word, and no function starts there
; frames: 120
; expect-log: problems:\s+0$
; forbid-log: no code at

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  #words_like_code, -(sp)
        jsr     sum_words
        addq.l  #4, sp
        move.l  #words_like_code+40, -(sp)
        pea     (6).w
        jsr     sum_more
        addq.l  #8, sp
        rts

sum_words:
        movea.l 4(sp), a0
        move.w  2(a0), d0
        ext.l   d0
        add.l   d0, STATE
        rts

sum_more:
        movea.l 8(sp), a0
        move.l  4(sp), d1
        add.w   (a0), d1
        add.l   d1, STATE
        rts

        even
words_like_code:
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.l    $00000012, $00000012, $00000012, $00000012, $00000012
        dc.w    $1C42
        dc.w    $1C42
