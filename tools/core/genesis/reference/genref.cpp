/**
 *    Name:        genref.cpp
 *    Description: the Mega Drive reference: runs the original game on the board and MAME's 68000
 *                 (runtime/md_machine.cpp) for a number of frames, and writes what the game's C is checked against
 *
 *    Usage: genref <rom> <frames> [--input FILE] [--hashes FILE] [--trace FILE] [--jumps FILE] [--ram-code FILE]
 *                  [--leaders FILE] [--lazy] [--blocks FILE FROM TO] [--blank LOW HIGH]... [--ram-at FRAME FILE]
 *                  [--picture FRAMES PREFIX]
 *
 *    --input    the pads: lines "FRAME BUTTONS [BUTTONS2]" ('#' starts a comment); from that frame on, pad 1 (and
 *               pad 2) hold BUTTONS, letters among U D L R A B C S (Start), or '-' for none
 *    --hashes   one line per frame, after the frame ran: the frame number, then 64-bit FNV-1a hashes of work RAM
 *               (64 KB), VRAM, CRAM, VSRAM, the picture (320x224 as the board draws it), the frame's sound (the
 *               YM2612's and the PSG's samples) and the Z80's RAM
 *    --trace    every instruction address the 68000 executed: "AAAAAA FIRST_FRAME COUNT", sorted
 *    --jumps    where the jumps and calls through registers went (JMP and JSR with (An), (d16,An), (d8,An,Xn),
 *               (d8,PC,Xn)): "FROM TO COUNT"
 *    --ram-code the code the 68000 ran in work RAM, as it found it there: "AAAAAA BYTES FIRST_FRAME COUNT", BYTES the
 *               10 bytes at the address when it ran them (code the game writes again is another line)
 *    --readable the lazy model with the game's readable C in place of the core (a genref built with it: the
 *               decompiler's output, tools/core/genesis/decompile_genesis.py, and the translated instructions for
 *               what it does not have, as GENESIS_READABLE)
 *    --translated  the lazy model with the game's translated instructions in place of the core (a genref built with
 *               them: the translator's output, tools/core/genesis/translate_68000.py, as GENESIS_TRANSLATED)
 *    --lazy     the timing a game's C keeps (runtime/md_machine.h): the board catches up where a block starts and
 *               before an access to its registers; interrupts are taken only where a block starts
 *    --leaders  where blocks start (lines "AAAAAA L", or "AAAAAA -" inside a block): without it, with --lazy, every
 *               instruction starts one
 *    --blocks   each block start of frames FROM to TO: "FRAME ADDRESS CYCLES" (the 68000's master clock), to find
 *               where two runs part (--lazy)
 *    --blank    LOW HIGH: the work RAM hash takes its bytes LOW to HIGH (offsets 0-FFFF, hexadecimal) as zeros (the
 *               stack, which the C keeps in its variables); repeatable
 *    --ram-at   writes work RAM after the given frame
 *    --picture  FRAMES PREFIX: the picture after each frame of the list ("100,200"), PREFIX_FRAME.ppm
 *    --watch    ADDRESSES FILE: the work RAM bytes at ADDRESSES ("FFF600,FFFE10", hexadecimal) after each frame,
 *               "FRAME BYTE...": to see where a recorded input has the game
 *    --interactive  the pads from stdin: after each frame, the --watch line goes to stdout (flushed), and a line
 *               "BUTTONS [BUTTONS2]" is read for the next frame (a controller that plays, to record an input)
 */
#include "md_machine.h"
#include "md/machine.h"
#include "mdsound.h"
#if defined(GENESIS_TRANSLATED) || defined(GENESIS_READABLE)
#include "rt68000.h"
extern "C" const rt_entry *const rt_tables[];
extern "C" const int rt_table_count;
extern "C" const rt_ram_entry rt_ram_code[];
#endif
#ifdef GENESIS_Z80
extern "C" const ms_c_program z80_c_program;
#endif
#ifdef GENESIS_READABLE
extern "C" const md_code_entry game_code[];
extern "C" const size_t game_code_count;
extern "C" void game_entry(void);
extern "C" void game_prepare(void);
#endif

#include <algorithm>
#include <cinttypes>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

struct Count
{
	uint32_t first = 0;
	uint64_t count = 0;
};

