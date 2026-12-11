/**
 *    Name:        rt68000.h
 *    Description: what the translated 68000 code (tools/core/genesis/translate_68000.py) calls: the registers and
 *                 flags, the bus as the lazy model makes it, the exceptions, and the instruction's cycles
 *
 *    The registers are numbered as tools/core/m68000/lift.py numbers them: D0-D7 0-7, A0-A7 8-15 (A7 the stack
 *    pointer of the mode the 68000 is in), 16 the other mode's stack pointer, 17 the system byte of the status
 *    register (SR & 0xA700: trace, supervisor, the interrupt mask); the flags X N Z V C are x, s, z, ov, cy.
 *
 *    An instruction's function leaves in m68k.pc the address of the next instruction, and in m68k.cycles the
 *    cycles it took, as MAME's core takes them (tools/core/m68000/timing.py, its data-dependent parts worked out
 *    from the instruction's values); the runner (md_machine.cpp, machine_run_translated) counts them into the
 *    68000's time as the lazy model counts the core's. The bus (rt_read16, rt_write16) catches the board up
 *    before a register access as the lazy model does; a word or long access at an odd address stops the run
 *    (the address error exception, which the games do not take).
 */
#ifndef GENESIS_RT68000_H
#define GENESIS_RT68000_H

#include <stdint.h>

#include "m68000/alu.h"

#ifdef __cplusplus
extern "C" {
#endif

#define M68K_OTHER_SP   16
#define M68K_SR_SYSTEM  17
#define M68K_SR_MASK    0xA700u
#define M68K_SR_S       0x2000u

typedef struct M68kState
{
	uint32_t r[18];
	uint32_t x, s, z, ov, cy;
	uint32_t pc;                /* the next instruction's address */
	uint32_t cycles;            /* the cycles of the instruction that ran */
} M68kState;

extern M68kState m68k;

/* ---- the bus (md_machine.cpp): a 16-bit word at an even address, with the halves 'mask' takes ---- */
uint32_t rt_read16(uint32_t address, uint32_t mask);
void rt_write16(uint32_t address, uint32_t data, uint32_t mask);
void rt_address_error(uint32_t address);

static inline uint32_t mem_read8(uint32_t address)
{
	const uint32_t word = rt_read16(address & 0xFFFFFEu, (address & 1u) ? 0x00FFu : 0xFF00u);
	return (address & 1u) ? (word & 0xFFu) : (word >> 8);
}

static inline uint32_t mem_read16(uint32_t address)
{
	if (address & 1u)
		rt_address_error(address);
	return rt_read16(address, 0xFFFFu);
}

static inline uint32_t mem_read32(uint32_t address)
{
	if (address & 1u)
		rt_address_error(address);
	const uint32_t high = rt_read16(address, 0xFFFFu);
	return high << 16 | rt_read16(address + 2u, 0xFFFFu);
}

static inline void mem_write8(uint32_t address, uint32_t value)
{
	value &= 0xFFu;
	rt_write16(address & 0xFFFFFEu, value << 8 | value, (address & 1u) ? 0x00FFu : 0xFF00u);
}

static inline void mem_write16(uint32_t address, uint32_t value)
{
	if (address & 1u)
		rt_address_error(address);
	rt_write16(address, value & 0xFFFFu, 0xFFFFu);
}

static inline void mem_write32(uint32_t address, uint32_t value)
{
	if (address & 1u)
		rt_address_error(address);
	rt_write16(address, value >> 16, 0xFFFFu);
	rt_write16(address + 2u, value & 0xFFFFu, 0xFFFFu);
}

/* ---- the status register and the exceptions (md_machine.cpp) ---- */
void m68k_write_sr(uint32_t value);                     /* whole: the mode's change swaps the stack pointers */
uint32_t m68k_read_sr(void);
void rt_exception(uint32_t vector, uint32_t pc);         /* the frame pushed with 'pc', m68k.pc the handler */
void m68k_stop(uint32_t value);
void m68k_reset_devices(void);

/* ---- the data-dependent cycles (tools/core/m68000/timing.py) ---- */

static inline uint32_t rt_ones16(uint32_t value)
{
	uint32_t count = 0;
	for (value &= 0xFFFFu; value; value &= value - 1u)
		count++;
	return count;
}

static inline uint32_t rt_mulu_extra(uint32_t source)
{
	return 2u * rt_ones16(source);
}

static inline uint32_t rt_muls_extra(uint32_t source)
{
	const uint32_t bits = (source & 0xFFFFu) << 1;
	return 2u * rt_ones16(bits ^ (bits >> 1));
}

static inline uint32_t rt_divu_cycles(uint32_t dividend, uint32_t divisor)
{
	divisor &= 0xFFFFu;
	if ((dividend >> 16) >= divisor)
		return 10;
	uint32_t cycles = 38;
	const uint32_t shifted = divisor << 16;
	for (int i = 0; i < 15; i++)
	{
		const uint32_t top = dividend & 0x80000000u;
		dividend <<= 1;
		if (top)
			dividend -= shifted;
		else
		{
			cycles += 2;
			if (dividend >= shifted)
			{
				dividend -= shifted;
				cycles -= 1;
			}
		}
	}
	return cycles * 2;
}

static inline uint32_t rt_divs_cycles(uint32_t dividend, uint32_t divisor)
{
	const int64_t signed_dividend = (int32_t)dividend;
	const int64_t signed_divisor = (int16_t)(uint16_t)divisor;
	const int64_t magnitude = signed_dividend < 0 ? -signed_dividend : signed_dividend;
	const int64_t divisor_magnitude = signed_divisor < 0 ? -signed_divisor : signed_divisor;
	uint32_t cycles = 6;
	if (signed_dividend < 0)
		cycles += 1;
	if ((magnitude >> 16) >= divisor_magnitude)
		return (cycles + 2) * 2;
	uint32_t quotient = (uint32_t)(magnitude / divisor_magnitude);
	cycles += 55;
	if (signed_divisor >= 0)
		cycles = signed_dividend >= 0 ? cycles - 1 : cycles + 1;
	for (int i = 0; i < 15; i++)
	{
		if (!(quotient & 0x8000u))
			cycles += 1;
		quotient = (quotient << 1) & 0xFFFFu;
	}
	return cycles * 2;
}

static inline uint32_t rt_chk_extra(uint32_t value, uint32_t bound)
{
	value &= 0xFFFFu;
	const uint32_t difference = (value - bound) & 0xFFFFu;
	return (value & 0x8000u) && (difference == 0 || (difference & 0x8000u)) ? 2u : 0u;
}

/* ---- the table the translator writes: an instruction's address and its function ---- */
typedef void (*rt_function)(void);
typedef struct rt_entry
{
	uint32_t address;
	rt_function function;
} rt_entry;

/* an instruction of code the game runs from its RAM (translate_68000.py --ram-code): the one whose bytes are those
   in the RAM at its address runs */
typedef struct rt_ram_entry
{
	uint32_t address;
	uint32_t length;                /* the instruction's bytes */
	uint8_t bytes[10];
	rt_function function;
} rt_ram_entry;

#ifdef __cplusplus
}
#endif

#endif
