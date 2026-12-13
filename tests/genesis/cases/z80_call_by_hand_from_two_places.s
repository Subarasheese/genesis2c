; quirk: a Z80 call made by hand ("push hl", then a jump through a table whose handler's RET goes to what was pushed)
; quirk: reached two ways, each loading HL with its own return address just before: "ld hl,back_1; jp push" and
; quirk: "ld hl,back_2" falling into the push; each way goes on at its own address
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
        dc.b    $3A, $00, $18              ; 0004  ld a,($1800)
        dc.b    $3C                        ; 0007  inc a
        dc.b    $32, $00, $18              ; 0008  ld ($1800),a
        dc.b    $CB, $47                   ; 000B  bit 0,a
        dc.b    $20, $06                   ; 000D  jr nz,$0015
        dc.b    $21, $29, $00              ; 000F  ld hl,$0029
        dc.b    $C3, $18, $00              ; 0012  jp $0018
        dc.b    $21, $2F, $00              ; 0015  ld hl,$002F
        dc.b    $E5                        ; 0018  push hl
        dc.b    $0F                        ; 0019  rrca
        dc.b    $E6, $01                   ; 001A  and $01
        dc.b    $87                        ; 001C  add a,a
        dc.b    $4F                        ; 001D  ld c,a
        dc.b    $06, $00                   ; 001E  ld b,$00
        dc.b    $21, $35, $00              ; 0020  ld hl,$0035
        dc.b    $09                        ; 0023  add hl,bc
        dc.b    $7E                        ; 0024  ld a,(hl)
        dc.b    $23                        ; 0025  inc hl
        dc.b    $66                        ; 0026  ld h,(hl)
        dc.b    $6F                        ; 0027  ld l,a
        dc.b    $E9                        ; 0028  jp (hl)
        dc.b    $21, $01, $18              ; 0029  ld hl,$1801
        dc.b    $34                        ; 002C  inc (hl)
        dc.b    $18, $D5                   ; 002D  jr $0004
        dc.b    $21, $02, $18              ; 002F  ld hl,$1802
        dc.b    $34                        ; 0032  inc (hl)
        dc.b    $18, $CF                   ; 0033  jr $0004
        dc.b    $39, $00, $3E, $00         ; 0035  dw $0039, $003E
        dc.b    $21, $03, $18              ; 0039  ld hl,$1803
        dc.b    $34                        ; 003C  inc (hl)
        dc.b    $C9                        ; 003D  ret
        dc.b    $21, $04, $18              ; 003E  ld hl,$1804
        dc.b    $34                        ; 0041  inc (hl)
        dc.b    $34                        ; 0042  inc (hl)
        dc.b    $C9                        ; 0043  ret
z80_end:
        even
