/**
 *    Name:        mdsound.cpp
 *    Description: the reference's sound side of the Mega Drive: MAME's Z80, ymfm's YM2612 and MAME's Sega
 *                 PSG (SN76489), on the board's time (mdsound.h)
 *    Version:     0.1.0
 *    Created:     13-11-2026
 *    Modified:    13-11-2026
 *
 *    license:BSD-3-Clause
 *    Built as arcade-decomp's konami/reference/sound/ksound.cpp is (the shared core, tools/core): MAME's
 *    files are included inside a namespace of their own (ms) after that folder's stand-in for MAME's emu.h,
 *    the Z80 core is system32/reference/mame/z80's (MAME 0.289's), the PSG is this folder's copy of MAME
 *    0.289's sn76496.cpp (BSD-3-Clause, Nicola Salmoria), the YM2612 is ymfm's (system32/reference/ymfm,
 *    BSD-3-Clause, Aaron Giles). As MAME's megadriv.cpp wires them: the Z80's memory is the board's
 *    (md_z80_read and md_z80_write), its INT line is the VDP's, its reset line also resets the YM2612.
 *
 *    The Z80 runs in slices that end where the board's time asks, or at the YM2612's timers, so that a timer
 *    runs out when its time comes; the PSG and the YM2612 are brought up to the present before each write.
 */
#include "mdsound.h"

#include "md/machine.h"

#include "ymfm_opn.h"

#include <algorithm>
#include <bit>
#include <cassert>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <ostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <set>
#include <utility>
#include <vector>

#include <ucontext.h>

namespace ms
{
#include "emu.h"
#include "logmacro.h"
#include "z80.cpp"
#include "z80dasm.cpp"
#include "sn76496.cpp"
}

namespace
{

constexpr uint64_t kZ80Period = MD_Z80_DIVIDER;             // master clocks a Z80 cycle
constexpr uint64_t kFmClockPeriod = MD_CPU_DIVIDER;         // master clocks a YM2612 clock
constexpr uint64_t kFmPeriod = MD_CPU_DIVIDER * 144;        // master clocks a YM2612 sample (6 x 24 clocks)
constexpr uint64_t kPsgPeriod = MD_Z80_DIVIDER * 2;         // master clocks a PSG sample (MAME's clock / 2)

// how many samples of a chip that makes one every 'period' start before board time 'time'
uint64_t samples_before(uint64_t time, uint64_t period)
{
	return (time + period - 1) / period;
}

// ---- time: the board's, and while the Z80 runs, where its slice started and how long it is ----

uint64_t g_time = 0;                        // master clock the sound side has reached
bool g_running = false;
uint64_t g_slice_start = 0;
int g_slice_budget = 0;                     // Z80 cycles
uint64_t g_now_override = UINT64_MAX;       // while a timer fires, its own time
uint64_t g_z80_cycles = 0;

class sound_cpu : public ms::z80_device
{
public:
	explicit sound_cpu(const ms::machine_config &config) : ms::z80_device(config, "audiocpu", nullptr, MD_Z80_CLOCK) {}

	// how many of the slice's cycles have gone by
	int cycles_done() const { return g_slice_budget - cycles_left(); }

	// end the running slice early, with no more than 'left' cycles to go: how many it took off
	int cut_slice(int left)
	{
		const int taken = cycles_left() - left;
		if (taken <= 0)
			return 0;
		m_icount -= taken;
		m_cut += taken;
		return taken;
	}
	// the Z80 loses 'cycles' within its slice (an access to the 68000's bus)
	void lose(int cycles) { m_icount -= cycles; }

	// the lazy model takes the interrupt itself, as the core's take_interrupt does in interrupt mode 1: the
	// return address on the stack, IFF1 and IFF2 off, the refresh register counted up, on to the handler
	void interrupt_to(uint16_t handler)
	{
		m_sp.w = uint16_t(m_sp.w - 1);
		md_z80_write(m_sp.w, m_pc.b.h);
		m_sp.w = uint16_t(m_sp.w - 1);
		md_z80_write(m_sp.w, m_pc.b.l);
		m_pc.w = handler;
		m_iff1 = m_iff2 = false;
		m_r++;
	}
	bool interrupts_on() const { return m_iff1; }
	uint16_t sp() const { return m_sp.w; }

