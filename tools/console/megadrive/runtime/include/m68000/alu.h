/**
 *    Name:        alu.h
 *    Description: the 68000's arithmetic as the translated program's C calls it: shifts as the IR takes them, the
 *                 flags of additions and subtractions, and the helpers of the instructions the IR does not spell
 *                 out (DIVU, DIVS, ABCD, SBCD, CHK, the shifts and rotates a bit at a time)
 *
 *    license:BSD-3-Clause
 *    Pure functions, no memory: m68000/ops.h adds the console's bus to them, and the Mega Drive reference's
 *    translated code (tools/core/genesis/runtime/rt68000.h) its own. Every helper does what
 *    tools/core/m68000/interpreter.py does for the same IR, which tools/core/konami/reference/compare_lift_with_mame.py
 *    checks against MAME's 68000 core (Olivier Galibert's: alu_abcd8, alu_sbcd8 and its microcode for DIVU, the
 *    shifts a bit at a time).
 */
#ifndef M68000_ALU_H
#define M68000_ALU_H

#include <stdint.h>

/* ---- shifts as the IR takes them: the count masked like x86 does ---- */

static inline uint32_t shl32(uint32_t value, int count)
{
	return value << (count & 31);
}

static inline uint32_t shr32(uint32_t value, int count)
{
	return value >> (count & 31);
}

static inline int32_t sar32(int32_t value, int count)
{
	return value >> (count & 31);
}

static inline uint64_t shl64(uint64_t value, int count)
{
	return value << (count & 63);
}

static inline uint64_t shr64(uint64_t value, int count)
{
	return value >> (count & 63);
}

/* ---- the flags of a + b + carry and a - b - borrow, at 8, 16 or 32 bits ---- */

#define M68K_FLAGS(bits, mask)                                                                            \
	static inline uint32_t m68k_carry_add##bits(uint32_t a, uint32_t b, uint32_t carry)                   \
	{                                                                                                     \
		return (uint32_t)((((uint64_t)a + b + carry) >> bits) & 1u);                                     \
	}                                                                                                     \
	static inline uint32_t m68k_overflow_add##bits(uint32_t a, uint32_t b, uint32_t carry)                \
	{                                                                                                     \
		const uint32_t result = (uint32_t)(((uint64_t)a + b + carry) & (mask));                           \
		return (((a ^ result) & (b ^ result)) >> (bits - 1)) & 1u;                                       \
	}                                                                                                     \
	static inline uint32_t m68k_carry_sub##bits(uint32_t a, uint32_t b, uint32_t borrow)                  \
	{                                                                                                     \
		return (uint64_t)a < (uint64_t)b + borrow;                                                        \
	}                                                                                                     \
	static inline uint32_t m68k_overflow_sub##bits(uint32_t a, uint32_t b, uint32_t borrow)               \
	{                                                                                                     \
		const uint32_t result = (uint32_t)(((uint64_t)a - b - borrow) & (mask));                          \
		return (((a ^ b) & (a ^ result)) >> (bits - 1)) & 1u;                                            \
	}

M68K_FLAGS(8, 0xFFu)
M68K_FLAGS(16, 0xFFFFu)
M68K_FLAGS(32, 0xFFFFFFFFu)

#undef M68K_FLAGS

/* ---- DIVU.W and DIVS.W: the remainder in the high word and the quotient in the low one; the dividend
   unchanged when the quotient does not fit, and by zero (the exception follows). N and Z as the core's
   microcode leaves them: by zero, of the dividend's high word for DIVU and of the divisor for DIVS (Z set);
   on overflow N set, Z clear; else of the quotient ---- */

static inline uint32_t m68k_divu(uint32_t dividend, uint32_t divisor)
{
	uint32_t quotient;

	if (divisor == 0)
		return dividend;
	quotient = dividend / divisor;
	return quotient > 0xFFFFu ? dividend : (dividend % divisor) << 16 | quotient;
}

