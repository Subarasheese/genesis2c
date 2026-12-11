/**
 *    Name:        md_machine.h
 *    Description: the Mega Drive (Genesis) board and its 68000, as one library: the reference tool runs the
 *                 original program on it (genref), and a game's C runs on the same board (md_runtime.h)
 *
 *    The board is console-decomp's (tools/console/megadrive/runtime: the memory maps, the I/O, the VDP with its
 *    DMA and FIFO), the 68000 is MAME's core (konami/reference/mame/m68000), the sound side MAME's Z80 and PSG
 *    and ymfm's YM2612 (tools/console/megadrive/reference/sound). Time is in master clocks (53.693175 MHz): the
 *    68000 runs a cycle every 7, a line is 3420 and a frame 262 lines (NTSC), 224 displayed. A frame ends where
 *    the vertical blank begins (the start of line 224).
 *
 *    Two ways to run the original program:
 *    - accurate (machine_run_accurate): the board's own pace, as console-decomp's mdref keeps it: the 68000 runs
 *      up to each line's start, and takes an interrupt where MAME's core samples its lines.
 *    - lazy (machine_run_lazy): the timing a game's C keeps, which it can match exactly. The board advances only
 *      where a block of the C starts and before an access to the board's registers (anything but the cartridge
 *      and the work RAM), to the time the 68000 had when the instruction making it started (and the waits of
 *      that instruction's earlier accesses). An interrupt is taken only where a block starts, when the board
 *      asks for one the status register lets through. The DRAM refresh costs 2 cycles for every 128 the 68000
 *      ran, charged where the board catches up; so do the cycles the Z80's accesses to the 68000's bus took.
 *      Without leaders (machine_load_leaders) every instruction starts a block.
 */
#ifndef GENESIS_MACHINE_H
#define GENESIS_MACHINE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define MACHINE_WIDTH 320           /* the picture: 320x224, 0x00RRGGBB a pixel (H32 draws the first 256) */
#define MACHINE_HEIGHT 224

/* a pad's buttons, bit by bit (the input scripts' letters U D L R B C A S) */
enum
{
	MACHINE_UP = 0x01, MACHINE_DOWN = 0x02, MACHINE_LEFT = 0x04, MACHINE_RIGHT = 0x08,
	MACHINE_B = 0x10, MACHINE_C = 0x20, MACHINE_A = 0x40, MACHINE_START = 0x80
};

typedef struct MachineHost
{
	void (*frame_done)(void *user);                    /* a frame ended (the vertical blank began) */
	void (*block)(void *user, uint32_t address);       /* a block starts (lazy model; may be NULL) */
	void (*stopped)(void *user, const char *why, uint32_t address);   /* the run cannot go on: must not return */
	void (*instruction)(void *user, uint32_t address); /* the core starts an instruction (may be NULL) */
	void *user;
} MachineHost;

bool machine_load(const uint8_t *rom, size_t size);    /* a copy of the ROM is kept; the board powers on */
void machine_set_host(const MachineHost *host);
void machine_set_buttons(int pad, uint8_t buttons);    /* pad 1 or 2 */
bool machine_load_leaders(const char *path);           /* lines "AAAAAA L" (a block starts) or "AAAAAA -" */
/* the same from memory (a port's leaders, built in): each entry an instruction's address, bit 31 set where a block
   starts there */
#define MACHINE_LEADER 0x80000000u
void machine_set_leaders(const uint32_t *entries, size_t count);
void machine_run_accurate(void);                       /* never returns: frames end in the host */
void machine_run_lazy(void);                           /* never returns */
/* the lazy model with the program's translated instructions (rt68000.h) in place of the core, from its first
   instruction on: 'tables' are the translator's, each ended by a null function; never returns */
struct rt_entry;
struct rt_ram_entry;
/* the code the game runs from its RAM, translated (translate_68000.py --ram-code), for the translated and readable
   runs: before them */
void machine_ram_code(const struct rt_ram_entry *entries);
void machine_run_translated(const struct rt_entry *const *tables, int count);

/* the lazy model with the game's readable C (game/support.h) in place of the core: the reset runs on the core up to
   its first instruction, then 'entry' (the reset's C); an interrupt runs its handler's C, found by address in 'code'
   (the game's table.c), after 'prepare' (the runtime's part built with the C: game_runtime.c); a function the C does not have runs on the translated instructions ('tables', as
   machine_run_translated's). Never returns. */
typedef struct md_code_entry
{
	uint32_t address;
	void (*function)(void);
} md_code_entry;
void machine_run_readable(const md_code_entry *code, size_t count, void (*entry)(void), void (*prepare)(void),
	const struct rt_entry *const *tables, int table_count);

/* the checks of a frame: 64-bit FNV-1a of work RAM (the ranges given as zeros), VRAM, CRAM, VSRAM, the picture,
   the frame's sound (the chips' samples) and the Z80's RAM */
#define MACHINE_HASHES 7
void machine_hashes(uint64_t hashes[MACHINE_HASHES], const long *blank_low, const long *blank_high, int blanks);
const uint32_t *machine_picture(void);                 /* MACHINE_WIDTH x MACHINE_HEIGHT */
int machine_picture_width(void);                       /* how much of each line is the picture: 320 (H40) or 256 (H32) */
const uint8_t *machine_work_ram(void);                 /* 64 KB */
uint8_t machine_peek8(uint32_t address);               /* the 68000's bus without side effects (ROM, RAM) */
uint32_t machine_lowest_stack(void);                   /* the lowest A7 the core's instructions started with (lazy) */
uint64_t machine_cycles(void);                         /* the 68000's time in master clocks */
uint64_t machine_frame(void);                          /* frames ended */
uint32_t machine_register(int number);                 /* D0-D7 0-7, A0-A7 8-15, 16 SR, 17 PC (instruction) */

#ifdef __cplusplus
}
#endif

#endif