uint32_t current_frame;
long frames_total;
FILE *hashes_file, *blocks_file;
long blocks_from = -1, blocks_to = -1;
const char *z80_program_path;       // --z80-program: the Z80's programs and what it ran of them
const char *trace_path, *jumps_path, *ram_code_path, *ram_path, *picture_frames, *picture_prefix;
long ram_frame = -1;
std::vector<uint32_t> watched;
bool interactive;
FILE *watch_file;
std::vector<long> blank_low, blank_high;

struct Press
{
	uint32_t frame;
	uint8_t pad1, pad2;
};
std::vector<Press> presses;
size_t next_press;

std::unordered_map<uint32_t, Count> executed;
std::map<std::pair<uint32_t, uint32_t>, Count> jumps;
std::map<std::pair<uint32_t, std::string>, Count> ram_code;
uint32_t pending_jump;                  // the address of the last instruction if it jumped through a register, + 1

uint16_t word_at(uint32_t address)
{
	return uint16_t(machine_peek8(address) << 8 | machine_peek8(address + 1));
}

// a JMP or JSR through a register: (An), (d16,An), (d8,An,Xn), (d8,PC,Xn)
bool computed_jump(uint16_t opcode)
{
	const int mode = (opcode >> 3) & 7;
	return ((opcode & 0xFFC0) == 0x4E80 || (opcode & 0xFFC0) == 0x4EC0)
		&& (mode == 2 || mode == 5 || mode == 6 || (opcode & 0x3F) == 0x3B);
}

void on_instruction(void *, uint32_t address)
{
	if (pending_jump)
	{
		// (an interrupt taken where the jump lands runs its handler first: that is no place the jump goes)
		bool handler = false;
		for (uint32_t vector = 24; vector < 32; vector++)
			handler = handler || address == ((uint32_t(word_at(4 * vector)) << 16 | word_at(4 * vector + 2)) & 0xFFFFFF);
		if (!handler)
		{
			Count &count = jumps[{ pending_jump - 1, address }];
			if (!count.count++)
				count.first = current_frame;
		}
		pending_jump = 0;
	}
	Count &count = executed[address];
	if (!count.count++)
		count.first = current_frame;
	if (ram_code_path && address >= 0xE00000)
	{
		std::string bytes;
		char text[4];
		for (int i = 0; i < 10; i++)
		{
			std::snprintf(text, sizeof text, "%02X", machine_peek8(address + uint32_t(i)));
			bytes += text;
		}
		Count &code = ram_code[{ address, bytes }];
		if (!code.count++)
			code.first = current_frame;
	}
	if (jumps_path && computed_jump(word_at(address)))
		pending_jump = address + 1;
}

void on_block(void *, uint32_t address)
{
	if (blocks_file && long(current_frame) >= blocks_from && long(current_frame) <= blocks_to)
		std::fprintf(blocks_file, "%u %06X %" PRIu64 "\n", current_frame, unsigned(address), machine_cycles());
}

uint8_t parse_pad(const char *text)
{
	uint8_t mask = 0;
	for (const char *c = text; *c && *c != '-'; c++)
		if (const char *at = std::strchr("UDLRBCAS", *c))
			mask |= uint8_t(1 << (at - "UDLRBCAS"));
	return mask;
}

void start_frame()
{
	static uint8_t pad1, pad2;
	if (interactive && current_frame > 0)
	{
		char line[128], first[64] = "-", second[64] = "-";
		if (!std::fgets(line, sizeof line, stdin))
			std::exit(0);
		std::sscanf(line, "%63s %63s", first, second);
		machine_set_buttons(1, parse_pad(first));
		machine_set_buttons(2, parse_pad(second));
		return;
	}
	while (next_press < presses.size() && presses[next_press].frame <= current_frame)
	{
		pad1 = presses[next_press].pad1;
		pad2 = presses[next_press].pad2;
		next_press++;
	}
	machine_set_buttons(1, pad1);
	machine_set_buttons(2, pad2);
}

void finish();

bool listed(const char *list, long frame)
{
	for (const char *at = list; *at;)
	{
		char *end;
		const long value = std::strtol(at, &end, 10);
		if (end == at)
			break;
		if (value == frame)
			return true;
		at = *end == ',' ? end + 1 : end;
	}
	return false;
}

