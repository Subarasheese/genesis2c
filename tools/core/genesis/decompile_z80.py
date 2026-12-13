"""
Name:        decompile_z80.py
Description: writes a Mega Drive game's Z80 program as C: the program the 68000 puts in the Z80's RAM, through the
             Z80's decompiler (decompile_sound.py, z80/), checked frame by frame against the reference's lazy Z80

Usage: python3 tools/core/genesis/decompile_z80.py IMAGE --out DIR --timing FILE [--name PREFIX] [--check]

IMAGE is the Z80's RAM where the Z80 started to run after a reset (genref --z80-program PREFIX writes PREFIX_N.bin,
one for each program the 68000 put there): the program is found from it alone, from the reset (0000) and, when
it turns interrupts on (EI), the interrupt's handler (0038, interrupt mode 1); a jump through a register goes where
what the registers hold says, a table of code addresses as far as its entries read as code. The Z80's map is the
Mega Drive's: its RAM at 0000-1FFF (program and variables), the YM2612 at 4000-4003, the bank register at 6000, the
PSG at 7F11, the 68000's bus through the bank's window at 8000-FFFF.

--timing writes the blocks of the timing model (decompile_sound.write_timing: every block's cycles, where its
condition's longer way adds more, the block moves), which the reference keeps the Z80's time by (genref
--z80-timing) and the runtime (genesis/runtime/z80) by the C's own z80_block. --name gives the functions' prefix
(z80_ by default: z80_0038), for a game whose Z80 runs more than one program.

Nothing written here may be committed: it is the game's code.
"""
import sys
import types
from pathlib import Path

GENESIS = Path(__file__).resolve().parent
CORE = GENESIS.parent
ROOT = CORE.parents[1]
sys.path.insert(0, str(CORE))

HARDWARE = [
    (0x4000, 0x4004, "YM2612"),             # the FM chip: address and data, both parts
    (0x6000, 0x6100, "BANK_REGISTER"),      # the bank's address, a bit a write
    (0x7F00, 0x7F20, "VDP"),                # the VDP's ports (the PSG at 7F11)
    (0x8000, 0x10000, "BANK_WINDOW"),       # 32 KB of the 68000's bus
]


def make_profile(image_path, out, entries):
    profile = types.ModuleType("game_profile")
    profile.ROOT = ROOT
    profile.GAME = image_path.stem
    profile.GUARD = "GENESIS_Z80"
    profile.CPU = "z80"
    profile.ROM_SET_TITLE = image_path.stem
    profile.SOUND_ENTRIES = entries
    profile.SOUND_CODE_END = 0x2000
    profile.SOUND_FOLLOW_VALUES = True
    profile.SOUND_INFER_TABLES = True
    profile.SOUND_RAM_AREA = (0x0000, 0x2000)   # the program and its variables, one RAM the 68000 writes too
    profile.SOUND_ROM_AREA = (0x0000, 0x0000)
    profile.SOUND_HARDWARE = HARDWARE
    profile.SOUND_NOTES = {
        "variables": ["/* the program's variables in the Z80's RAM */"],
        "scoped": ["/* the Z80's RAM as one family of functions uses it */"],
        "tables": ["/* the program's data the code reads, in the Z80's RAM */"],
        "hardware": ["/* the Z80's devices: the YM2612, the bank register, the PSG, the 68000's bus */"],
    }
    profile.SOUND_KEEP_HARDWARE_READS = True    # (the YM2612's status: its busy flag and its timers' flags)
    # (what the arcade tools decompile_sound.py imports read of the main program's ROM: none here)
    profile.rom = types.SimpleNamespace(PROGRAM_AREAS=((0, 0x2000),), canonical_address=lambda address: address,
                                        PROGRAM_SIZE=0x2000)
    return profile


def program(image, profile):
    """The program found from the reset, and from the interrupt's handler too when it turns interrupts on (EI)
    anywhere: what the Z80 would run at 0038 in interrupt mode 1"""
    from z80 import analysis
    profile.SOUND_ENTRIES = {0x0000: "func"}
    found = analysis.Program(image, {})
    if any(instruction.mnemonic == "ei" for instruction in found.analysis.instructions.values()):
        profile.SOUND_ENTRIES = {0x0000: "func", 0x0038: "func"}
        found = analysis.Program(image, {})
    return found


def main(arguments):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--timing", type=Path)
    parser.add_argument("--name", default="z80")
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args(arguments)
    image = options.image.read_bytes()[:0x2000]
    image = image + bytes(0x10000 - len(image))
    profile = make_profile(options.image, options.out, {0x0000: "func"})
    sys.modules["game_profile"] = profile
    import decompile_sound
    symbols = options.out / f"{options.name}_symbols.txt" if options.out else Path("/dev/null")
    if options.out:
        options.out.mkdir(parents=True, exist_ok=True)
        symbols.write_text("# (none: the program is found from its image alone)\n", encoding="ascii")
    decompile_sound.SYMBOLS = symbols
    decompile_sound.REPORTS = options.out or Path(".")
    found = program(image, profile)
    decompile_sound.load_program = lambda: found
    decompile_sound.INTERRUPT_HANDLER = 0x0038 if 0x0038 in found.entries else None
    decompile_sound.configure()
    if options.check:
        return decompile_sound.check(found)
    ranges = code_ranges(found, image)
    if options.timing:
        options.timing.parent.mkdir(parents=True, exist_ok=True)
        decompile_sound.write_timing(found, options.timing)
        with open(options.timing, "a", encoding="ascii") as out:
            out.write("# the program's code bytes, by which the RAM is recognised where the Z80 starts\n")
            for address, data in ranges:
                out.write(f"code {address:04X} {data.hex().upper()}\n")
    done = decompile_sound.write_c(found, options.out)
    write_program(found, ranges, options.out / "z80_program.c")
    # (the C as one reads it, its timing in a sidecar beside each file, which the builds merge back: reading.py)
    import reading
    reading.split_directory(options.out)
    return done


def code_ranges(found, image):
    """The program's instructions' bytes, in runs: [(address, bytes)]"""
    ranges = []
    for address in sorted(found.analysis.instructions):
        length = found.analysis.instructions[address].length
        if ranges and ranges[-1][0] + ranges[-1][1] == address:
            ranges[-1][1] += length
        else:
            ranges.append([address, length])
    return [(address, image[address:address + length]) for address, length in ranges]


def write_program(found, ranges, path):
    """z80_program.c: the program as the runtime knows it (ms_c_program): its code bytes and its entry points"""
    lines = ["/* the Z80's program as the runtime knows it (genesis/decompile_z80.py): its code bytes, by which the",
             "   board's RAM is recognised where the Z80 starts after a reset, and its entry points */",
             '#include "sound.h"', ""]
    for number, (address, data) in enumerate(ranges):
        values = ", ".join(f"0x{byte:02X}" for byte in data)
        lines.append(f"static const uint8_t code_{number}[] = {{ {values} }};")
    lines.append("static const ms_code_range code[] = {")
    lines += [f"\t{{ 0x{address:04X}u, {len(data)}u, code_{number} }}," for number, (address, data) in enumerate(ranges)]
    lines.append("};")
    irq = found.names[0x0038] if 0x0038 in found.entries else "0"
    lines.append(f"const ms_c_program z80_c_program = {{ code, {len(ranges)}u, {found.names[0x0000]}, {irq} }};")
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
