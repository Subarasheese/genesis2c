; quirk: a Z80 routine that saves and restores HL around a call, then on one way drops its return address ("pop hl;
; quirk: ret"): it returns to its caller's caller, and its caller's code after the call does not run
; frames: 180
; z80: run

case_init:
        lea     z80_program, a0
        lea     z80_end, a1
        jsr     load_z80
        rts

case_vblank:
        rts

case_frame:
        addq.l  #1, STATE
        rts

z80_program:
        dc.b    $F3                        ; 0000  di
        dc.b    $31, $F0, $1F              ; 0001  ld sp,$1FF0
        dc.b    $CD, $0D, $00              ; 0004  call $000D
        dc.b    $21, $05, $18              ; 0007  ld hl,$1805
        dc.b    $34                        ; 000A  inc (hl)
        dc.b    $18, $F7                   ; 000B  jr $0004
        dc.b    $CD, $15, $00              ; 000D  call $0015
        dc.b    $21, $06, $18              ; 0010  ld hl,$1806
        dc.b    $34                        ; 0013  inc (hl)
        dc.b    $C9                        ; 0014  ret
        dc.b    $E5                        ; 0015  push hl
        dc.b    $CD, $20, $00              ; 0016  call $0020
        dc.b    $E1                        ; 0019  pop hl
        dc.b    $E6, $01                   ; 001A  and $01
        dc.b    $C8                        ; 001C  ret z
        dc.b    $E1                        ; 001D  pop hl
        dc.b    $C9                        ; 001E  ret
        dc.b    $00                        ; 001F  nop
        dc.b    $3A, $00, $18              ; 0020  ld a,($1800)
        dc.b    $3C                        ; 0023  inc a
        dc.b    $32, $00, $18              ; 0024  ld ($1800),a
        dc.b    $C9                        ; 0027  ret
z80_end:
        even
