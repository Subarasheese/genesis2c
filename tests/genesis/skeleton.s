; The frame every case runs in (tests/genesis/run.py puts the case after it): the vectors, a header, the reset,
; the VDP's registers, then a loop that waits for the vertical blank and calls the case's case_frame once a frame.
; The vertical blank counts frames, calls case_vblank and writes the case's checksum (STATE, a long) to the
; background's colour, so the picture follows the case's state as well as the work RAM does.
; A case defines case_init, case_frame and case_vblank; "; vector N = VALUE" in the case puts VALUE in vector N.

VDP_DATA    equ $C00000
VDP_CONTROL equ $C00004
FLAG        equ $FF0000         ; set by the vertical blank, cleared by the loop
FRAMES      equ $FF0004         ; frames counted by the vertical blank
STATE       equ $FF0008         ; the case's checksum
WORK        equ $FF0100         ; the case's own RAM from here
STACK_TOP   equ $FFFE00
Z80_RAM     equ $A00000
Z80_BUS     equ $A11100
Z80_RESET   equ $A11200

        org 0
vectors:
        dc.l VECTOR_0, VECTOR_1, VECTOR_2, VECTOR_3, VECTOR_4, VECTOR_5, VECTOR_6, VECTOR_7
        dc.l VECTOR_8, VECTOR_9, VECTOR_10, VECTOR_11, VECTOR_12, VECTOR_13, VECTOR_14, VECTOR_15
        dc.l VECTOR_16, VECTOR_17, VECTOR_18, VECTOR_19, VECTOR_20, VECTOR_21, VECTOR_22, VECTOR_23
        dc.l VECTOR_24, VECTOR_25, VECTOR_26, VECTOR_27, VECTOR_28, VECTOR_29, VECTOR_30, VECTOR_31
        dc.l VECTOR_32, VECTOR_33, VECTOR_34, VECTOR_35, VECTOR_36, VECTOR_37, VECTOR_38, VECTOR_39
        dc.l VECTOR_40, VECTOR_41, VECTOR_42, VECTOR_43, VECTOR_44, VECTOR_45, VECTOR_46, VECTOR_47
        dc.l VECTOR_48, VECTOR_49, VECTOR_50, VECTOR_51, VECTOR_52, VECTOR_53, VECTOR_54, VECTOR_55
        dc.l VECTOR_56, VECTOR_57, VECTOR_58, VECTOR_59, VECTOR_60, VECTOR_61, VECTOR_62, VECTOR_63

        org $100
        dc.b "SEGA MEGA DRIVE "
        dc.b "(C)TEST 2026.DEC"
        org $200

reset:
        move.w  #$2700, sr
        lea     STACK_TOP, sp
        move.w  #$8004, VDP_CONTROL         ; no horizontal interrupt
        move.w  #$8174, VDP_CONTROL         ; display, vertical interrupt, DMA, mode 5
        move.w  #$8700, VDP_CONTROL         ; the background: colour 0
        move.w  #$8C81, VDP_CONTROL         ; 320 pixels wide
        move.w  #$8F02, VDP_CONTROL         ; the data port steps 2 bytes
        lea     $FF0000, a0
        move.w  #$3FFF, d0
.clear: clr.l   (a0)+
        dbf     d0, .clear
        jsr     case_init
        move.w  #$2300, sr
main_loop:
        tst.b   FLAG
        beq.s   main_loop
        clr.b   FLAG
        jsr     case_frame
        bra.s   main_loop

vblank:
        movem.l d0-d7/a0-a6, -(sp)
        move.b  #1, FLAG
        addq.l  #1, FRAMES
        jsr     case_vblank
        move.l  #$C0000000, VDP_CONTROL     ; CRAM 0: the background
        move.l  STATE, d0
        move.l  d0, d1
        swap    d1
        eor.w   d1, d0
        andi.w  #$0EEE, d0
        move.w  d0, VDP_DATA
        movem.l (sp)+, d0-d7/a0-a6
        rte

no_interrupt:
        rte

; load_z80: copies the bytes from A0 up to A1 into the Z80's RAM and starts the Z80 there (a case with "; z80: run")
load_z80:
        move.w  #$100, Z80_BUS
        move.w  #$100, Z80_RESET
.wait:  btst    #0, Z80_BUS
        bne.s   .wait
        lea     Z80_RAM, a2
.copy:  move.b  (a0)+, (a2)+
        cmpa.l  a1, a0
        bcs.s   .copy
        move.w  #0, Z80_RESET
        moveq   #15, d0
.hold:  dbf     d0, .hold
        move.w  #0, Z80_BUS
        move.w  #$100, Z80_RESET
        rts

stuck:
        bra.s   stuck

