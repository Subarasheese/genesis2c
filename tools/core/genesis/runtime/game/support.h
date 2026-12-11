/**
 *    Name:        support.h
 *    Description: what a Mega Drive game's readable C (tools/core/genesis/decompile_genesis.py) runs on
 *
 *    The console's memory stays the console's: the work RAM is the board's 64 KB, which it keeps with its bytes
 *    the other way round (md/machine.h, MD_RAM_BYTE), so that a value of any width at any address is a plain lvalue
 *    of a little-endian host (RAM16(0xFFF600u) = 0x0C;); the cartridge is read as the 68000 reads it (DATA16), and
 *    the board's registers and any address the C cannot know go through the bus (mem_read16, mem_write16...), which
 *    catches the board up first.
 *
 *    The timing is the reference's with --leaders --lazy (genref): the 68000's cycles accumulate (cycles(n), the
 *    cycles of the code before it), the board runs them where a block of the timing model starts (md_block, which
 *    also takes a pending interrupt: its handler runs as a call of its C) and before an access to its registers.
 */
#ifndef GENESIS_GAME_SUPPORT_H
#define GENESIS_GAME_SUPPORT_H

#include <stddef.h>
#include <stdint.h>

#include "rt68000.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---- memory ---- */

extern uint8_t *md_work_ram;        /* the board's 64 KB, the byte at FFFF first */
/* the host's place of the 'size' bytes at 'address' of the work RAM (the other way round: the last byte first) */
static inline void *ram(uint32_t address, uint32_t size)
{
	return md_work_ram + 0x10000u - (address & 0xFFFFu) - size;
}
#define RAM8(address) (*(uint8_t *)ram((address), 1u))
#define RAM16(address) (*(uint16_t *)ram((address), 2u))
#define RAM32(address) (*(uint32_t *)ram((address), 4u))

/* the cartridge as the 68000 reads it (big endian) */
extern const uint8_t *md_cartridge;
extern uint32_t md_cartridge_mask;      /* the cartridge's space, a power of two, mirrors it */
static inline uint32_t data8(uint32_t address) { return md_cartridge[address & md_cartridge_mask]; }
static inline uint32_t data16(uint32_t address) { return data8(address) << 8 | data8(address + 1u); }
static inline uint32_t data32(uint32_t address) { return data16(address) << 16 | data16(address + 2u); }
#define DATA8(address) data8(address)
#define DATA16(address) data16(address)
#define DATA32(address) data32(address)

/* the program's tables, read by name (ram.h): NAME[i] reads an element in the host's byte order, through NAME_data,
   which the runtime points into a copy of the cartridge with its elements of that width turned (game_tables,
   table.c); TABLE16(NAME, offset) reads 16 bits at NAME's address plus 'offset' as the program has them */
typedef struct game_table
{
	const char *name;
	uint32_t address;
	const void **data;
	uint32_t size;                  /* the bytes of an element: 1, 2 or 4 */
} game_table;
extern const game_table game_tables[];
extern const size_t game_table_count;
#define TABLE8(name, offset) data8(name##_ADDRESS + (uint32_t)(offset))
#define TABLE16(name, offset) data16(name##_ADDRESS + (uint32_t)(offset))
#define TABLE32(name, offset) data32(name##_ADDRESS + (uint32_t)(offset))
/* a record of the program's data, its bytes the other way round as the work RAM's (the structures of ram.h) */
extern const uint8_t *md_cartridge_reversed;
static inline const void *data_record(uint32_t address, uint32_t size)
{
	return md_cartridge_reversed + md_cartridge_mask + 1u - (address & md_cartridge_mask) - size;
}

/* the parts of a variable (the writer's AS8(x): its low byte, AT8(x, 1): the byte above it), as places to read or
   write: the work RAM is the other way round, so the host's order is the 68000's value's */
#define AS8(variable) (*(uint8_t *)&(variable))
#define AT8(variable, offset) (((uint8_t *)&(variable))[offset])
#define AS16(variable) (*(uint16_t *)&(variable))
#define AT16(variable, offset) (*(uint16_t *)((uint8_t *)&(variable) + (offset)))
#define AS32(variable) (*(uint32_t *)&(variable))
#define AT32(variable, offset) (*(uint32_t *)((uint8_t *)&(variable) + (offset)))

/* an address in the work RAM as the 68000's short form gives it ("lea ($E000).w, a0"): its low 16 bits sign-extended,
   0xFFFFE000 for 0xFFE000, the same place in memory but another value to compare with */
#define SHORT_ADDRESS(address) ((uint32_t)(int32_t)(int16_t)(uint16_t)(address))

/* a pointer moved within its 64 KB page to a link the code read, or within its 256-byte page */
#define LINKED(base, link) (((uint32_t)(base) & 0xFFFF0000u) | (uint32_t)(link))
#define IN_PAGE(base, low) (((uint32_t)(base) & 0xFFFFFF00u) | (uint32_t)(low))

/* the board's registers by name (ram.h: VDP_CONTROL...), through the bus */
#define io_read8(address) mem_read8(address)
#define io_read16(address) mem_read16(address)
#define io_read32(address) mem_read32(address)
#define io_write8(address, value) mem_write8((address), (value))
#define io_write16(address, value) mem_write16((address), (value))
#define io_write32(address, value) mem_write32((address), (value))