	// back to the start of the instruction whose opcode the core read as the slice ended: the read's step ran out
	// of cycles before the fetch counted (no PC++, no refresh count), so only the rest of it is dropped
	void restart_at(uint16_t address)
	{
		m_pc.w = address;
		m_ref = 0xffff00;
	}
	int run_slice(int cycles)
	{
		m_cut = 0;
		const int done = run(cycles);
		return done - m_cut;
	}

private:
	int m_cut = 0;
};

ms::machine_config g_config;
std::unique_ptr<sound_cpu> g_z80;
uint8_t g_executed[0x10000 / 8];

// ---- the lazy Z80 (ms_use_timing, ms_use_c) ----
//
// The timing model of the Z80's decompiler (decompile_sound.py's, System 32's s32sound.cpp keeps it the same way):
// every block adds its cycles where it starts, and a condition's longer way its extra ones; every access happens
// where its block starts; the YM2612's timers run out and an interrupt is taken only there; an access to the
// 68000's bus adds the cycles the Z80 waits. The Z80 stops for the board only where a block starts, once its
// time is past the board's (the reference cuts the core's slice there and starts the block again when it goes on;
// the C yields to the board in z80_block). Where the Z80 starts after a reset, its RAM says which program it runs:
// one the timing model or the C has (their code bytes), or another, which runs on the core cycle by cycle.

struct block_timing
{
	int cycles;
	uint16_t last;          // the block's last instruction
	uint8_t length;         // its length
	int extra;              // its condition's longer way
};

struct lazy_program
{
	std::vector<std::pair<uint16_t, std::vector<uint8_t>>> code;    // its instructions' bytes
	std::map<uint16_t, block_timing> blocks;                        // the reference's (ms_use_timing)
	std::set<uint16_t> repeats;
	void (*entry)(void) = nullptr;                                  // the C's (ms_use_c)
	void (*irq)(void) = nullptr;
};

std::vector<lazy_program> g_programs;
bool g_select = true;                       // a reset: the program is chosen where the Z80 starts again

struct
{
	const lazy_program *program = nullptr;  // the program the Z80 runs lazily (none: cycle by cycle)
	uint64_t clock = 0;                     // where the next block starts, Z80 cycles
	uint64_t access = 0;                    // when the current block's accesses happen
	uint64_t until = 0;                     // the board's time, where the Z80 stops
	bool stop = false;                      // the hook stopped the core where a block starts
	bool rewind = false;                    // the core read that block's opcode before it stopped
	uint16_t resume = 0;
	bool line = false;                      // the board's interrupt line
	int previous = -1;                      // the instruction before this one
	uint8_t previous_opcode = 0;
	const block_timing *current = nullptr;
	bool iff = false;                       // the C's: interrupts on
	bool ei_delay = false;                  // the C's: an EI ended the block before
	bool entering = false;                  // the C's: an interrupt's handler is about to start its first block
	uint32_t low_sp = 0x10000, high_sp = 0; // the reference's: the stack's extent at blocks' starts
} g_lazy;

constexpr int kInterruptCycles = 13;        // the interrupt's acknowledge, in the timing model
constexpr uint16_t kIrqHandler = 0x0038;    // interrupt mode 1
uint64_t board_time(uint64_t z80) { return z80 * kZ80Period; }
uint64_t z80_time(uint64_t board) { return (board + kZ80Period - 1) / kZ80Period; }
bool g_c_running = false;                   // the C's coroutine runs

uint64_t now()
{
	if (g_now_override != UINT64_MAX)
		return g_now_override;
	if (g_lazy.program && (g_running || g_c_running))
		return board_time(g_lazy.access);
	return g_running ? g_slice_start + uint64_t(g_z80->cycles_done()) * kZ80Period : g_time;
}

// ---- a chip's samples: 'outputs' channels interleaved, from sample number 'first' on ----

struct samples
{
	int outputs = 1;
	std::vector<float> data;
	uint64_t first = 0;
	uint64_t made = 0;                // samples made so far