static inline uint32_t m68k_divu_s(uint32_t dividend, uint32_t divisor)
{
	if (divisor == 0)
		return dividend >> 31;
	return dividend / divisor > 0xFFFFu ? 1u : (dividend / divisor) >> 15 & 1u;
}

static inline uint32_t m68k_divu_z(uint32_t dividend, uint32_t divisor)
{
	if (divisor == 0)
		return dividend >> 16 == 0;
	return dividend / divisor > 0xFFFFu ? 0u : dividend / divisor == 0;
}

static inline uint32_t m68k_divu_ov(uint32_t dividend, uint32_t divisor)
{
	return divisor != 0 && dividend / divisor > 0xFFFFu;
}

/* (quotient, remainder) of DIVS.W, and whether the quotient fits in 16 bits */
static inline int m68k_divs_parts(uint32_t dividend, uint32_t divisor, int64_t *quotient, int64_t *remainder)
{
	const int64_t a = (int32_t)dividend;
	const int64_t b = (int16_t)divisor;

	*quotient = a / b;
	*remainder = a - *quotient * b;
	return *quotient >= -0x8000 && *quotient <= 0x7FFF;
}

static inline uint32_t m68k_divs(uint32_t dividend, uint32_t divisor)
{
	int64_t quotient, remainder;

	if (divisor == 0 || !m68k_divs_parts(dividend, divisor, &quotient, &remainder))
		return dividend;
	return ((uint32_t)remainder & 0xFFFFu) << 16 | ((uint32_t)quotient & 0xFFFFu);
}

static inline uint32_t m68k_divs_s(uint32_t dividend, uint32_t divisor)
{
	int64_t quotient, remainder;

	if (divisor == 0)
		return 0;
	if (!m68k_divs_parts(dividend, divisor, &quotient, &remainder))
		return 1u;
	return ((uint32_t)quotient >> 15) & 1u;
}

static inline uint32_t m68k_divs_z(uint32_t dividend, uint32_t divisor)
{
	int64_t quotient, remainder;

	if (divisor == 0)
		return 1;
	if (!m68k_divs_parts(dividend, divisor, &quotient, &remainder))
		return 0u;
	return quotient == 0;
}

static inline uint32_t m68k_divs_ov(uint32_t dividend, uint32_t divisor)
{
	int64_t quotient, remainder;

	return divisor != 0 && !m68k_divs_parts(dividend, divisor, &quotient, &remainder);
}

/* ---- ABCD and SBCD (NBCD is SBCD from 0): the core's alu_abcd8 and alu_sbcd8; X is C ---- */

static inline uint32_t m68k_abcd_raw(uint32_t destination, uint32_t source, uint32_t extend, uint32_t *first)
{
	const uint32_t low = ((destination & 0xFu) + (source & 0xFu) + extend) & 0xFFu;
	uint32_t result;

	*first = (destination + source + extend) & 0xFFFFu;
	result = (*first + (low > 9 ? 6u : 0u)) & 0xFFFFu;
	if (result > 0x9Fu)
		result = (result + 0x60u) & 0xFFFFu;
	return result;
}

static inline uint32_t m68k_abcd(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	return m68k_abcd_raw(destination, source, extend, &first) & 0xFFu;
}

static inline uint32_t m68k_abcd_cy(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	return (m68k_abcd_raw(destination, source, extend, &first) & 0x300u) != 0;
}

static inline uint32_t m68k_abcd_ov(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	const uint32_t result = m68k_abcd_raw(destination, source, extend, &first);
	return (result & 0x80u) && !(first & 0x80u);
}

static inline uint32_t m68k_sbcd_raw(uint32_t destination, uint32_t source, uint32_t extend, uint32_t *first)
{
	const uint32_t low = ((destination & 0xFu) - (source & 0xFu) - extend) & 0xFFu;
	uint32_t result;

	*first = (destination - source - extend) & 0xFFFFu;
	result = (*first - ((low & 0x10u) ? 6u : 0u)) & 0xFFFFu;
	if (*first & 0x100u)
		result = (result - 0x60u) & 0xFFFFu;
	return result;
}

