/**
 *    Name:        support.h
 *    Description: what a Mega Drive game's Z80 program as C (tools/core/genesis/decompile_z80.py) runs on
 *
 *    The Z80's RAM is the board's 8 KB (md_board.z80_ram), the program's variables lvalues over its bytes (the Z80 is
 *    little endian, as the host is: SOUND_RAM16 is a word of it as the Z80 has it). Its devices (the YM2612, the bank
 *    register, the PSG, the 68000's bus through the bank's window) are reached through the board (z80_read8,
 *    z80_write8), at the time of the timing model the reference keeps too (mdsound.cpp's lazy Z80): every block adds
 *    its cycles where it starts (z80_block), a condition's longer way its extra ones (z80_cycles), every access
 *    happens where its block starts; the Z80 stops for the board, and takes an interrupt, only there.
 */
#ifndef GENESIS_Z80_SUPPORT_H
#define GENESIS_Z80_SUPPORT_H

#include <stddef.h>
#include <stdint.h>

#include "md/machine.h"
#include "mdsound.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---- the Z80's RAM (0000-1FFF, mirrored at 2000-3FFF) ---- */
static inline void *sound_ram_at(uint32_t address)
{
	return &md_board.z80_ram[address & 0x1FFFu];
}
#define SOUND_RAM8(address) (*(uint8_t *)sound_ram_at(address))
#define SOUND_RAM16(address) (*(uint16_t *)sound_ram_at(address))

/* a pointer moved within its 256-byte page (the low byte counted, the high one kept) */
#define IN_PAGE(base, low) (((uint32_t)(base) & 0xFF00u) | (uint32_t)(low))

/* ---- the Z80's bus: its RAM, the YM2612 (4000-4003), the bank register (6000), the PSG (7F11), the 68000's bus
   through the bank's window (8000-FFFF, an access the Z80 waits for) ---- */
uint32_t z80_read8(uint32_t address);
void z80_write8(uint32_t address, uint32_t value);
uint32_t z80_read16(uint32_t address);
void z80_write16(uint32_t address, uint32_t value);
void move_block(uint32_t source, uint32_t destination, uint32_t count, uint32_t upward);    /* LDIR, LDDR */
void port_out(uint32_t port, uint32_t value);       /* (nothing on the Mega Drive's Z80 ports) */

/* ---- the timing model ---- */
void z80_block(uint32_t cycles, uint32_t fetches);  /* a block starts: its time, the board, an interrupt */
void z80_cycles(uint32_t cycles);                   /* a condition's longer way */
void interrupts_off(void);                          /* DI */
void interrupts_on(void);                           /* EI */
void interrupts_on_after_block(void);               /* EI as a block's last instruction: not before the next */

/* the program (decompile_z80.py's z80_program.c): its code bytes, its entry points */
extern const ms_c_program z80_c_program;

#ifdef __cplusplus
}
#endif

#endif