	explicit samples(int count) : outputs(count) {}
	void push(const float *values)
	{
		data.insert(data.end(), values, values + outputs);
		made++;
	}
};

samples g_fm_samples(2);
samples g_psg_samples(1);

// ---- the YM2612 (its IRQ goes nowhere on this board) ----

class fm_chip : public ymfm::ymfm_interface
{
public:
	fm_chip() : m_chip(*this) { m_chip.reset(); }

	// every sample that starts before board time 'time' (x / 32768, as ksound takes ymfm's)
	void catch_up(uint64_t time)
	{
		const uint64_t due = samples_before(time, kFmPeriod);
		ymfm::ym2612::output_data output;
		while (g_fm_samples.made < due)
		{
			m_chip.generate(&output);
			const float values[2] = { float(output.data[0]) * (1.0f / 32768.0f), float(output.data[1]) * (1.0f / 32768.0f) };
			g_fm_samples.push(values);
		}
	}
	uint8_t read(unsigned offset)
	{
		catch_up(now());
		return m_chip.read(offset);
	}
	void write(unsigned offset, uint8_t data)
	{
		catch_up(now());
		m_chip.write(offset, data);
	}
	void reset()
	{
		catch_up(now());
		m_chip.reset();
		m_deadline[0] = m_deadline[1] = UINT64_MAX;
	}
	uint64_t next_timer() const { return std::min(m_deadline[0], m_deadline[1]); }
	// the timers due by board time 'time', in the order they run out
	void fire(uint64_t time)
	{
		while (next_timer() <= time)
		{
			const int number = m_deadline[0] <= m_deadline[1] ? 0 : 1;
			const uint64_t when = m_deadline[number];
			m_deadline[number] = UINT64_MAX;
			catch_up(when);
			g_now_override = when;
			m_engine->engine_timer_expired(uint32_t(number));
			g_now_override = UINT64_MAX;
		}
	}