static inline uint32_t m68k_sbcd(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	return m68k_sbcd_raw(destination, source, extend, &first) & 0xFFu;
}

static inline uint32_t m68k_sbcd_cy(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	return (m68k_sbcd_raw(destination, source, extend, &first) & 0x300u) != 0;
}

static inline uint32_t m68k_sbcd_ov(uint32_t destination, uint32_t source, uint32_t extend)
{
	uint32_t first;
	const uint32_t result = m68k_sbcd_raw(destination, source, extend, &first);
	return !(result & 0x80u) && (first & 0x80u);
}

/* ---- CHK.W: N of the register against the bound; Z, V and C as the lift has them ---- */

static inline uint32_t m68k_chk_s(uint32_t value, uint32_t bound)
{
	(void)bound;
	return (int16_t)value < 0;
}

static inline uint32_t m68k_chk_z(uint32_t value, uint32_t bound)
{
	(void)bound;
	return (value & 0xFFFFu) == 0;
}

static inline uint32_t m68k_chk_ov(uint32_t value, uint32_t bound)
{
	(void)value;
	(void)bound;
	return 0;
}

static inline uint32_t m68k_chk_cy(uint32_t value, uint32_t bound)
{
	(void)value;
	(void)bound;
	return 0;
}

/* ---- shifts and rotates by a count of 0-63, a bit at a time as the core does them: C the last bit out (0 with
   no shift, but X for ROXL and ROXR), V for ASL any change of the sign bit ---- */

enum { M68K_ASL, M68K_ASR, M68K_LSL, M68K_LSR, M68K_ROL, M68K_ROR, M68K_ROXL, M68K_ROXR };

static inline uint32_t m68k_shift_all(int kind, uint32_t value, uint32_t count, uint32_t extend, int bits,
	uint32_t *carry, uint32_t *overflow)
{
	const uint32_t top = 1u << (bits - 1);
	const uint32_t full = bits == 32 ? 0xFFFFFFFFu : (1u << bits) - 1u;
	uint32_t index;

	*carry = (kind == M68K_ROXL || kind == M68K_ROXR) ? extend : 0u;
	*overflow = 0;
	for (index = 0; index < count; index++)
	{
		uint32_t out, shifted;

		if (kind == M68K_ASL || kind == M68K_LSL || kind == M68K_ROL || kind == M68K_ROXL)
		{
			out = (value & top) ? 1u : 0u;
			shifted = (value << 1) & full;
			if (kind == M68K_ROL)
				shifted |= out;
			else if (kind == M68K_ROXL)
			{
				shifted |= extend;
				extend = out;
			}
			if (kind == M68K_ASL && ((shifted ^ value) & top))
				*overflow = 1;
		}
		else
		{
			out = value & 1u;
			shifted = value >> 1;
			if (kind == M68K_ASR)
				shifted |= value & top;
			else if (kind == M68K_ROR)
				shifted |= out << (bits - 1);
			else if (kind == M68K_ROXR)
			{
				shifted |= extend << (bits - 1);
				extend = out;
			}
		}
		value = shifted;
		*carry = out;
	}
	return value;
}

static inline uint32_t m68k_shift(int kind, uint32_t value, uint32_t count, uint32_t extend, int bits)
{
	uint32_t carry, overflow;
	return m68k_shift_all(kind, value, count, extend, bits, &carry, &overflow);
}

static inline uint32_t m68k_shift_carry(int kind, uint32_t value, uint32_t count, uint32_t extend, int bits)
{
	uint32_t carry, overflow;
	m68k_shift_all(kind, value, count, extend, bits, &carry, &overflow);
	return carry;
}

static inline uint32_t m68k_shift_overflow(int kind, uint32_t value, uint32_t count, uint32_t extend, int bits)
{
	uint32_t carry, overflow;
	m68k_shift_all(kind, value, count, extend, bits, &carry, &overflow);
	return overflow;
}

#endif
