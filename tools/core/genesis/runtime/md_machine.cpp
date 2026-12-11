/**
 *    Name:        md_machine.cpp
 *    Description: the Mega Drive board and its 68000 (md_machine.h): the reference tool (genref) and a game's C
 *                 run this same file
 *
 *    The lazy model (md_machine.h): the 68000's time is counted at the start of each instruction (the core's
 *    cycles since the previous one); a block start, or an access to the board's registers, catches the board up
 *    to that time first (catch_up: the lines that began meanwhile, each with its interrupts, the Z80 and the sound
 *    chips run to it, the frame's end at line 224). An interrupt is forced on the core where a block starts, as if
 *    its lines had been sampled there: the core's own lines stay clear.
 */
#include "emu.h"
#include "m68000.h"

#include "md/machine.h"
#include "mdsound.h"

#include "md_machine.h"
#include "rt68000.h"

#include <algorithm>
#include <memory>
#include <ucontext.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
#include <utility>
#include <vector>

// the game's register globals by number (game_prepare sets it; nullptr without the game's C): interrupt_to_c
extern "C" uint32_t *const *md_registers_of_game;
extern "C" uint32_t *const *md_flags_of_game;       // (its flags': extend, negative, zero, overflow, carry)

namespace {

class machine_cpu : public m68000_device
{
public:
	machine_cpu() : m68000_device(m_config, "maincpu", nullptr, MD_CPU_CLOCK) {}
	u32 pc() const { return m_ipc; }
	int icount() const { return m_icount; }
	void lose(int cycles) { m_icount -= cycles; }
	u32 reg(int number) const
	{
		if (number < 15)
			return m_da[number];
		if (number == 15)
			return m_da[m_sp];
		if (number == 16)
			return m_sr;
		return m_ipc;
	}
	u16 sr() const { return m_sr; }
	u32 other_sp() const { return m_da[m_sp == 15 ? 16 : 15]; }
	// the interrupt of 'level' taken before the instruction the core is about to start, as if its lines had
	// been sampled at the end of the one before (m68000gen.py: ir_to_ird takes m_int_next_state)
	void force_interrupt(int level)
	{
		m_next_state = (u32(level) << 24) | S_INTERRUPT;
		m_inst_state = S_INTERRUPT;
		m_inst_substate = 0;
	}
	// whether the core is about to start an instruction (not an exception's or an interrupt's sequence)
	bool at_instruction() const { return m_inst_state >= S_first_instruction; }

private:
	static inline machine_config m_config;
};

machine_cpu *cpu;
MachineHost host;
std::vector<uint8_t> rom_copy;
bool lazy;
uint64_t frames_ended;
std::vector<uint32_t> picture(size_t(MACHINE_WIDTH) * MACHINE_HEIGHT);

[[noreturn]] void stop_run(const char *why, uint32_t address)
{
	if (host.stopped)
		host.stopped(host.user, why, address);
	std::fprintf(stderr, "%s at %06X\n", why, unsigned(address));
	std::exit(2);
}

// ---- time ----

// the 68000's cycles: those of the runs that ended, and the running one's from its budget
uint64_t consumed_base;
int run_budget;
bool running;
uint64_t consumed() { return consumed_base + (running ? uint64_t(run_budget - cpu->icount()) : 0); }

// the board's present as its hooks see it
uint64_t board_now;

// the core runs 'cycles' (one slice of the accurate model, or "for ever" in the lazy one)
void run_core(int cycles)
{
	run_budget = cycles;
	running = true;
	try
	{
		cpu->run(cycles);
	}
	catch (...)
	{
		consumed_base += uint64_t(run_budget - cpu->icount());
		running = false;
		throw;
	}
	consumed_base += uint64_t(run_budget - cpu->icount());
	running = false;
}

// ---- the board's lines and frames ----

unsigned next_line;                 // the line the board begins next
uint64_t next_line_time;            // and when

void sound_to(uint64_t time) { ms_run_until(time); }

int irq_level_seen;                 // the accurate model: the level held on the core's lines

void sync_irq()
{
	if (lazy)
		return;
	const int level = md_irq_level();
	if (level == irq_level_seen)
		return;
	if (irq_level_seen)
		cpu->set_input_line(irq_level_seen, CLEAR_LINE);
	if (level)
		cpu->set_input_line(level, ASSERT_LINE);
	irq_level_seen = level;
}

// the start of the next line, at its time: the frame ends at line 224
void begin_line()
{
	const uint64_t time = next_line_time;
	const unsigned line = next_line;
	board_now = time;
	sound_to(time);
	md_line_start(line);
	sync_irq();
	if (line < MACHINE_HEIGHT)
		md_vdp_render_line(&md_board.vdp, line, &picture[size_t(line) * MACHINE_WIDTH]);
	next_line = (line + 1) % MD_LINES;
	next_line_time = time + MD_LINE_CLOCKS;
	if (line == MD_ACTIVE_LINES)
	{
		ms_end_frame(time);
		frames_ended++;
		if (host.frame_done)
			host.frame_done(host.user);
	}
}

// ---- the lazy model ----

uint64_t cpu_clock;                 // the 68000's time at the start of the instruction it runs (master clocks)
uint64_t accounted;                 // its cycles counted into cpu_clock (consumed())
uint64_t refresh_cycles;            // cycles toward the next DRAM refresh
uint64_t access_clock;              // the time the running instruction's accesses to the board see

// the cycles the core ran since they were last counted, at the start of an instruction
void count_cycles()
{
	const uint64_t now = consumed();
	const uint64_t ran = now - accounted;
	accounted = now;
	cpu_clock += ran * MD_CPU_DIVIDER;
	refresh_cycles += ran;
	access_clock = cpu_clock;
}

// the board runs up to the 68000's time
void catch_up(uint64_t time)
{
	// the refresh: 2 cycles for every 128 the 68000 ran
	if (refresh_cycles >= MD_REFRESH_INTERVAL)
	{
		const uint64_t refreshes = refresh_cycles / MD_REFRESH_INTERVAL;
		refresh_cycles %= MD_REFRESH_INTERVAL;
		const uint64_t lost = refreshes * MD_REFRESH_WAIT * MD_CPU_DIVIDER;
		md_board.refresh_cycles += refreshes * MD_REFRESH_WAIT;
		cpu_clock += lost;
		access_clock += lost;
		time += lost;
	}
	while (next_line_time <= time)
		begin_line();
	board_now = time;
	// the cycles the Z80's accesses to the 68000's bus took from it
	if (const uint32_t debt = std::exchange(md_board.z80_bus_debt, 0u))
	{
		cpu_clock += uint64_t(debt) * MD_CPU_DIVIDER;
		access_clock += uint64_t(debt) * MD_CPU_DIVIDER;
	}
}

uint8_t *leader_bits, *inside_bits;     // 1 bit per address of the 24-bit bus

bool block_start(uint32_t address)
{
	if (!inside_bits)
		return true;
	address &= 0xFFFFFF;
	return !((inside_bits[address >> 3] >> (address & 7)) & 1) || ((leader_bits[address >> 3] >> (address & 7)) & 1);
}

uint32_t lowest_stack = 0xFFFFFFFFu;    // the lowest A7 an instruction of the core started with

void lazy_instruction(uint32_t pc)
{
	count_cycles();
	// (by the byte below it, in 24 bits: a stack that starts at 0, as Streets of Rage 2's reset vector says, is at
	// the top of the work RAM, its first push at FFFFFE)
	const uint32_t below = (cpu->reg(15) - 1) & 0xFFFFFFu;
	if (lowest_stack == 0xFFFFFFFFu || below < ((lowest_stack - 1) & 0xFFFFFFu))
		lowest_stack = cpu->reg(15) & 0xFFFFFFu;
	if (!block_start(pc))
		return;
	if (host.block)
		host.block(host.user, pc);
	catch_up(cpu_clock);
	const int level = md_irq_level();
	if (level > ((cpu->sr() >> 8) & 7))
		cpu->force_interrupt(level);
}

// ---- the 68000's bus ----

uint32_t acknowledged;              // an interrupt's acknowledge was the last thing the core did

bool board_register(uint32_t address)
{
	address &= 0xFFFFFF;
	return address >= 0x400000 && address < 0xE00000;
}

u16 bus_read(offs_t address, u16 mem_mask)
{
	if (lazy && board_register(address))
	{
		catch_up(access_clock);
		board_now = access_clock;
	}
	const u16 value = md_read16(address, mem_mask);
	sync_irq();
	return value;
}

void bus_write(offs_t address, u16 data, u16 mem_mask)
{
	if (lazy && board_register(address))
	{
		catch_up(access_clock);
		board_now = access_clock;
	}
	md_write16(address, data, mem_mask);
	sync_irq();
}

// the interrupt acknowledge: the VDP takes it back, and the level takes its autovector
u16 acknowledge(offs_t address, u16 mem_mask)
{
	(void)mem_mask;
	const int level = int((address >> 1) & 7);
	md_irq_acknowledge(level);
	acknowledged = uint32_t(level);
	sync_irq();
	return u16(0x18 + level);
}

// ---- the board's hooks ----

// the accurate model: the present is the core's, within its slice
uint64_t slice_start;

uint64_t hook_now()
{
	if (lazy)
		return board_now;
	return running ? slice_start + uint64_t(run_budget - cpu->icount()) * MD_CPU_DIVIDER : board_now;
}

void hook_stall(uint64_t until)
{
	const uint64_t at = hook_now();
	if (until <= at)
		return;
	const uint64_t cycles = (until - at + MD_CPU_DIVIDER - 1) / MD_CPU_DIVIDER;
	if (lazy)
	{
		// the 68000 holds still: its time moves on, and so does what its instruction's next accesses see
		cpu_clock += cycles * MD_CPU_DIVIDER;
		access_clock += cycles * MD_CPU_DIVIDER;
		board_now = access_clock;
	}
	else if (running)
		cpu->lose(int(cycles));
	else
		board_now += cycles * MD_CPU_DIVIDER;
}

void hook_sound_sync() { ms_run_until(hook_now()); }

uint32_t board_read(uint32_t address, uint32_t mask)
{
	address &= 0xFFFFFF;
	if (board_register(address))
	{
		catch_up(access_clock);
		board_now = access_clock;
	}
	return md_read16(address, u16(mask));
}

void board_write(uint32_t address, uint32_t data, uint32_t mask)
{
	address &= 0xFFFFFF;
	if (board_register(address))
	{
		catch_up(access_clock);
		board_now = access_clock;
	}
	md_write16(address, u16(data), u16(mask));
}

// the translated run: the core runs the reset up to the first instruction, which the C takes over from
struct first_instruction {};
bool translating;

void on_instruction(offs_t pc)
{
	if (translating)
		throw first_instruction();
	if (host.instruction)
		host.instruction(host.user, pc & 0xFFFFFF);
	acknowledged = 0;
	if (lazy)
		lazy_instruction(pc & 0xFFFFFF);
}

// ---- the translated run (rt68000.h) ----

bool translated;
std::vector<rt_function> functions;             // by address / 2, over the cartridge's space

// the instruction's cycles into the 68000's time, as count_cycles counts the core's
void count_translated(uint32_t cycles)
{
	cpu_clock += uint64_t(cycles) * MD_CPU_DIVIDER;
	refresh_cycles += cycles;
}

void push16(uint32_t value)
{
	m68k.r[15] -= 2;
	mem_write16(m68k.r[15], value);
}

// the exception frame (the order MAME's core writes it: the PC's low word, the status register, the PC's high
// word) and the handler's address
void exception_frame(uint32_t vector, uint32_t pc, int level)
{
	const uint32_t old = m68k_read_sr();
	uint32_t now = (old & ~0x8000u & 0xFFFFu) | M68K_SR_S;
	if (level)
		now = (now & ~0x0700u) | uint32_t(level) << 8;
	m68k_write_sr(now);
	const uint32_t sp = m68k.r[15];
	mem_write16(sp - 2, pc & 0xFFFF);
	mem_write16(sp - 6, old);
	mem_write16(sp - 4, pc >> 16);
	m68k.r[15] = sp - 6;
	m68k.pc = mem_read32(vector * 4) & 0xFFFFFF;
}

void take_interrupt(int level)
{
	md_irq_acknowledge(level);
	exception_frame(uint32_t(0x18 + level), m68k.pc, level);
	count_translated(44);
}

} // namespace

