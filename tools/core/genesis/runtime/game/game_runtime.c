/**
 *    Name:        game_runtime.c
 *    Description: the part of a Mega Drive game's runtime (support.h) built with its C: the tables' pointers
 *
 *    A table the C reads by name (NAME[i]) has its elements in the host's byte order: NAME_data points into a copy
 *    of the cartridge whose units of the elements' width, from the table's alignment on, are turned. Copies by
 *    width and alignment (bytes; words at even addresses; longs at addresses 0 and 2 modulo 4) serve every table.
 */
#include <stdlib.h>
#include <string.h>

#include "game/support.h"

const uint8_t *md_cartridge_reversed;

static uint8_t *turned(uint32_t size, uint32_t start)
{
	const uint32_t space = md_cartridge_mask + 1u;
	uint8_t *copy = malloc(space + 8u);
	memcpy(copy, md_cartridge, space);
	memset(copy + space, 0, 8u);
	for (uint32_t at = start; at + size <= space; at += size)
		for (uint32_t k = 0; k < size; k++)
			copy[at + k] = md_cartridge[at + size - 1u - k];
	return copy;
}

void game_prepare(void)
{
	const uint32_t space = md_cartridge_mask + 1u;
	uint8_t *reversed = malloc(space);
	for (uint32_t at = 0; at < space; at++)
		reversed[at] = md_cartridge[space - 1u - at];
	md_cartridge_reversed = reversed;
	md_registers_of_game = game_registers;
	md_flags_of_game = game_flags;     /* (an interrupt in the translated instructions: md_machine.cpp) */
	uint8_t *words = turned(2u, 0u), *longs0 = turned(4u, 0u), *longs2 = turned(4u, 2u);
	for (size_t i = 0; i < game_table_count; i++)
	{
		const game_table *table = &game_tables[i];
		const uint32_t address = table->address & md_cartridge_mask;
		const uint8_t *base = table->size == 2u ? words : table->size == 4u ? ((address & 2u) ? longs2 : longs0)
			: md_cartridge;
		*table->data = base + address;
	}
}