	// ymfm_interface
	void ymfm_set_timer(uint32_t number, int32_t clocks) override
	{
		if (clocks < 0)
		{
			m_deadline[number] = UINT64_MAX;
			return;
		}
		m_deadline[number] = now() + uint64_t(clocks) * kFmClockPeriod;
		// a running Z80 stops by then, for the timer to run out on time
		if (g_running && !g_lazy.program && g_now_override == UINT64_MAX
			&& m_deadline[number] < g_slice_start + uint64_t(g_slice_budget) * kZ80Period)
		{
			const uint64_t at = g_slice_start + uint64_t(g_z80->cycles_done()) * kZ80Period;
			const int left = m_deadline[number] > at ? int((m_deadline[number] - at + kZ80Period - 1) / kZ80Period) : 0;
			g_slice_budget -= g_z80->cut_slice(left);
		}
	}
	void ymfm_set_busy_end(uint32_t clocks) override
	{
		m_busy_until = now() + uint64_t(clocks) * kFmClockPeriod;
	}
	bool ymfm_is_busy() override
	{
		return now() < m_busy_until;
	}

private:
	ymfm::ym2612 m_chip;
	uint64_t m_deadline[2] = { UINT64_MAX, UINT64_MAX };
	uint64_t m_busy_until = 0;
};

std::unique_ptr<fm_chip> g_fm;

// ---- the PSG: MAME's, its stream pulled up to the present before each write ----

class psg_chip : public ms::segapsg_device
{
public:
	explicit psg_chip(const ms::machine_config &config) : ms::segapsg_device(config, "psg", nullptr, MD_Z80_CLOCK)
	{
		stream().m_before_change = [this]() { catch_up(now()); };
	}
	void catch_up(uint64_t time)
	{
		const uint64_t due = samples_before(time, kPsgPeriod);
		if (due <= g_psg_samples.made)
			return;
		const int count = int(due - g_psg_samples.made);
		generate(count);
		for (int index = 0; index < count; index++)
		{
			const float value = stream().m_outputs[0][size_t(index)];
			g_psg_samples.push(&value);
		}
	}
};

std::unique_ptr<psg_chip> g_psg;

uint16_t g_z80_pc = 0;
bool g_fresh = true;                        // the Z80 has not run since its reset
std::vector<std::vector<uint8_t>> g_images; // its RAM where it started after a reset, each different one once

void lazy_instruction(uint16_t pc);

void on_instruction(ms::offs_t address)
{
	const uint16_t pc = uint16_t(address);
	if (g_fresh)
	{
		g_fresh = false;
		std::vector<uint8_t> image(md_board.z80_ram, md_board.z80_ram + sizeof(md_board.z80_ram));
		if (std::find(g_images.begin(), g_images.end(), image) == g_images.end())
			g_images.push_back(std::move(image));
	}
	g_z80_pc = pc;
	g_executed[pc >> 3] |= uint8_t(1u << (pc & 7));
	if (g_lazy.program)
		lazy_instruction(pc);
}

// MS_BLOCKS=FILE: every block the lazy Z80 starts, "ACCESS CYCLES [PC]" (the C does not know its PC), to find
// where the C and the reference part
FILE *g_block_log = std::getenv("MS_BLOCKS") ? std::fopen(std::getenv("MS_BLOCKS"), "w") : nullptr;
void log_block(int cycles, int pc)
{
	if (!g_block_log)
		return;
	if (pc >= 0)
		std::fprintf(g_block_log, "%llu %d %04X\n", (unsigned long long)g_lazy.access, cycles, pc);
	else
		std::fprintf(g_block_log, "%llu %d\n", (unsigned long long)g_lazy.access, cycles);
}

// a block starts at 'pc' (the reference's hook): the timers due, an interrupt if the Z80 takes one, the block's time
void start_block(uint16_t pc)
{
	for (;;)
	{
		g_fm->fire(board_time(g_lazy.clock));
		if (!g_z80->interrupts_on() || g_lazy.previous_opcode == 0xFB || !g_lazy.line)
			break;
		g_z80->interrupt_to(kIrqHandler);
		pc = kIrqHandler;
		g_lazy.clock += kInterruptCycles;
		g_lazy.previous_opcode = 0;
	}
	const auto found = g_lazy.program->blocks.find(pc);
	if (found == g_lazy.program->blocks.end())
	{
		std::fprintf(stderr, "the Z80 starts a block at %04X the timing model does not have\n", pc);
		std::exit(1);
	}
	g_lazy.current = &found->second;
	g_lazy.access = g_lazy.clock;
	g_lazy.clock += uint64_t(found->second.cycles);
	log_block(found->second.cycles, pc);
	if (pc != 0x0000)       // (the reset's block starts before the program sets SP)
	{
		g_lazy.low_sp = std::min<uint32_t>(g_lazy.low_sp, g_z80->sp());
		g_lazy.high_sp = std::max<uint32_t>(g_lazy.high_sp, g_z80->sp());
	}
}

void lazy_instruction(uint16_t pc)
{
	const int previous = g_lazy.previous;
	g_lazy.previous = pc;
	if (previous == pc && g_lazy.program->repeats.count(pc))
	{
		g_lazy.clock += 21;     // another round of a block move
		return;
	}
	if (g_lazy.program->blocks.count(pc))
	{
		// the way the last block left: its condition's longer way adds its extra cycles
		const block_timing *last = g_lazy.current;
		if (last != nullptr && previous == last->last && pc != uint16_t(last->last + last->length))
			g_lazy.clock += uint64_t(last->extra);
		if (board_time(g_lazy.clock) >= g_lazy.until)
		{
			// the board's time reached: it takes over, and when the Z80 goes on this block starts (its way in
			// is counted already)
			g_lazy.stop = true;
			g_lazy.rewind = true;
			g_lazy.resume = pc;
			g_lazy.previous = previous;
			g_lazy.current = nullptr;
			g_slice_budget -= g_z80->cut_slice(0);
			return;
		}
		start_block(pc);
	}
	g_lazy.previous_opcode = md_z80_read(pc);
}

// the program the Z80's RAM holds where it starts: one of g_programs, by its code bytes (one the C has first: a run
// given both the C and the timing model runs the C)
const lazy_program *chosen_program()
{
	for (int with_c = 1; with_c >= 0; with_c--)
	for (const lazy_program &program : g_programs)
	{
		if ((program.entry != nullptr) != (with_c == 1))
			continue;
		bool same = !program.code.empty();
		for (const auto &[address, bytes] : program.code)
			for (size_t i = 0; same && i < bytes.size(); i++)
				same = md_board.z80_ram[(address + i) & 0x1FFF] == bytes[i];
		if (same)
			return &program;
	}
	return nullptr;
}

ucontext_t g_board_context, g_c_context;
std::vector<uint8_t> g_c_stack(1 << 20);
bool g_c_started = false;

void c_main()
{
	g_lazy.program->entry();
	std::fprintf(stderr, "the Z80's C returned\n");
	std::exit(1);
}

// the lazy Z80 up to the first block that starts at or past board time 'until'
void run_lazy(uint64_t until)
{
	if (!md_z80_running())
	{
		g_fm->fire(until);
		g_lazy.clock = std::max(g_lazy.clock, z80_time(until));
		return;
	}
	if (board_time(g_lazy.clock) >= until)
		return;
	g_lazy.until = until;
	if (g_lazy.program->entry)
	{
		if (!g_c_started)
		{
			getcontext(&g_c_context);
			g_c_context.uc_stack.ss_sp = g_c_stack.data();
			g_c_context.uc_stack.ss_size = g_c_stack.size();
			g_c_context.uc_link = nullptr;
			makecontext(&g_c_context, c_main, 0);
			g_c_started = true;
		}
		g_c_running = true;
		swapcontext(&g_board_context, &g_c_context);
		g_c_running = false;
		return;
	}
	if (g_lazy.rewind)
	{
		g_z80->restart_at(g_lazy.resume);
		g_lazy.rewind = false;
	}
	g_lazy.stop = false;
	while (!g_lazy.stop)
	{
		g_slice_budget = 1 << 20;
		g_running = true;
		const int done = g_z80->run_slice(g_slice_budget);
		g_running = false;
		g_z80_cycles += uint64_t(std::max(done, 0));
	}
}

// the Z80 (while the board lets it run) and the YM2612's timers up to board time 'until'
void run_to(uint64_t until)
{
	if (g_select && md_z80_running())
	{
		g_select = false;
		g_lazy.program = chosen_program();
		g_lazy.clock = z80_time(g_time);
		g_lazy.rewind = g_lazy.stop = false;
		g_lazy.previous = -1;
		g_lazy.previous_opcode = 0;
		g_lazy.current = nullptr;
		g_lazy.iff = g_lazy.ei_delay = g_lazy.entering = false;
		g_c_started = false;
		g_z80->set_input_line(ms::INPUT_LINE_IRQ0, g_lazy.program || !g_lazy.line ? ms::CLEAR_LINE : ms::ASSERT_LINE);
	}
	if (g_lazy.program)
	{
		run_lazy(until);
		g_time = std::max(g_time, until);
		return;
	}
	while (g_time < until)
	{
		g_fm->fire(g_time);
		const uint64_t end = std::min(until, std::max(g_fm->next_timer(), g_time + 1));
		if (!md_z80_running())
		{
			g_time = end;
			continue;
		}
		g_slice_start = g_time;
		g_slice_budget = int(std::max<uint64_t>((end - g_time + kZ80Period - 1) / kZ80Period, 1));
		g_running = true;
		const int done = g_z80->run_slice(g_slice_budget);
		g_running = false;
		g_time += uint64_t(std::max(done, 0)) * kZ80Period;
		g_z80_cycles += uint64_t(std::max(done, 0));
	}
	g_fm->fire(g_time);
}

// ---- recording ----

uint64_t g_frame_samples_hash = 0;
std::vector<int16_t> g_mix;

uint64_t hash_bytes(const void *data, size_t size, uint64_t hash)
{
	const uint8_t *bytes = static_cast<const uint8_t *>(data);
	for (size_t index = 0; index < size; index++)
		hash = (hash ^ bytes[index]) * 0x100000001b3ull;
	return hash;
}

// the chip's samples that start before 'due' out of it, into the hash
uint64_t take(samples &source, uint64_t due, uint64_t hash, std::vector<float> &out)
{
	const size_t count = size_t(std::min<uint64_t>(due - source.first, source.data.size() / size_t(source.outputs))) * size_t(source.outputs);
	out.assign(source.data.begin(), source.data.begin() + ptrdiff_t(count));
	source.data.erase(source.data.begin(), source.data.begin() + ptrdiff_t(count));
	source.first += count / size_t(source.outputs);
	return hash_bytes(out.data(), out.size() * sizeof(float), hash);
}

} // namespace