extern "C" {

M68kState m68k;

uint32_t rt_read16(uint32_t address, uint32_t mask) { return board_read(address, mask); }
void rt_write16(uint32_t address, uint32_t data, uint32_t mask) { board_write(address, data, mask); }
void rt_address_error(uint32_t address) { stop_run("address error (not modelled)", address); }

uint32_t m68k_read_sr(void)
{
	return (m68k.r[M68K_SR_SYSTEM] & M68K_SR_MASK) | m68k.x << 4 | m68k.s << 3 | m68k.z << 2 | m68k.ov << 1 | m68k.cy;
}

void m68k_write_sr(uint32_t value)
{
	const uint32_t old = m68k.r[M68K_SR_SYSTEM];
	const uint32_t now = value & M68K_SR_MASK;
	if ((old ^ now) & M68K_SR_S)
		std::swap(m68k.r[15], m68k.r[M68K_OTHER_SP]);
	m68k.r[M68K_SR_SYSTEM] = now;
	m68k.x = value >> 4 & 1;
	m68k.s = value >> 3 & 1;
	m68k.z = value >> 2 & 1;
	m68k.ov = value >> 1 & 1;
	m68k.cy = value & 1;
}

void rt_exception(uint32_t vector, uint32_t pc) { exception_frame(vector, pc, 0); }
void m68k_stop(uint32_t value)
{
	(void)value;
	stop_run("STOP (not modelled in the translated run)", m68k.pc);
}
void m68k_reset_devices(void) {}

bool machine_load(const uint8_t *rom, size_t size)
{
	if (size < 0x200 || size > 0x400000)
		return false;
	// the cartridge's space mirrors a power of two
	size_t space = 1;
	while (space < size)
		space <<= 1;
	rom_copy.assign(space, 0xFF);
	std::memcpy(rom_copy.data(), rom, size);
	md_insert(rom_copy.data(), uint32_t(space));
	md_board.hooks.now = hook_now;
	md_board.hooks.stall = hook_stall;
	md_board.hooks.sound_sync = hook_sound_sync;
	md_power_on();
	ms_attach(0);

	cpu = new machine_cpu();
	for (int space_number : { int(AS_PROGRAM), int(AS_OPCODES) })
	{
		cpu->space(space_number).read16 = bus_read;
		cpu->space(space_number).write16 = bus_write;
	}
	cpu->space(AS_OPCODES).instructions = true;
	cpu->space(m68000_base_device::AS_CPU_SPACE).read16 = acknowledge;
	cpu->space(m68000_base_device::AS_CPU_SPACE).write16 = bus_write;
	cpu->instruction_hook = on_instruction;
	cpu->log_handler = [](const std::string &message) { std::fputs(message.c_str(), stderr); };
	cpu->start();
	cpu->reset();
	next_line = 0;
	next_line_time = 0;
	return true;
}

void machine_set_host(const MachineHost *given) { host = *given; }

void machine_set_buttons(int pad, uint8_t buttons)
{
	if (pad >= 1 && pad <= 2)
		md_board.pads[pad - 1] = buttons;
}

bool machine_load_leaders(const char *path)
{
	FILE *file = std::fopen(path, "r");
	if (!file)
		return false;
	leader_bits = static_cast<uint8_t *>(std::calloc(1 << 21, 1));
	inside_bits = static_cast<uint8_t *>(std::calloc(1 << 21, 1));
	unsigned address;
	char kind;
	while (std::fscanf(file, "%x %c", &address, &kind) == 2)
	{
		address &= 0xFFFFFF;
		inside_bits[address >> 3] |= uint8_t(1 << (address & 7));
		if (kind == 'L')
			leader_bits[address >> 3] |= uint8_t(1 << (address & 7));
	}
	std::fclose(file);
	return true;
}

void machine_set_leaders(const uint32_t *entries, size_t count)
{
	leader_bits = static_cast<uint8_t *>(std::calloc(1 << 21, 1));
	inside_bits = static_cast<uint8_t *>(std::calloc(1 << 21, 1));
	for (size_t i = 0; i < count; i++)
	{
		const uint32_t address = entries[i] & 0xFFFFFF;
		inside_bits[address >> 3] |= uint8_t(1 << (address & 7));
		if (entries[i] & MACHINE_LEADER)
			leader_bits[address >> 3] |= uint8_t(1 << (address & 7));
	}
}

int machine_picture_width(void) { return (md_board.vdp.regs[12] & 0x81) ? 320 : 256; }

void machine_run_accurate(void)
{
	lazy = false;
	md_board.refresh = 1;
	try
	{
		for (;;)
		{
			// the 68000 runs up to the next line's start, a line at a time at most; then the line begins
			const uint64_t until = next_line_time;
			uint64_t clock = slice_start;
			while (clock < until)
			{
				clock += uint64_t(std::exchange(md_board.z80_bus_debt, 0u)) * MD_CPU_DIVIDER;
				if (clock >= until)
					break;
				const int cycles = int((until - clock + MD_CPU_DIVIDER - 1) / MD_CPU_DIVIDER);
				slice_start = clock;
				run_core(cycles);
				clock = slice_start + uint64_t(run_budget - cpu->icount()) * MD_CPU_DIVIDER;
				slice_start = clock;
			}
			slice_start = clock;
			begin_line();
		}
	}
	catch (const std::exception &error)
	{
		stop_run(error.what(), cpu->pc());
	}
}

void machine_run_lazy(void)
{
	lazy = true;
	md_board.refresh = 0;           // (counted where the board catches up)
	try
	{
		for (;;)
			run_core(1 << 30);
	}
	catch (const std::exception &error)
	{
		stop_run(error.what(), cpu->pc());
	}
}

const rt_ram_entry *ram_entries;     // the code the game runs from its RAM (machine_ram_code)

// the translated instruction at 'pc': the cartridge's, or the RAM's whose bytes the RAM holds
rt_function translated_at(uint32_t pc)
{
	if ((pc & 1) == 0 && pc < rom_copy.size())
		return functions[pc >> 1];
	if (pc >= 0xE00000 && ram_entries)
		for (const rt_ram_entry *entry = ram_entries; entry->function; entry++)
		{
			if (entry->address != pc)
				continue;
			uint32_t i = 0;
			while (i < entry->length && machine_peek8(pc + i) == entry->bytes[i])
				i++;
			if (i == entry->length)
				return entry->function;
		}
	return nullptr;
}

void machine_ram_code(const rt_ram_entry *entries) { ram_entries = entries; }

void machine_run_translated(const rt_entry *const *tables, int count)
{
	lazy = true;
	md_board.refresh = 0;
	// the reset, on the core, up to the first instruction: its time is the lazy model's
	translating = true;
	try
	{
		run_core(1 << 30);
	}
	catch (const first_instruction &)
	{
	}
	translating = false;
	translated = true;
	for (int number = 0; number < 15; number++)
		m68k.r[number] = cpu->reg(number);
	m68k.r[15] = cpu->reg(15);
	m68k.r[M68K_OTHER_SP] = cpu->other_sp();
	m68k.r[M68K_SR_SYSTEM] = 0;
	{
		const uint32_t sr = cpu->sr();
		m68k.r[M68K_SR_SYSTEM] = sr & M68K_SR_MASK;
		m68k.x = sr >> 4 & 1;
		m68k.s = sr >> 3 & 1;
		m68k.z = sr >> 2 & 1;
		m68k.ov = sr >> 1 & 1;
		m68k.cy = sr & 1;
	}
	m68k.pc = cpu->pc() & 0xFFFFFF;
	functions.assign(rom_copy.size() / 2, nullptr);
	for (int t = 0; t < count; t++)
		for (const rt_entry *entry = tables[t]; entry->function; entry++)
			if (entry->address < rom_copy.size())
				functions[entry->address >> 1] = entry->function;
	{
		const uint64_t now = consumed();
		cpu_clock += (now - accounted) * MD_CPU_DIVIDER;
		refresh_cycles += now - accounted;
		accounted = now;
	}
	for (;;)
	{
		const uint32_t pc = m68k.pc;
		if (host.instruction)
			host.instruction(host.user, pc);
		access_clock = cpu_clock;
		if (block_start(pc))
		{
			if (host.block)
				host.block(host.user, pc);
			catch_up(cpu_clock);
			const int level = md_irq_level();
			if (level > int((m68k.r[M68K_SR_SYSTEM] >> 8) & 7))
			{
				take_interrupt(level);
				continue;
			}
		}
		const rt_function function = translated_at(pc);
		if (!function)
			stop_run("no translated instruction", pc);
		m68k.cycles = 0;
		function();
		count_translated(m68k.cycles);
	}
}

// ---- the readable run (game/support.h): the game's C in place of the core ----

namespace {

const md_code_entry *handlers;          // the handlers of the vectors, by address (the game's table.c)
size_t handler_count;
std::vector<uint32_t> saved_status;     // the status register's system byte an interrupt's frame holds, by depth
uint32_t initial_stack;                 // where the 68000's stack starts (the reset vector's first long)
uint32_t game_stack;                    // where the game set it last (set_stack): the translated runs' stacks
struct core_slot { uint32_t offset, value, bytes; };
std::vector<core_slot> core_slots;      // (core_argument: the next core_call's caller's slots)
uint32_t core_stack_top = 0;            // where a core_call's stack starts instead, in a handler that interrupted
                                        // translated code (interrupt_to_c); 0: game_stack

// the 68000's stack in memory, for a game compiled from C (support.h's stack_*: decompiler/stack.py REAL_STACK)
struct kept_stack
{
	bool kept = false;          // (the game keeps it: its first stack_* call)
	uint32_t start = 0;         // where SP stood as the function running started
	int32_t depth = 0;          // where it stands now, from there
	bool calling = false;       // a call was said: the callee starts at 'called'
	uint32_t called = 0;
	bool framed = false;        // A6 holds a frame's address (the C's a6 does not know it)
	uint32_t frame = 0;
};
kept_stack game_frames;
std::vector<uint8_t> saved_frames(0x10000);    // by work RAM offset: the A6 saved there held a frame

uint32_t true_a6()
{
	if (game_frames.framed || !md_registers_of_game || !md_registers_of_game[14])
		return game_frames.frame;
	return *md_registers_of_game[14];
}

// a routine on a stack of its own (support.h's run_coroutine): the handler of an interrupt taken in it may put
// another place in the exception's frame, and the routine stops there until a call goes back to it
struct routine
{
	ucontext_t context;
	std::vector<uint8_t> stack;
	void (*body)(void) = nullptr;
	bool ended = false, stopped = false, going_back = false;
	uint32_t place = 0;             // (where it stopped, where it goes back to)
	uint32_t registers[20] = {};
};
void (*handler_at(uint32_t address))(void);
routine *routine_running = nullptr;
std::unique_ptr<routine> routine_stopped;
ucontext_t routine_caller;
uint32_t routine_registers[20];     // (interrupt_registers: what the block now starting is stopped with)

void routine_registers_set(const uint32_t *values)
{
	for (int number = 0; number < 15; number++)
		if (md_registers_of_game && md_registers_of_game[number])
			*md_registers_of_game[number] = values[number];
	for (int number = 0; number < 5; number++)
		if (md_flags_of_game && md_flags_of_game[number])
			*md_flags_of_game[number] = values[15 + number];
}

void routine_start()
{
	routine *const here = routine_running;
	here->body();
	here->ended = true;
	swapcontext(&here->context, &routine_caller);
}

// the interrupt's handler had the code at 'block' go on at 'place': what is there runs (it returns from the routine
// for the code that was stopped), and the routine waits
void routine_stop(uint32_t block, uint32_t place)
{
	if (!routine_running)
		stop_run("an interrupt's handler has the C go on elsewhere", place);
	routine *const here = routine_running;
	std::copy(routine_registers, routine_registers + 20, here->registers);
	here->place = block;
	here->stopped = true;
	routine_registers_set(here->registers);
	void (*then)(void) = handler_at(place);
	if (!then)
		stop_run("no C where the interrupt's handler has it go on", place);
	const bool calling = game_frames.calling;
	then();
	game_frames.calling = calling;
	swapcontext(&here->context, &routine_caller);
	// (a later call came back to it)
	routine_registers_set(here->registers);
}

void (*handler_at(uint32_t address))(void)
{
	// (a vector into the work RAM: the "jmp" the program put there, to its handler in the ROM, as Sonic 3's)
	for (int hops = 0; hops < 4 && address >= 0xE00000u; hops++)
	{
		const uint16_t opcode = md_peek16(address);
		if (opcode == 0x4EF9)           // jmp (xxx).l
			address = (uint32_t(md_peek16(address + 2)) << 16 | md_peek16(address + 4)) & 0xFFFFFFu;
		else if (opcode == 0x4EF8)      // jmp (xxx).w
			address = uint32_t(int32_t(int16_t(md_peek16(address + 2)))) & 0xFFFFFFu;
		else
			break;
	}
	for (size_t i = 0; i < handler_count; i++)
		if (handlers[i].address == address)
			return handlers[i].function;
	return nullptr;     // (no C: the handler runs on the translated instructions, interrupt_to_c)
}

bool on_core;           // the code running now is the translated instructions (core_call, a handler with no C)

void block_start_c(uint32_t address);
bool redirected;                    // (the C handler that just ran put another place in its exception's frame:)
uint32_t redirected_to;

// the translated instructions from m68k.pc until it comes to 'back' (what was pushed as the return of the call or
// the interrupt): an interrupt taken where a block starts runs its handler's C, or on the core here
void run_core_until(uint32_t back, uint32_t least_sp = 0)
{
	const bool was = on_core;
	on_core = true;
	while (m68k.pc != back || (least_sp && int32_t(m68k.r[15] - least_sp) < 0))
	{
		const uint32_t pc = m68k.pc;
		if (block_start(pc))
		{
			block_start_c(pc);
			if (m68k.pc != pc)
				continue;       // (an interrupt taken on the core: its handler's first instruction)
		}
		const rt_function function = translated_at(pc);
		if (!function)
			stop_run("no translated instruction", pc);
		access_clock = cpu_clock;
		m68k.cycles = 0;
		function();
		count_translated(m68k.cycles);
		access_clock = cpu_clock;
	}
	on_core = was;
}

// what take_interrupt does on the core's state, for the C: the level acknowledged, the status register's system
// byte saved (its frame: the C's registers and flags are its own), the mask raised, the 44 cycles, the handler's C
void interrupt_to_c(int level, uint32_t block)
{
	const uint32_t vector = uint32_t(0x18 + level);
	void (*handler)(void) = handler_at(mem_read32(vector * 4) & 0xFFFFFF);
	if (!handler)
	{
		// a handler with no C (decompile_genesis.py --core-handlers: it reads its frame): taken as the 68000
		// takes it, its frame in memory. On the translated instructions (on_core), the core goes on in the
		// handler; from the C, the frame returns where no code is, and the handler runs until its RTE comes back
		// there (the C's own registers are its variables: the handler's are the core's)
		if (on_core)
		{
			take_interrupt(level);
			access_clock = cpu_clock;
			return;
		}
		// (the registers the C keeps in globals are the 68000's: the handler reads them, Gunstar Heroes' horizontal
		// blank in its RAM writing to the VDP through registers the game keeps for it, and what it leaves in them
		// is what the interrupted code finds after RTE)
		for (int number = 0; number < 15; number++)
			if (md_registers_of_game && md_registers_of_game[number])
				m68k.r[number] = *md_registers_of_game[number];
		uint32_t back = 0xFFFFFC;
		m68k.r[15] = game_stack - 4;
		uint32_t least = 0;
		if (game_frames.kept)
		{
			back = block;
			least = m68k.r[15] = game_frames.start + game_frames.depth;
			m68k.r[14] = true_a6();
		}
		m68k.pc = back;
		take_interrupt(level);
		access_clock = cpu_clock;
		const kept_stack interrupted_stack = game_frames;
		run_core_until(back, least);
		game_frames = interrupted_stack;
		for (int number = 0; number < 15; number++)
			if (number == 14 && game_frames.framed)
				game_frames.frame = m68k.r[14];
			else if (md_registers_of_game && md_registers_of_game[number])
				*md_registers_of_game[number] = m68k.r[number];
		return;
	}
	md_irq_acknowledge(level);
	saved_status.push_back(m68k.r[M68K_SR_SYSTEM]);
	m68k.r[M68K_SR_SYSTEM] = ((m68k.r[M68K_SR_SYSTEM] & ~0x8700u) | M68K_SR_S | uint32_t(level) << 8) & M68K_SR_MASK;
	count_translated(44);
	access_clock = cpu_clock;
	// (a vector into the work RAM: its "jmp" runs as the 68000 runs it, a block of its own with its cycles, on its
	// translated instruction, up to the handler in the ROM)
	for (uint32_t pc = mem_read32(vector * 4) & 0xFFFFFF; pc >= 0xE00000u; pc = m68k.pc)
	{
		if (host.block)
			host.block(host.user, pc);
		catch_up(cpu_clock);
		const rt_function stub = translated_at(pc);
		if (!stub)
			stop_run("no translated instruction", pc);
		m68k.pc = pc;
		m68k.cycles = 0;
		stub();
		count_translated(m68k.cycles);
		access_clock = cpu_clock;
	}
	const bool was = on_core;
	const M68kState interrupted = m68k;
	const uint32_t stack_before = core_stack_top;
	if (was)
	{
		// (the interrupted code runs on the translated instructions: its registers are the core's, which the
		// handler's C reads as the globals it shares with the code (a register an interrupt's handler reads, Rock n'
		// Roll Racing's A4); the handler's wrapper puts the globals back as it found them)
		for (int number = 0; number < 15; number++)
			if (md_registers_of_game && md_registers_of_game[number])
				*md_registers_of_game[number] = m68k.r[number];
		// (and a function the handler's C runs on the translated instructions (core_call) runs on the stack below
		// the interrupted code's, past the 6 bytes of the exception's frame, as on the 68000: not from the stack's
		// start, over the interrupted code's own frames)
		core_stack_top = m68k.r[15] - 6;
	}
	const kept_stack frames = game_frames;
	uint32_t frame_at = 0;
	if (game_frames.kept)
	{
		// (the exception's frame, the status and where the code goes on, below the stack)
		const uint32_t sp = was ? interrupted.r[15] : game_frames.start + game_frames.depth;
		mem_write32(sp - 4, block);
		mem_write16(sp - 6, saved_status.back() | (interrupted.x & 1) << 4 | (interrupted.s & 1) << 3
			| (interrupted.z & 1) << 2 | (interrupted.ov & 1) << 1 | (interrupted.cy & 1));
		frame_at = game_frames.start = sp - 6;
		game_frames.depth = 0;
		game_frames.calling = false;
		if (was)
			game_frames.framed = false;     // (the globals have the core's A6)
	}
	on_core = false;
	handler();
	on_core = was;
	game_frames = frames;
	if (frame_at)
	{
		redirected_to = mem_read32(frame_at + 2) & 0xFFFFFF;
		redirected = redirected_to != (block & 0xFFFFFF);
		if (was && redirected)
			stop_run("an interrupt's handler has the translated code go on elsewhere", redirected_to);
	}
	if (was)
	{
		// (the core as the interrupt found it: a core_call in the handler ran on the same core (Rock n' Roll Racing's
		// vertical blank calling the sound code in its RAM while the main loop runs translated), and the handler puts
		// back what it changed, as the C's wrapper does for its globals; return_from_exception put back the status
		// register's system byte)
		const uint32_t status = m68k.r[M68K_SR_SYSTEM];
		m68k = interrupted;
		m68k.r[M68K_SR_SYSTEM] = status;
		core_stack_top = stack_before;
	}
}

void block_start_c(uint32_t address)
{
	// (after an interrupt's handler returns, the block starts again, as the 68000 comes back to it: the board
	// catches up and another interrupt may be taken)
	for (;;)
	{
		if (host.block)
			host.block(host.user, address);
		catch_up(cpu_clock);
		const int level = md_irq_level();
		if (level <= int((m68k.r[M68K_SR_SYSTEM] >> 8) & 7))
			return;
		const uint32_t before = m68k.pc;
		interrupt_to_c(level, address);
		access_clock = cpu_clock;
		if (redirected)
		{
			redirected = false;
			routine_stop(address, redirected_to);
			access_clock = cpu_clock;
		}
		if (on_core && m68k.pc != before)
			return;     // (taken on the core: it goes on in the handler, and starts this block again after RTE)
	}
}

} // namespace

extern "C" {

uint8_t *md_work_ram;
const uint8_t *md_cartridge;
uint32_t md_cartridge_mask;
uint32_t core_registers[16];
uint32_t *const *md_registers_of_game = nullptr;
uint32_t *const *md_flags_of_game = nullptr;
uint32_t core_flags[5];

void md_block(uint32_t address) { block_start_c(address); }
void set_stack(uint32_t address) { game_stack = address & 0xFFFFFFu; }
void cycles(uint32_t count)
{
	// (the time the next instruction's accesses see: where it starts, as the translated run sets it)
	count_translated(count);
	access_clock = cpu_clock;
}
uint32_t status_system(void) { return m68k.r[M68K_SR_SYSTEM]; }
void write_status(uint32_t value) { m68k.r[M68K_SR_SYSTEM] = value & M68K_SR_MASK; }
void take_interrupts(void) {}
void return_from_exception(void)
{
	if (!saved_status.empty())
	{
		m68k.r[M68K_SR_SYSTEM] = saved_status.back();
		saved_status.pop_back();
	}
}
void stop(uint32_t value)
{
	(void)value;
	stop_run("STOP (not modelled in the readable run)", 0);
}
void reset_devices(void) {}
uint32_t stack_address(int32_t offset)
{
	if (game_frames.kept)
		return game_frames.start + uint32_t(offset);
	return uint32_t(int64_t(initial_stack) - 4 + offset) & 0xFFFFFFFFu; }
void lost_stack(uint32_t address) { stop_run("the code went on with a stack the C does not have", address); }
void invalid_jump(uint32_t target) { stop_run("a jump the C does not have", target); }
void invalid_call(uint32_t target) { stop_run("a call the C cannot make", target); }

// a function the C does not have: its translated instructions run from the registers and flags the C has, on a
// stack of their own where the 68000's starts, until it returns past the address pushed for it
void core_call(uint32_t address, uint32_t d0, uint32_t d1, uint32_t d2, uint32_t d3, uint32_t d4, uint32_t d5,
	uint32_t d6, uint32_t d7, uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4, uint32_t a5, uint32_t a6,
	uint32_t x, uint32_t s, uint32_t z, uint32_t ov, uint32_t cy)
{
	const uint32_t values[15] = { d0, d1, d2, d3, d4, d5, d6, d7, a0, a1, a2, a3, a4, a5, a6 };
	for (int number = 0; number < 15; number++)
		m68k.r[number] = values[number];
	m68k.x = x & 1;
	m68k.s = s & 1;
	m68k.z = z & 1;
	m68k.ov = ov & 1;
	m68k.cy = cy & 1;
	const uint32_t back = 0xFFFFFE;     // (no code there: the return of the call)
	// (the caller's slots from its SP up (core_argument), in memory above the return address as on the 68000)
	uint32_t top = core_stack_top ? core_stack_top : game_stack;
	uint32_t size = 0;
	for (const core_slot &slot : core_slots)
		size = std::max(size, slot.offset + slot.bytes);
	size = (size + 1) & ~1u;
	top -= size;
	for (const core_slot &slot : core_slots)
	{
		if (slot.bytes == 4)
			mem_write32(top + slot.offset, slot.value);
		else if (slot.bytes == 2)
			mem_write16(top + slot.offset, slot.value);
		else
			mem_write8(top + slot.offset, slot.value);
	}
	core_slots.clear();
	m68k.r[15] = top - 4;
	const kept_stack frames = game_frames;
	if (game_frames.kept)
	{
		// (the stack the C keeps in memory: the arguments and the return address are there)
		if (game_frames.calling)
			game_frames.start = game_frames.called;
		game_frames.calling = false;
		m68k.r[15] = game_frames.start;
		m68k.r[14] = game_frames.framed ? game_frames.frame : a6;
		m68k.pc = address;
		run_core_until(mem_read32(game_frames.start) & 0xFFFFFF, game_frames.start + 4);
		game_frames = frames;
		game_frames.start = m68k.r[15] - 4;
		game_frames.calling = false;
		if (game_frames.framed)
			game_frames.frame = m68k.r[14];
	}
	else
	{
		mem_write32(m68k.r[15], back);
		m68k.pc = address;
		run_core_until(back);
	}
	for (int number = 0; number < 16; number++)
		core_registers[number] = m68k.r[number];
	const uint32_t flags[5] = { m68k.x, m68k.s, m68k.z, m68k.ov, m68k.cy };
	for (int number = 0; number < 5; number++)
		core_flags[number] = flags[number];
}

void run_coroutine(void (*body)(void))
{
	if (routine_running)
		stop_run("a routine on a stack of its own runs another", 0);
	const kept_stack frames = game_frames;
	std::unique_ptr<routine> here(new routine);
	here->stack.resize(1 << 20);
	here->body = body;
	getcontext(&here->context);
	here->context.uc_stack.ss_sp = here->stack.data();
	here->context.uc_stack.ss_size = here->stack.size();
	here->context.uc_link = nullptr;
	makecontext(&here->context, routine_start, 0);
	for (;;)
	{
		routine_running = here.get();
		swapcontext(&routine_caller, &here->context);
		routine_running = nullptr;
		if (here->going_back)
		{
			// (it goes back to where the one before it stopped, whose stack goes on in its place)
			if (!routine_stopped || routine_stopped->place != here->place)
				stop_run("no routine stopped there", here->place);
			here = std::move(routine_stopped);
			here->stopped = false;
			continue;
		}
		if (here->stopped)
			routine_stopped = std::move(here);
		break;
	}
	// (its caller finds the stack as an RTS leaves it)
	const bool calling = frames.calling;
	game_frames = frames;
	if (calling)
		game_frames.start = frames.called;
	game_frames.calling = false;
}
void resume_interrupted(uint32_t address, uint32_t status)
{
	routine *const here = routine_running;
	if (!here)
		stop_run("not a routine on a stack of its own", address);
	m68k.r[M68K_SR_SYSTEM] = status & M68K_SR_MASK;
	here->place = address & 0xFFFFFF;
	here->going_back = true;
	swapcontext(&here->context, &routine_caller);
}
void interrupt_registers(uint32_t d0, uint32_t d1, uint32_t d2, uint32_t d3, uint32_t d4, uint32_t d5, uint32_t d6,
	uint32_t d7, uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4, uint32_t a5, uint32_t a6,
	uint32_t x, uint32_t n, uint32_t z, uint32_t v, uint32_t c)
{
	const uint32_t values[20] = { d0, d1, d2, d3, d4, d5, d6, d7, a0, a1, a2, a3, a4, a5, a6, x, n, z, v, c };
	std::copy(values, values + 20, routine_registers);
}

void stack_enter(void)
{
	if (game_frames.calling)
		game_frames.start = game_frames.called;
	game_frames.calling = false;
	game_frames.kept = true;
	game_frames.depth = 0;
}
void stack_call(int32_t offset, uint32_t return_address)
{
	game_frames.called = game_frames.start + uint32_t(offset);
	game_frames.calling = true;
	if (return_address)
		mem_write32(game_frames.called, return_address);
}
void stack_back(int32_t offset) { game_frames.start -= uint32_t(offset); }
void stack_at(int32_t offset) { game_frames.depth = offset; }
void stack_base(uint32_t address, int32_t offset) { game_frames.start = address - uint32_t(offset); }
void stack_write(int32_t offset, uint32_t value, uint32_t bytes)
{
	const uint32_t address = game_frames.start + uint32_t(offset);
	if (bytes == 4)
		mem_write32(address, value);
	else if (bytes == 2)
		mem_write16(address, value);
	else
		mem_write8(address, value);
}
void stack_frame(int32_t offset)
{
	game_frames.frame = game_frames.start + uint32_t(offset);
	game_frames.framed = true;
}
void stack_frame_saved(int32_t offset)
{
	const uint32_t address = game_frames.start + uint32_t(offset);
	mem_write32(address, true_a6());
	saved_frames[address & 0xFFFF] = game_frames.framed;
}
void stack_frame_restored(int32_t offset)
{
	const uint32_t address = game_frames.start + uint32_t(offset);
	game_frames.frame = mem_read32(address);
	game_frames.framed = saved_frames[address & 0xFFFF];
}
std::vector<uint32_t> called_from;
void stack_call_to(uint32_t address, uint32_t return_address)
{
	called_from.push_back(game_frames.start);
	stack_call(int32_t(address - game_frames.start), return_address);
}
void stack_back_to(void)
{
	game_frames.start = called_from.back();
	called_from.pop_back();
}
void stack_frame_left(void)
{
	const uint32_t address = true_a6();
	game_frames.frame = mem_read32(address);
	game_frames.framed = saved_frames[address & 0xFFFF];
}
void stack_frame_plain(void) { game_frames.framed = false; }

void core_argument(uint32_t offset, uint32_t value, uint32_t bytes)
{
	core_slots.push_back({ offset, value, bytes });
}

uint32_t mulu_cycles(uint32_t source) { return rt_mulu_extra(source); }
uint32_t muls_cycles(uint32_t source) { return rt_muls_extra(source); }
uint32_t divu_cycles(uint32_t dividend, uint32_t divisor) { return rt_divu_cycles(dividend, divisor); }
uint32_t divs_cycles(uint32_t dividend, uint32_t divisor) { return rt_divs_cycles(dividend, divisor); }
uint32_t chk_cycles(uint32_t value, uint32_t bound) { return rt_chk_extra(value, bound); }

void machine_run_readable(const md_code_entry *code, size_t count, void (*entry)(void), void (*prepare)(void),
	const struct rt_entry *const *tables, int table_count)
{
	lazy = true;
	md_board.refresh = 0;
	md_work_ram = md_board.work_ram;
	md_cartridge = rom_copy.data();
	md_cartridge_mask = uint32_t(rom_copy.size() - 1);
	prepare();
	handlers = code;
	handler_count = count;
	// the reset, on the core, up to the first instruction: its time is the lazy model's
	translating = true;
	try
	{
		run_core(1 << 30);
	}
	catch (const first_instruction &)
	{
	}
	translating = false;
	translated = true;
	initial_stack = cpu->reg(15);
	game_stack = initial_stack;
	game_frames.start = initial_stack;
	m68k.r[M68K_SR_SYSTEM] = cpu->sr() & M68K_SR_MASK;
	functions.assign(rom_copy.size() / 2, nullptr);
	for (int t = 0; t < table_count; t++)
		for (const rt_entry *item = tables[t]; item->function; item++)
			if (item->address < rom_copy.size())
				functions[item->address >> 1] = item->function;
	{
		const uint64_t now = consumed();
		cpu_clock += (now - accounted) * MD_CPU_DIVIDER;
		refresh_cycles += now - accounted;
		accounted = now;
	}
	access_clock = cpu_clock;
	entry();
	stop_run("the reset's code returned", cpu->pc());
}

} // extern "C"

static uint64_t fnv(const void *data, size_t size)
{
	const uint8_t *bytes = static_cast<const uint8_t *>(data);
	uint64_t hash = 0xcbf29ce484222325ull;
	for (size_t i = 0; i < size; i++)
	{
		hash ^= bytes[i];
		hash *= 0x100000001b3ull;
	}
	return hash;
}

void machine_hashes(uint64_t hashes[MACHINE_HASHES], const long *blank_low, const long *blank_high, int blanks)
{
	static uint8_t ram[sizeof md_board.work_ram];
	md_work_ram_copy(ram);
	for (int i = 0; i < blanks; i++)
		std::memset(ram + blank_low[i], 0, size_t(blank_high[i] - blank_low[i] + 1));
	hashes[0] = fnv(ram, sizeof ram);
	hashes[1] = fnv(md_board.vdp.vram, sizeof md_board.vdp.vram);
	hashes[2] = fnv(md_board.vdp.cram, sizeof md_board.vdp.cram);
	hashes[3] = fnv(md_board.vdp.vsram, sizeof md_board.vdp.vsram);
	hashes[4] = fnv(picture.data(), picture.size() * sizeof(uint32_t));
	hashes[5] = ms_frame_samples_hash();
	hashes[6] = ms_state_hash();
}

const uint32_t *machine_picture(void) { return picture.data(); }
const uint8_t *machine_work_ram(void)
{
	static uint8_t ram[sizeof md_board.work_ram];
	md_work_ram_copy(ram);
	return ram;
}
uint8_t machine_peek8(uint32_t address)
{
	const uint16_t word = md_peek16(address & 0xFFFFFE);
	return (address & 1) ? uint8_t(word) : uint8_t(word >> 8);
}
uint32_t machine_lowest_stack(void) { return lowest_stack; }
uint64_t machine_cycles(void) { return lazy ? cpu_clock : hook_now(); }
uint64_t machine_frame(void) { return frames_ended; }
uint32_t machine_register(int number)
{
	if (!translated)
		return cpu->reg(number);
	if (number < 16)
		return m68k.r[number];
	if (number == 16)
		return m68k_read_sr();
	return m68k.pc;
}

}