void frame_done(void *)
{
	if (hashes_file)
	{
		uint64_t hashes[MACHINE_HASHES];
		machine_hashes(hashes, blank_low.data(), blank_high.data(), int(blank_low.size()));
		std::fprintf(hashes_file, "%u", current_frame);
		for (uint64_t hash : hashes)
			std::fprintf(hashes_file, " %016" PRIx64, hash);
		std::fputc('\n', hashes_file);
	}
	if (picture_frames && listed(picture_frames, long(current_frame)))
	{
		const std::string path = std::string(picture_prefix) + "_" + std::to_string(current_frame) + ".ppm";
		FILE *out = std::fopen(path.c_str(), "wb");
		if (out)
		{
			std::fprintf(out, "P6\n%d %d\n255\n", MACHINE_WIDTH, MACHINE_HEIGHT);
			const uint32_t *pixels = machine_picture();
			for (int i = 0; i < MACHINE_WIDTH * MACHINE_HEIGHT; i++)
			{
				std::fputc(int(pixels[i] >> 16 & 0xFF), out);
				std::fputc(int(pixels[i] >> 8 & 0xFF), out);
				std::fputc(int(pixels[i] & 0xFF), out);
			}
			std::fclose(out);
		}
	}
	if (watch_file || interactive)
	{
		FILE *out = interactive ? stdout : watch_file;
		std::fprintf(out, "%u", current_frame);
		const uint8_t *ram = machine_work_ram();
		for (uint32_t address : watched)
			std::fprintf(out, " %02X", ram[address & 0xFFFF]);
		std::fputc('\n', out);
		std::fflush(out);
	}
	if (long(current_frame) == ram_frame && ram_path)
	{
		FILE *out = std::fopen(ram_path, "wb");
		if (out)
		{
			std::fwrite(machine_work_ram(), 1, 0x10000, out);
			std::fclose(out);
		}
		// (and the VDP's memories beside it: PATH.vram, then CRAM and VSRAM)
		out = std::fopen((std::string(ram_path) + ".vram").c_str(), "wb");
		if (out)
		{
			std::fwrite(md_board.vdp.vram, 1, sizeof md_board.vdp.vram, out);
			std::fwrite(md_board.vdp.cram, 1, sizeof md_board.vdp.cram, out);
			std::fwrite(md_board.vdp.vsram, 1, sizeof md_board.vdp.vsram, out);
			std::fclose(out);
		}
		// (and the Z80's RAM: PATH.z80)
		out = std::fopen((std::string(ram_path) + ".z80").c_str(), "wb");
		if (out)
		{
			std::fwrite(md_board.z80_ram, 1, sizeof md_board.z80_ram, out);
			std::fclose(out);
		}
	}
	current_frame++;
	if (long(current_frame) >= frames_total)
	{
		finish();
		std::exit(0);
	}
	start_frame();
}

void stopped(void *, const char *why, uint32_t address)
{
	std::fprintf(stderr, "frame %u: %s at %06X\n", current_frame, why, unsigned(address));
	finish();
	std::exit(2);
}

bool read_input(const char *path)
{
	FILE *file = std::fopen(path, "r");
	if (!file)
		return false;
	const char *letters = "UDLRBCAS";
	char line[256];
	while (std::fgets(line, sizeof line, file))
	{
		if (char *hash = std::strchr(line, '#'))
			*hash = 0;
		unsigned frame;
		char pads[2][64] = { "-", "-" };
		if (std::sscanf(line, "%u %63s %63s", &frame, pads[0], pads[1]) < 2)
			continue;
		uint8_t masks[2] = { 0, 0 };
		for (int pad = 0; pad < 2; pad++)
			for (const char *c = pads[pad]; *c && *c != '-'; c++)
			{
				const char *at = std::strchr(letters, *c);
				if (!at)
				{
					std::fprintf(stderr, "%s: unknown button '%c'\n", path, *c);
					std::fclose(file);
					return false;
				}
				masks[pad] |= uint8_t(1 << (at - letters));
			}
		presses.push_back({ frame, masks[0], masks[1] });
	}
	std::fclose(file);
	return true;
}