extern "C" void ms_attach(uint64_t time)
{
	g_z80 = std::make_unique<sound_cpu>(g_config);
	// an access to the 68000's bus costs the Z80 the arbitration's cycles (md/machine.h)
	g_z80->space(ms::AS_PROGRAM).read = [](ms::offs_t address) {
		const uint8_t value = md_z80_read(uint16_t(address));
		const uint32_t wait = std::exchange(md_board.z80_bus_wait, 0u);
		g_z80->lose(int(wait));
		if (g_lazy.program)
			g_lazy.clock += wait;
		return value;
	};
	g_z80->space(ms::AS_PROGRAM).write = [](ms::offs_t address, uint8_t data) {
		md_z80_write(uint16_t(address), data);
		const uint32_t wait = std::exchange(md_board.z80_bus_wait, 0u);
		g_z80->lose(int(wait));
		if (g_lazy.program)
			g_lazy.clock += wait;
	};
	g_z80->space(ms::AS_IO).read = [](ms::offs_t) { return uint8_t(0xff); };
	g_z80->space(ms::AS_IO).write = [](ms::offs_t, uint8_t) {};
	g_z80->irq_vector = []() { return 0xff; };    // (interrupt mode 1 reads no vector; the line is the VDP's)
	g_z80->instruction_hook = on_instruction;
	g_z80->start();
	g_z80->reset();

	g_fm = std::make_unique<fm_chip>();
	g_psg = std::make_unique<psg_chip>(g_config);
	g_psg->start();
	g_psg->reset();

	md_board.hooks.fm_read = [](unsigned port) { return g_fm->read(port); };
	md_board.hooks.fm_write = [](unsigned port, uint8_t data) { g_fm->write(port, data); };
	md_board.hooks.psg_write = [](uint8_t data) { g_psg->write(data); };
	md_board.hooks.z80_reset = [](int held) {
		if (held)
		{
			g_fm->reset();
			g_z80->reset();
			g_fresh = true;
			g_select = true;
		}
	};
	md_board.hooks.z80_irq = [](int raised) {
		g_lazy.line = raised != 0;      // (the lazy model takes the interrupt itself where a block starts)
		if (!g_lazy.program)
			g_z80->set_input_line(ms::INPUT_LINE_IRQ0, raised ? ms::ASSERT_LINE : ms::CLEAR_LINE);
	};
	g_time = time;
	g_fm_samples.first = g_fm_samples.made = samples_before(time, kFmPeriod);
	g_psg_samples.first = g_psg_samples.made = samples_before(time, kPsgPeriod);
}

