"""
Name:        decompile_genesis.py
Description: decompiles a Mega Drive game's 68000 code into readable C, one C function per original function,
             through the 68000's writer (m68000/decompile.py) and the decompiler every CPU goes through (decompiler/)

Usage: python3 tools/core/genesis/decompile_genesis.py ROM (--check | --out DIR) [--leaders FILE] [--jumps FILE]

  --check    build every function's IR and run the stack pass, reporting what does not go through, writing nothing
  --out      write the C into DIR (game.h, ram.h, table.c and the functions' files)
  --leaders  writes where the blocks of the lazy model start (as translate_68000.py's leaders.txt), the timing the C
             keeps: the reference runs with them (genref --lazy --leaders)
  --jumps    a reference run's indirect jumps (genref --jumps), whose targets join the discovery's: for a jump the
             code before it does not say enough about (the rest is the ROM's alone; the run says how many)
  --untimed  writes the clean view, for reading: the same C without the timing (md_block, cycles), which runs but is
             not the reference's to the cycle; the timed C is the program, the one checked frame by frame
  --profile  prints where the time went (the functions a sampling thread found the run in most)

The code is what the code discovery finds from the ROM alone (m68000/discover.py): no symbols, no profile of the
game. A function starts at each vector's handler, at each call's target and at each place a jump through a
register or memory goes (each a function of its own, the jump a switch of tail calls); code two functions run into
is a function of its own where the ways meet (recompile.py's split). The names the C gives the console's registers
are the Mega Drive's (HARDWARE below), which the writer reads as symbols.txt's io lines; the game has none of its
own.
"""
import os
import sys
import types
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parents[1]
sys.path.insert(0, str(CORE))

# the Mega Drive's registers, by name (the writer's io lines): VDP, I/O, Z80 bus, TMSS
HARDWARE = (
    (0xC00000, "VDP_DATA", "u16"), (0xC00002, "VDP_DATA_MIRROR", "u16"),
    (0xC00004, "VDP_CONTROL", "u16"), (0xC00006, "VDP_CONTROL_MIRROR", "u16"),
    (0xC00008, "VDP_HV_COUNTER", "u16"), (0xC00011, "PSG_PORT", "u8"),
    (0xA10001, "IO_VERSION", "u8"), (0xA10003, "IO_DATA_1", "u8"), (0xA10005, "IO_DATA_2", "u8"),
    (0xA10007, "IO_DATA_EXT", "u8"), (0xA10009, "IO_CONTROL_1", "u8"), (0xA1000B, "IO_CONTROL_2", "u8"),
    (0xA1000D, "IO_CONTROL_EXT", "u8"),
    (0xA11100, "Z80_BUS_REQUEST", "u16"), (0xA11200, "Z80_RESET", "u16"), (0xA14000, "TMSS_SEGA", "u32"),
    (0xA04000, "YM2612_ADDRESS_1", "u8"), (0xA04001, "YM2612_DATA_1", "u8"),
    (0xA04002, "YM2612_ADDRESS_2", "u8"), (0xA04003, "YM2612_DATA_2", "u8"),
)
WORK_RAM = (0xFF0000, 0x1000000)