void finish()
{
	uint32_t low_sp, high_sp;
	if (ms_z80_stack(&low_sp, &high_sp))
		std::fprintf(stderr, "z80 stack: lowest SP %04X, highest %04X\n", unsigned(low_sp), unsigned(high_sp));
	if (machine_lowest_stack() != 0xFFFFFFFFu)
		std::fprintf(stderr, "stack: lowest A7 %06X, from %06X\n", unsigned(machine_lowest_stack() & 0xFFFFFF),
			unsigned(machine_peek8(0) << 24 | machine_peek8(1) << 16 | machine_peek8(2) << 8 | machine_peek8(3)) & 0xFFFFFFu);
	if (hashes_file)
		std::fclose(hashes_file);
	if (blocks_file)
		std::fclose(blocks_file);
	if (watch_file)
		std::fclose(watch_file);
	if (trace_path)
	{
		std::vector<std::pair<uint32_t, Count>> list(executed.begin(), executed.end());
		std::sort(list.begin(), list.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
		FILE *out = std::fopen(trace_path, "w");
		for (const auto &[address, count] : list)
			std::fprintf(out, "%06X %u %" PRIu64 "\n", unsigned(address), count.first, count.count);
		std::fclose(out);
	}
	if (jumps_path)
	{
		FILE *out = std::fopen(jumps_path, "w");
		for (const auto &[pair, count] : jumps)
			std::fprintf(out, "%06X %06X %" PRIu64 "\n", unsigned(pair.first), unsigned(pair.second), count.count);
		std::fclose(out);
	}
	if (z80_program_path)
	{
		// PREFIX_N.bin: the Z80's RAM each time it started after a reset; PREFIX_ran.bin: the addresses it ran
		for (size_t number = 0; number < ms_z80_images(); number++)
		{
			const std::string path = std::string(z80_program_path) + "_" + std::to_string(number) + ".bin";
			FILE *out = std::fopen(path.c_str(), "wb");
			std::fwrite(ms_z80_image(number), 1, 0x2000, out);
			std::fclose(out);
		}
		const std::string path = std::string(z80_program_path) + "_ran.bin";
		FILE *out = std::fopen(path.c_str(), "wb");
		std::fwrite(ms_executed(), 1, 0x2000 / 8, out);
		std::fclose(out);
		std::fprintf(stderr, "z80: %zu programs in %s_N.bin\n", ms_z80_images(), z80_program_path);
	}
	if (ram_code_path)
	{
		FILE *out = std::fopen(ram_code_path, "w");
		for (const auto &[key, count] : ram_code)
			std::fprintf(out, "%06X %s %u %" PRIu64 "\n", unsigned(key.first), key.second.c_str(), count.first,
				count.count);
		std::fclose(out);
	}
}

std::vector<uint8_t> read_file(const char *path)
{
	std::vector<uint8_t> data;
	FILE *file = std::fopen(path, "rb");
	if (!file)
		return data;
	std::fseek(file, 0, SEEK_END);
	data.resize(size_t(std::ftell(file)));
	std::fseek(file, 0, SEEK_SET);
	if (std::fread(data.data(), 1, data.size(), file) != data.size())
		data.clear();
	std::fclose(file);
	return data;
}

} // namespace

