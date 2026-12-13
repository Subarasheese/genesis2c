; quirk: a branch the program never takes into data that reads as a branch to an odd address: the C stops there
; quirk: (invalid_jump) and the rest is written
; frames: 120
; expect-log: problems:\s+0$
; expect-c: invalid_jump\(

case_init:
        rts

case_vblank:
        rts

case_frame:
        move.l  STATE, d0
        cmpi.l  #$FFFFFFFF, FRAMES
        beq.w   data_bytes
        addi.l  #$3141, d0
        move.l  d0, STATE
        rts

data_bytes:
        dc.w    $6000, $0017, $1234, $5678