def make_profile(rom_size):
    """The shared drivers read a game's profile (an arcade game's tools/game_profile.py); a Mega Drive game has
    nothing of its own for them: this one says what the console is"""
    profile = types.ModuleType("game_profile")
    profile.ROOT = ROOT
    profile.GUARD = "GENESIS"
    profile.GAME = "genesis"
    profile.CPU = "68000"
    profile.BINARY = "program"
    profile.ROM_SET_TITLE = "Mega Drive"
    profile.CODE_START = 0x200
    profile.WORK_RAM_AREA = WORK_RAM
    profile.PROGRAM_AREA = (0, rom_size)
    profile.STACK_ARGUMENTS = True      # (the lift reaches the stack through temporaries: decompiler/stack.py)
    profile.EFFECT_READ_AREAS = ((0xA00000, 0xA20000), (0xC00000, 0xC00020))    # (the Z80's side, I/O, the VDP)
    # (the 68000's registers as globals the routines share, as the assembly does: no register passed through a pointer;
    # m68000/decompile.py. GENESIS_GLOBAL_REGISTERS=0 gives the parameters and results instead)
    profile.GLOBAL_REGISTERS = os.environ.get("GENESIS_GLOBAL_REGISTERS", "1") != "0"
    # (an address of the program the C uses as a value with no name, a label of its own: rom_0500D2_ADDRESS)
    profile.NAME_ROM_ADDRESSES = True
    # (LINK A6's frames, the C compilers' (Rock n' Roll Racing, Sonic Spinball), followed as the stack's slots, A6
    # the frame register; off, a LINK stops the function: GENESIS_LINK_FRAMES=0)
    profile.LINK_FRAMES = os.environ.get("GENESIS_LINK_FRAMES", "1") != "0"

    def canonical(address):
        address &= 0xFFFFFF
        return address if address < rom_size else None
    profile.rom = types.SimpleNamespace(PROGRAM_AREAS=(), PROGRAM_SIZE=rom_size, canonical_address=canonical)
    sys.modules["game_profile"] = profile
    return profile


def symbols_text():
    """The console's registers as symbols.txt io lines"""
    return "".join(f"{address:06X} io {name} {kind}\n" for address, name, kind in HARDWARE)


def sample(interval=0.02):
    """A thread that samples the main thread's stack every 'interval' seconds: report() prints the functions it was
    found in most (each counted once per sample)"""
    import collections
    import threading
    counts = collections.Counter()
    main_id = threading.main_thread().ident
    stop = threading.Event()

    def run():
        while not stop.wait(interval):
            frame = sys._current_frames().get(main_id)
            seen = set()
            while frame is not None:
                code = frame.f_code
                seen.add(f"{code.co_filename.rpartition('/')[2]}:{code.co_name}")
                frame = frame.f_back
            if seen:
                counts.update(seen)
                counts["(samples)"] += 1
    threading.Thread(target=run, daemon=True).start()

    def report():
        stop.set()
        total = counts["(samples)"] or 1
        for name, count in counts.most_common(40):
            print(f"  {100 * count / total:5.1f}%  {name}")
    return report


class Stamped:
    """stdout with the time since the start before each line"""

    def __init__(self, out):
        import time
        self.out, self.start, self.time, self.fresh = out, time.time(), time.time, True

    def write(self, text):
        for piece in text.splitlines(keepends=True):
            if self.fresh:
                self.out.write(f"[{self.time() - self.start:7.1f}s] ")
            self.out.write(piece)
            self.fresh = piece.endswith("\n")
        self.out.flush()

    def flush(self):
        self.out.flush()