int main(int argc, char **argv)
{
	if (argc < 3)
	{
		std::fprintf(stderr, "Usage: genref <rom> <frames> [--input FILE] [--hashes FILE] [--trace FILE] [--jumps FILE] "
			"[--ram-code FILE] [--leaders FILE] [--lazy] [--blocks FILE FROM TO] [--blank LOW HIGH] "
			"[--ram-at FRAME FILE] [--picture FRAMES PREFIX]\n");
		return 1;
	}
	const char *input_path = nullptr, *hashes_path = nullptr, *leaders_path = nullptr;
	bool lazy = false, translated = false, readable = false;
	for (int i = 3; i < argc; i++)
	{
		const std::string argument = argv[i];
		if (argument == "--input" && i + 1 < argc)
			input_path = argv[++i];
		else if (argument == "--hashes" && i + 1 < argc)
			hashes_path = argv[++i];
		else if (argument == "--trace" && i + 1 < argc)
			trace_path = argv[++i];
		else if (argument == "--jumps" && i + 1 < argc)
			jumps_path = argv[++i];
		else if (argument == "--z80-timing" && i + 1 < argc)
		{
			if (!ms_use_timing(argv[++i]))
			{
				std::fprintf(stderr, "%s: no timing model in it\n", argv[i]);
				return 1;
			}
		}
		else if (argument == "--z80-blank" && i + 2 < argc)
		{
			const uint32_t low = uint32_t(std::strtoul(argv[i + 1], nullptr, 16));
			ms_z80_blank(low, uint32_t(std::strtoul(argv[i + 2], nullptr, 16)));
			i += 2;
		}
		else if (argument == "--z80-program" && i + 1 < argc)
			z80_program_path = argv[++i];
		else if (argument == "--ram-code" && i + 1 < argc)
			ram_code_path = argv[++i];
		else if (argument == "--leaders" && i + 1 < argc)
			leaders_path = argv[++i];
		else if (argument == "--lazy")
			lazy = true;
		else if (argument == "--readable")
		{
#ifdef GENESIS_READABLE
			lazy = readable = true;
#else
			std::fprintf(stderr, "--readable needs a genref built with the game's C\n");
			return 1;
#endif
		}
		else if (argument == "--translated")
		{
#ifdef GENESIS_TRANSLATED
			lazy = translated = true;
#else
			std::fprintf(stderr, "--translated needs a genref built with the translated code\n");
			return 1;
#endif
		}
		else if (argument == "--blocks" && i + 3 < argc)
		{
			blocks_file = std::fopen(argv[++i], "w");
			blocks_from = std::strtol(argv[++i], nullptr, 0);
			blocks_to = std::strtol(argv[++i], nullptr, 0);
		}
		else if (argument == "--blank" && i + 2 < argc)
		{
			const long low = std::strtol(argv[++i], nullptr, 16), high = std::strtol(argv[++i], nullptr, 16);
			if (low < 0 || high > 0xFFFF || low > high)
			{
				std::fprintf(stderr, "--blank takes offsets of work RAM, 0 to FFFF\n");
				return 1;
			}
			blank_low.push_back(low);
			blank_high.push_back(high);
		}
		else if (argument == "--ram-at" && i + 2 < argc)
		{
			ram_frame = std::strtol(argv[++i], nullptr, 0);
			ram_path = argv[++i];
		}
		else if (argument == "--watch" && i + 2 < argc)
		{
			for (const char *at = argv[++i]; *at;)
			{
				char *end;
				watched.push_back(uint32_t(std::strtoul(at, &end, 16)));
				if (end == at)
					break;
				at = *end == ',' ? end + 1 : end;
			}
			watch_file = std::fopen(argv[++i], "w");
		}
		else if (argument == "--interactive")
			interactive = true;
		else if (argument == "--picture" && i + 2 < argc)
		{
			picture_frames = argv[++i];
			picture_prefix = argv[++i];
		}
		else
		{
			std::fprintf(stderr, "Unknown argument: %s\n", argv[i]);
			return 1;
		}
	}
#ifdef GENESIS_Z80
	ms_use_c(&z80_c_program, 1);
#endif
	const std::vector<uint8_t> rom = read_file(argv[1]);
	if (rom.empty())
	{
		std::fprintf(stderr, "Cannot read %s\n", argv[1]);
		return 1;
	}
	frames_total = std::strtol(argv[2], nullptr, 0);
	if (input_path && !read_input(input_path))
	{
		std::fprintf(stderr, "Cannot read %s\n", input_path);
		return 1;
	}
	if (!machine_load(rom.data(), rom.size()))
	{
		std::fprintf(stderr, "Not a cartridge the board takes: %s\n", argv[1]);
		return 1;
	}
	if (leaders_path && !machine_load_leaders(leaders_path))
	{
		std::fprintf(stderr, "Cannot read %s\n", leaders_path);
		return 1;
	}
	if ((leaders_path || blocks_file) && !lazy)
	{
		std::fprintf(stderr, "--leaders and --blocks go with --lazy\n");
		return 1;
	}
	hashes_file = hashes_path ? std::fopen(hashes_path, "w") : nullptr;
	const bool tracing = trace_path || jumps_path || ram_code_path;
	const MachineHost host = { frame_done, blocks_file ? on_block : nullptr, stopped,
		tracing ? on_instruction : nullptr, nullptr };
	machine_set_host(&host);
	if (frames_total <= 0)
	{
		finish();
		return 0;
	}
	start_frame();
#ifdef GENESIS_TRANSLATED
	if (translated)
	{
		machine_ram_code(rt_ram_code);
		machine_run_translated(rt_tables, rt_table_count);
	}
#endif
#ifdef GENESIS_READABLE
	if (readable)
	{
		machine_ram_code(rt_ram_code);
		machine_run_readable(game_code, game_code_count, game_entry, game_prepare, rt_tables, rt_table_count);
	}
#endif
	(void)translated;
	(void)readable;
	if (lazy)
		machine_run_lazy();
	else
		machine_run_accurate();
}