extern "C" void ms_run_until(uint64_t time)
{
	run_to(time);
}

extern "C" void ms_end_frame(uint64_t time)
{
	run_to(time);
	g_fm->catch_up(time);
	g_psg->catch_up(time);

	const uint64_t fm_first = g_fm_samples.first, psg_first = g_psg_samples.first;
	std::vector<float> fm, psg;
	uint64_t hash = 0xcbf29ce484222325ull;
	hash = take(g_fm_samples, samples_before(time, kFmPeriod), hash, fm);
	g_frame_samples_hash = take(g_psg_samples, samples_before(time, kPsgPeriod), hash, psg);

	// the mix at the YM2612's rate: each PSG sample that starts within a YM2612 sample's period, averaged
	g_mix.clear();
	for (size_t index = 0; index < fm.size() / 2; index++)
	{
		const uint64_t start = (fm_first + index) * kFmPeriod, end = start + kFmPeriod;
		const uint64_t from = std::max(samples_before(start, kPsgPeriod), psg_first);
		const uint64_t to = std::min(samples_before(end, kPsgPeriod), psg_first + psg.size());
		float level = 0.0f;
		if (to > from)
		{
			for (uint64_t sample = from; sample < to; sample++)
				level += psg[size_t(sample - psg_first)];
			level /= float(to - from);
		}
		for (int side = 0; side < 2; side++)
		{
			const float mixed = 0.50f * fm[index * 2 + size_t(side)] + 0.50f * level;
			g_mix.push_back(int16_t(std::clamp(int(mixed * 32768.0f), -32768, 32767)));
		}
	}
}