def main(arguments):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("rom", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--leaders", type=Path)
    parser.add_argument("--jumps", type=Path, help="a reference run's indirect jumps (genref --jumps): their targets "
                        "are added to what the discovery resolves, for the jumps it cannot")
    parser.add_argument("--profile", action="store_true", help="where the time goes (a sampling thread)")
    parser.add_argument("--untimed", action="store_true",
                        help="the clean view, for reading: the C without the lazy model's timing")
    parser.add_argument("--carried", action="store_true",
                        help="what registers carry from one routine to a later one that no call links to it is in "
                        "globals (decompiler/carried.py); taken by itself when an interrupt's handler reads a register "
                        "its interrupted code left (Gunstar Heroes' A6)")
    parser.add_argument("--core-handlers", default="",
                        help="interrupts' handlers (hex, comma-separated) that have no C: the runtime runs them on the "
                        "translated instructions, with the exception's frame in memory; taken by itself when a handler "
                        "reads its frame (Sonic 3's vertical blank: where the interrupted code was, to move it on)")
    parser.add_argument("--core-functions", default="",
                        help="functions (hex, comma-separated) the writer could not write in an earlier run: they, and "
                        "the callers they return past, run on the translated instructions; taken by itself")
    parser.add_argument("--frame-lenders", default="",
                        help="of --core-functions, those the writer could not write only because they hand their LINK "
                        "frame to a callee that reads it: they return as any function does, and their callers stay C; "
                        "taken by itself")
    parser.add_argument("--carried-registers", default="",
                        help="with --carried: only these registers (numbers, comma-separated: 0-7 D0-D7, 8-14 A0-A6), "
                        "those an interrupt's handler reads memory through (Rock n' Roll Racing's A4); all by default")
    options = parser.parse_args(arguments)
    options.core_functions = {int(text, 16) for text in options.core_functions.split(",") if text}
    options.core_handlers = {int(text, 16) for text in options.core_handlers.split(",") if text}
    options.frame_lenders = {int(text, 16) for text in options.frame_lenders.split(",") if text}
    sys.stdout = Stamped(sys.stdout)
    if options.profile:
        import atexit
        atexit.register(sample())
    rom = options.rom.read_bytes()
    profile = make_profile(len(rom))
    profile.CARRIED_REGISTERS = options.carried
    profile.CARRIED_ONLY = [int(text) for text in options.carried_registers.split(",") if text] or None
    options.symbols_text = symbols_text()
    import genesis_program          # (after the profile: the 68000's writer reads it when it loads)
    try:
        return genesis_program.run(rom, options)
    except SystemExit as stop:
        import re
        reason = str(stop.code)
        unwritten = re.match(r"\d+ functions could not be written: ([0-9A-F ]+?)(?:; frames: ([0-9A-F ]+))?$", reason)
        if unwritten:
            # (functions the writer cannot say, that the build did not see: again, with them on the translated
            # instructions, and the callers they return past; those that only lend their frame return as any
            # function does, and their callers stay C)
            entries = sorted(options.core_functions | {int(text, 16) for text in unwritten.group(1).split()})
            lending = sorted(options.frame_lenders | {int(text, 16) for text in (unwritten.group(2) or "").split()})
            print(f"{reason}: again, with them on the translated instructions (--core-functions)", flush=True)
            import subprocess
            rest = [argument for argument in arguments
                    if not argument.startswith("--core-functions") and not argument.startswith("--frame-lenders")]
            return subprocess.run([sys.executable, "-u", str(Path(__file__).resolve()), *rest,
                                   "--core-functions=" + ",".join(f"{e:06X}" for e in entries)]
                                  + (["--frame-lenders=" + ",".join(f"{e:06X}" for e in lending)] if lending else [])
                                  ).returncode
        frame = re.match(r"the handler at ([0-9A-F]{6}) takes parameters \(takes \[[^]]*'arg_", reason)
        if frame:
            # (a handler that reads its exception's frame, which the C has nowhere: again, with it on the
            # translated instructions)
            handlers = sorted(options.core_handlers | {int(frame.group(1), 16)})
            print(f"{reason}: again, with it on the translated instructions (--core-handlers)", flush=True)
            import subprocess
            rest = [argument for argument in arguments if not argument.startswith("--core-handlers")]
            return subprocess.run([sys.executable, "-u", str(Path(__file__).resolve()), *rest,
                                   "--core-handlers=" + ",".join(f"{h:06X}" for h in handlers)]).returncode
        if options.carried or "takes parameters" not in reason:
            raise
    # (a handler that reads what the interrupted code left in a register: again, with what the registers carry in
    # globals, in a process of its own, as the first run changed the shared modules' settings)
    print(f"{reason}: again, with what the registers carry in globals (--carried)", flush=True)
    import subprocess
    registers = re.search(r"reads registers \[([0-9, ]+)\]", reason)
    only = ["--carried-registers=" + registers.group(1).replace(" ", "")] if registers else []
    return subprocess.run([sys.executable, "-u", str(Path(__file__).resolve()), *arguments, "--carried",
                           *only]).returncode


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main(sys.argv[1:]))
