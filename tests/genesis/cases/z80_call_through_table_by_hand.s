; quirk: a Z80 program that calls through a table by hand: "ld hl,back; push hl", the table's entry read into HL
; quirk: by a short routine it calls ("ld c,a; ld b,0; add hl,bc; add hl,bc; ld a,(hl); inc hl; ld h,(hl); ld l,a;
; quirk: ret"), then "jp (hl)": each handler's RET goes to the pushed address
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
        dc.b    $E6, $03                   ; 000B  and $03
        dc.b    $21, $18, $00              ; 000D  ld hl,$0018
        dc.b    $E5                        ; 0010  push hl
        dc.b    $21, $24, $00              ; 0011  ld hl,$0024
        dc.b    $CD, $1A, $00              ; 0014  call $001A
        dc.b    $E9                        ; 0017  jp (hl)
        dc.b    $18, $EA                   ; 0018  jr $0004
        dc.b    $4F                        ; 001A  ld c,a
        dc.b    $06, $00                   ; 001B  ld b,$00
        dc.b    $09                        ; 001D  add hl,bc
        dc.b    $09                        ; 001E  add hl,bc
        dc.b    $7E                        ; 001F  ld a,(hl)
        dc.b    $23                        ; 0020  inc hl
        dc.b    $66                        ; 0021  ld h,(hl)
        dc.b    $6F                        ; 0022  ld l,a
        dc.b    $C9                        ; 0023  ret
        dc.b    $2C, $00, $31, $00         ; 0024  dw $002C, $0031
        dc.b    $37, $00, $3E, $00         ; 0028  dw $0037, $003E
        dc.b    $21, $01, $18              ; 002C  ld hl,$1801
        dc.b    $34                        ; 002F  inc (hl)
        dc.b    $C9                        ; 0030  ret
        dc.b    $21, $02, $18              ; 0031  ld hl,$1802
        dc.b    $34                        ; 0034  inc (hl)
        dc.b    $34                        ; 0035  inc (hl)
        dc.b    $C9                        ; 0036  ret
        dc.b    $3A, $01, $18              ; 0037  ld a,($1801)
        dc.b    $32, $03, $18              ; 003A  ld ($1803),a
        dc.b    $C9                        ; 003D  ret
        dc.b    $21, $04, $18              ; 003E  ld hl,$1804
        dc.b    $35                        ; 0041  dec (hl)
        dc.b    $C9                        ; 0042  ret
z80_end:
        even