extern "C" uint64_t ms_frame_samples_hash(void)
{
	return g_frame_samples_hash;
}

uint32_t g_blank_low = 1, g_blank_high = 0;     // the Z80's RAM the hash takes as zeros (ms_z80_blank)

extern "C" void ms_z80_blank(uint32_t low, uint32_t high)
{
	g_blank_low = low;
	g_blank_high = high;
}

extern "C" uint64_t ms_state_hash(void)
{
	uint8_t ram[sizeof(md_board.z80_ram)];
	std::memcpy(ram, md_board.z80_ram, sizeof ram);
	for (uint32_t address = g_blank_low; address <= g_blank_high && address < sizeof ram; address++)
		ram[address] = 0;
	return hash_bytes(ram, sizeof ram, 0xcbf29ce484222325ull);
}

extern "C" const int16_t *ms_frame_mix(size_t *count)
{
	*count = g_mix.size();
	return g_mix.data();
}

extern "C" uint32_t ms_mix_rate(void)
{
	return uint32_t(MD_MASTER_CLOCK / kFmPeriod);
}

extern "C" uint64_t ms_z80_cycles(void)
{
	return g_z80_cycles;
}

extern "C" const uint8_t *ms_executed(void)
{
	return g_executed;
}

extern "C" uint16_t ms_z80_pc(void)
{
	return g_z80_pc;
}

extern "C" size_t ms_z80_images(void)
{
	return g_images.size();
}

extern "C" const uint8_t *ms_z80_image(size_t number)
{
	return g_images[number].data();
}

// ---- the lazy Z80's programs ----

static int use_timing(std::istream &file);

extern "C" int ms_use_timing(const char *path)
{
	std::ifstream file(path);
	if (!file)
		return 0;
	return use_timing(file);
}

extern "C" int ms_use_timing_text(const char *text)
{
	std::istringstream file(text);
	return use_timing(file);
}

static int use_timing(std::istream &file)
{
	lazy_program program;
	std::string line;
	while (std::getline(file, line))
	{
		std::istringstream words(line);
		std::string kind;
		words >> kind;
		unsigned address = 0;
		if (kind == "repeat")
			words >> std::hex >> address, program.repeats.insert(uint16_t(address));
		else if (kind == "code")
		{
			std::string hex;
			words >> std::hex >> address >> hex;
			std::vector<uint8_t> bytes;
			for (size_t i = 0; i + 1 < hex.size(); i += 2)
				bytes.push_back(uint8_t(std::stoul(hex.substr(i, 2), nullptr, 16)));
			program.code.emplace_back(uint16_t(address), std::move(bytes));
		}
		else if (kind == "block")
		{
			block_timing block{};
			unsigned last = 0, length = 0;
			words >> std::hex >> address >> std::dec >> block.cycles >> std::hex >> last >> std::dec >> length >> block.extra;
			block.last = uint16_t(last);
			block.length = uint8_t(length);
			program.blocks[uint16_t(address)] = block;
		}
	}
	if (program.blocks.empty() || program.code.empty())
		return 0;
	g_programs.push_back(std::move(program));
	return 1;
}