/* ---- the timing model ---- */

void md_block(uint32_t address);    /* a block starts: the board catches up, a pending interrupt is taken */
void set_stack(uint32_t address);   /* the game set its stack pointer there: the runtime's stacks go below it */
void cycles(uint32_t count);        /* the 68000's cycles of the code before it */
uint32_t mulu_cycles(uint32_t source);
uint32_t muls_cycles(uint32_t source);
uint32_t divu_cycles(uint32_t dividend, uint32_t divisor);
uint32_t divs_cycles(uint32_t dividend, uint32_t divisor);
uint32_t chk_cycles(uint32_t value, uint32_t bound);

/* ---- the 68000's state the C does not keep in variables ---- */

uint32_t status_system(void);       /* the status register's system byte: trace, supervisor, the interrupt mask */
void write_status(uint32_t value);  /* the whole status register (the flags are the C's own) */
void take_interrupts(void);         /* (the lazy model takes them where a block starts: nothing here) */
void return_from_exception(void);   /* RTE: the system byte the interrupt found */
void stop(uint32_t value);
void reset_devices(void);
/* an address on the stack the code uses as a value (an error handler that saves A7): the C keeps its stack in its
   variables, so this is where the 68000's would be with the function's frame at the stack's start, 'offset' bytes
   from where SP stood when the function started */
uint32_t stack_address(int32_t offset);

/* A game compiled from C reads stack memory it never wrote: what earlier calls left there. These keep the 68000's
   stack in memory as the original has it; the offsets are from where SP stood as the function started. */
void stack_enter(void);                                             /* a function starts */
void stack_call(int32_t offset, uint32_t return_address);           /* a call pushes its return address (0: none) */
void stack_back(int32_t offset);                                    /* and has come back */
void stack_at(int32_t offset);                                      /* where SP stands: an interrupt's frame goes below */
void stack_base(uint32_t address, int32_t offset);                  /* SP set to an address */
void stack_write(int32_t offset, uint32_t value, uint32_t bytes);   /* a value pushed */
void stack_frame(int32_t offset);                                   /* LINK A6 */
void stack_frame_saved(int32_t offset);                             /* A6 pushed */
void stack_frame_restored(int32_t offset);                          /* A6 pulled */
void stack_call_to(uint32_t address, uint32_t return_address);      /* stack_call, to an address */
void stack_back_to(void);                                           /* and back from it */
void stack_frame_left(void);                                        /* A6 pulled, from the caller's frame */
/* A routine the interrupt's handler stops part way, by a place of its own in the exception's frame, and a later call
   goes on with: it runs on a stack of its own. */
void run_coroutine(void (*routine)(void));
void resume_interrupted(uint32_t address, uint32_t status);         /* (in it) back to where it was stopped */
void interrupt_registers(uint32_t d0, uint32_t d1, uint32_t d2, uint32_t d3, uint32_t d4, uint32_t d5, uint32_t d6,
	uint32_t d7, uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4, uint32_t a5, uint32_t a6,
	uint32_t x, uint32_t n, uint32_t z, uint32_t v, uint32_t c); /* what it is stopped with */

void stack_frame_plain(void);                                       /* A6 set to something else than a frame */
void lost_stack(uint32_t address);  /* code that goes on with a stack the C does not have: stops */
void invalid_jump(uint32_t target); /* a jump to code the C does not have: stops */
void invalid_call(uint32_t target); /* a call the C cannot make (of code that pops what its caller saved): stops */

/* a function the C does not have (decompile_genesis.py: one whose stack decides where it goes): its translated
   instructions run from D0-D7, A0-A6 and the flags X N Z V C given, until it returns; core_registers (D0-D7 A0-A7)
   and core_flags (X N Z V C) are then what it left */
void core_call(uint32_t address, uint32_t d0, uint32_t d1, uint32_t d2, uint32_t d3, uint32_t d4, uint32_t d5,
	uint32_t d6, uint32_t d7, uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4, uint32_t a5, uint32_t a6,
	uint32_t x, uint32_t s, uint32_t z, uint32_t ov, uint32_t cy);
extern uint32_t core_registers[16];
extern uint32_t core_flags[5];
/* before a core_call: a slot of the caller's stack, 'offset' bytes above where its SP stands at the call, for the
   callee's stack in memory (the arguments it pushed, which the translated instructions read there) */
void core_argument(uint32_t offset, uint32_t value, uint32_t bytes);

/* the code the board runs by address: the vectors' handlers (the game's table.c) */
typedef struct game_code_entry
{
	uint32_t address;
	void (*function)(void);
} game_code_entry;
extern const game_code_entry game_code[];
extern const size_t game_code_count;
void game_entry(void);
/* the registers' globals by number, D0-D7 and A0-A6, 0 for one the C has no global of (table.c), and where the
   runtime keeps them (game_prepare sets it): an interrupt taken while translated instructions run hands its handler
   the core's registers */
extern uint32_t *const game_registers[15];
extern uint32_t *const *md_registers_of_game;
extern uint32_t *const game_flags[5];
extern uint32_t *const *md_flags_of_game;
void game_prepare(void);        /* the runtime's: the tables' pointers (game_runtime.c) */

#ifdef __cplusplus
}
#endif

#endif
