; quirk: a Z80 call made by hand ("ld hl,back; push hl", then a jump through a table) whose handler drops two
; quirk: return addresses ("pop hl; pop hl; ret"): the one pushed and its caller's, so it returns two levels up, to
; quirk: the caller of the code that made the call (on the Z80 the handler's RET goes to the pushed address: one
; quirk: level, not two)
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
        dc.b    $CD, $16, $00              ; 000D  call $0016
        dc.b    $21, $06, $18              ; 0010  ld hl,$1806
        dc.b    $34                        ; 0013  inc (hl)
        dc.b    $C9                        ; 0014  ret
        dc.b    $00                        ; 0015  nop
        dc.b    $21, $30, $00              ; 0016  ld hl,$0030
        dc.b    $E5                        ; 0019  push hl
        dc.b    $3A, $00, $18              ; 001A  ld a,($1800)
        dc.b    $3C                        ; 001D  inc a
        dc.b    $32, $00, $18              ; 001E  ld ($1800),a
        dc.b    $E6, $01                   ; 0021  and $01
        dc.b    $87                        ; 0023  add a,a
        dc.b    $4F                        ; 0024  ld c,a
        dc.b    $06, $00                   ; 0025  ld b,$00
        dc.b    $21, $35, $00              ; 0027  ld hl,$0035
        dc.b    $09                        ; 002A  add hl,bc
        dc.b    $7E                        ; 002B  ld a,(hl)
        dc.b    $23                        ; 002C  inc hl
        dc.b    $66                        ; 002D  ld h,(hl)
        dc.b    $6F                        ; 002E  ld l,a
        dc.b    $E9                        ; 002F  jp (hl)
        dc.b    $21, $07, $18              ; 0030  ld hl,$1807
        dc.b    $34                        ; 0033  inc (hl)
        dc.b    $C9                        ; 0034  ret
        dc.b    $39, $00, $3E, $00         ; 0035  dw $0039, $003E
        dc.b    $21, $03, $18              ; 0039  ld hl,$1803
        dc.b    $34                        ; 003C  inc (hl)
        dc.b    $C9                        ; 003D  ret
        dc.b    $21, $04, $18              ; 003E  ld hl,$1804
        dc.b    $34                        ; 0041  inc (hl)
        dc.b    $E1                        ; 0042  pop hl
        dc.b    $E1                        ; 0043  pop hl
        dc.b    $C9                        ; 0044  ret
z80_end:
        even