extern "C" void ms_use_c(const ms_c_program *programs, size_t count)
{
	for (size_t number = 0; number < count; number++)
	{
		lazy_program program;
		for (size_t range = 0; range < programs[number].code_count; range++)
		{
			const ms_code_range &code = programs[number].code[range];
			program.code.emplace_back(code.address, std::vector<uint8_t>(code.bytes, code.bytes + code.length));
		}
		program.entry = programs[number].entry;
		program.irq = programs[number].irq;
		g_programs.push_back(std::move(program));
	}
}

extern "C" int ms_z80_stack(uint32_t *low, uint32_t *high)
{
	*low = g_lazy.low_sp;
	*high = g_lazy.high_sp;
	return g_lazy.low_sp <= g_lazy.high_sp;
}

// ---- what the Z80's C runs on (genesis/runtime/z80/sound/support.h) ----

namespace
{

// the C yields to the board where a block starts past the board's time, as the reference's core stops there
void yield_while_due()
{
	while (board_time(g_lazy.clock) >= g_lazy.until)
		swapcontext(&g_c_context, &g_board_context);
}

uint32_t waited()
{
	return std::exchange(md_board.z80_bus_wait, 0u);
}

} // namespace

extern "C" void z80_block(uint32_t cycles, uint32_t fetches)
{
	(void)fetches;
	if (g_lazy.entering)
		g_lazy.entering = false;    // (an interrupt's handler: its first block starts where the interrupt is taken)
	else
	{
		for (;;)
		{
			yield_while_due();
			g_fm->fire(board_time(g_lazy.clock));
			if (!g_lazy.iff || g_lazy.ei_delay || !g_lazy.line || !g_lazy.program->irq)
				break;
			// the interrupt: its cycles, then the handler, whose RETI comes back to this block's start
			g_lazy.clock += kInterruptCycles;
			g_lazy.iff = false;
			g_fm->fire(board_time(g_lazy.clock));
			g_lazy.entering = true;
			g_lazy.program->irq();
		}
	}
	g_lazy.ei_delay = false;
	g_lazy.access = g_lazy.clock;
	g_lazy.clock += cycles;
	log_block(int(cycles), -1);
}

extern "C" void z80_cycles(uint32_t cycles) { g_lazy.clock += cycles; }
extern "C" void interrupts_off(void) { g_lazy.iff = false; }
extern "C" void interrupts_on(void) { g_lazy.iff = true; }
extern "C" void interrupts_on_after_block(void) { g_lazy.iff = true; g_lazy.ei_delay = true; }
extern "C" void port_out(uint32_t port, uint32_t value) { (void)port; (void)value; }

extern "C" uint32_t z80_read8(uint32_t address)
{
	const uint8_t value = md_z80_read(uint16_t(address));
	g_lazy.clock += waited();
	return value;
}

extern "C" void z80_write8(uint32_t address, uint32_t value)
{
	md_z80_write(uint16_t(address), uint8_t(value));
	g_lazy.clock += waited();
}

extern "C" uint32_t z80_read16(uint32_t address)
{
	const uint32_t low = z80_read8(address);
	return low | z80_read8(uint16_t(address + 1)) << 8;
}

extern "C" void z80_write16(uint32_t address, uint32_t value)
{
	z80_write8(address, value & 0xFF);
	z80_write8(uint16_t(address + 1), value >> 8 & 0xFF);
}

extern "C" void move_block(uint32_t source, uint32_t destination, uint32_t count, uint32_t upward)
{
	const uint32_t rounds = count ? count : 0x10000;
	for (uint32_t round = 0; round < rounds; round++)
	{
		z80_write8(destination, z80_read8(source));
		source = uint16_t(upward ? source + 1 : source - 1);
		destination = uint16_t(upward ? destination + 1 : destination - 1);
	}
	g_lazy.clock += 21u * (rounds - 1);
}
