# genesis2c

Mega Drive (Genesis) games turned into C that a person can read and that does exactly what the game does, checked
frame by frame against a reference emulator. The tools find the program from the ROM alone, write it as C, and
compare that C with the reference on every frame of a recorded or scripted input. No game's code or data is part of
this repository. Bring your own dumps (`rom/`, ignored by git), and everything the tools write goes under `build/`
(ignored too).

The decompiler core, the stack and data-flow passes and the C writer, comes from the same project's arcade and SNES
work (`tools/core/decompiler`, `tools/core/z80`, the IR in `tools/core/v60`); only the parts the Mega Drive's tools
use are kept here. What is the Mega Drive's own is in `tools/core/genesis`, `tools/core/m68000` and
`tools/console/megadrive`.

## What it gives

For each game, three programs that run the same frames:

| | what runs the 68000 | what runs the Z80 |
|---|---|---|
| `genref` (the reference) | MAME's 68000, cycle by cycle (`--lazy`: the C's timing model) | MAME's Z80 (`--z80-timing`: the C's timing model) |
| `genref_translated` | one C function per instruction (`translate_68000.py`) | the reference's |
| `genref_readable` | the readable C (`decompile_genesis.py`), the Z80's C too with `-DGENESIS_Z80` | its C (`decompile_z80.py`) |

Each frame's hashes (work RAM, VRAM, CRAM, VSRAM, the picture, the sound's samples, the Z80's RAM) must be equal to
the reference's. The stacks are left out, since the C keeps its stack in variables.

The readable C has no gotos, names the registers it keeps (`d0`, `a1`), the RAM's variables, the ROM's tables,
and the interrupt handlers' saved registers. It splits a call through a table into a `switch`. Arrays of
structures the game's loops walk (its objects) are found from the code, so that `mem_read16(a0 + 0x12)` reads as
`OBJECT_D000(a0)->unk_12`. A routine that drops its own return address and goes on elsewhere in its caller hands
back where (`resume_at`), and the caller branches there. A jump it cannot
follow, or a call it cannot make, stops the program and says where (`invalid_jump`, `invalid_call`, `lost_stack`).
None of these runs on the checked inputs.

## Where the games stand

On 6000 frames of an input for each game (a scripted or recorded pad 1, not included here), every frame's hashes are equal to the reference's, and
every function of the readable C is C (none runs translated):

| game | readable C | functions | Z80 as C | from the ROM alone |
|---|---|---|---|---|
| Sonic the Hedgehog | equal | 1,385 | equal (the DAC driver) | yes |
| Sonic the Hedgehog 2 | equal | 2,973 | no: a routine pops its return address into DE | 1 jump target from a run |
| Sonic 3 & Knuckles (lock-on) | equal | 1,923 | not yet tried | 269 jump targets from a run (the object loop's), its 2 RAM jumps |
| Sonic Spinball | equal | 463 | no: a jump into an instruction | 7 jump targets from a run |
| Streets of Rage 2 | equal | 396 | not yet tried | 47 jump targets from a run (nested offset tables) |
| Rocket Knight Adventures | equal | 3,795 | equal | 2 jump targets and 2 RAM routines from a run |
| Rock n' Roll Racing | equal | 833 | not yet tried | its RAM code from a run |
| Gunstar Heroes | equal | 5,218 | no: its driver starts with `jp (hl)` | its RAM code and 12 jump targets from a run |
| Michael Jackson's Moonwalker | equal | 1,048 | not yet tried | 112 jump targets from a run |
| The Lion King | equal | 367 | not yet tried | 35 jump targets from a run |
| Golden Axe | equal | 842 | equal | its RAM code and 2 jump targets from a run |

The one-instruction-per-function translation (`genref_translated`) is equal on the first nine too (not yet checked on The Lion King or Golden Axe).

Games written in assembly keep their stack in C variables. A game a C compiler wrote (frames with LINK/UNLK, as
Spinball's), or one whose routines rewrite an interrupt's return frame (Sonic 3 & Knuckles), keeps its stack in
work RAM as the 68000 does. A routine that an interrupt stops and later resumes elsewhere runs as a coroutine on its
own stack. Each check covers one recorded or scripted play session: code the input never reaches is decompiled the
same way but not checked.

## Native ports

`tools/port/` turns a game's readable C into a native program with SDL3: window, sound, keyboard and gamepads. It builds the C on the same board the frame check uses, and its `--hashes` option checks the port itself against the reference. A game adds a `game.c` and a `CMakeLists.txt` (`tools/port/README.md` shows both); `tools/port/export_repo.py` copies a built port into a self-contained repository. Moonwalker's and Sonic 1's ports are equal to the reference on 6000 frames. See `tools/port/README.md`.

## Running it

An input file is pad 1, one line per change: `FRAME BUTTONS`, the buttons held from that frame on
(`U D L R A B C S`, `-` for none).

    cmake -S tools/core/genesis -B build/genesis -G Ninja -DCMAKE_BUILD_TYPE=Release
    cmake --build build/genesis

    # the reference, on a scripted input: its hashes, and what a run tells (jumps, code in RAM, the Z80's programs)
    build/bin/genref rom/GAME.md 6000 --input INPUT.txt --lazy --hashes build/GAME/hashes.txt \
        --jumps build/GAME/jumps.txt --ram-code build/GAME/ram_code.txt --z80-program build/z80/GAME

    # one function per instruction, then the readable C (--jumps and --ram-code only where the ROM alone is not enough)
    python3 tools/core/genesis/translate_68000.py rom/GAME.md build/GAME/translated
    python3 tools/core/genesis/decompile_genesis.py rom/GAME.md --out build/GAME/src --leaders build/GAME/leaders.txt

    # the Z80's program (image 0 is Sega's start-up code, which stays on the emulated Z80)
    python3 tools/core/genesis/decompile_z80.py build/z80/GAME_1.bin --out build/z80/GAME_1 \
        --timing build/z80/GAME_1_timing.txt

    # the frame checks: the Z80's C alone, then the whole game as C
    python3 tools/core/genesis/check_z80.py rom/GAME.md --c build/z80/GAME_1 --timing build/z80/GAME_1_timing.txt \
        --input INPUT.txt
    python3 tools/core/genesis/check_c.py rom/GAME.md --c build/GAME/src --translated build/GAME/translated \
        --input INPUT.txt --leaders build/GAME/leaders.txt \
        --z80-c build/z80/GAME_1 --z80-timing build/z80/GAME_1_timing.txt

## Regression tests

`tests/genesis/` holds small programs of the tests' own, each with one way of writing 68000 code a game has shown
the tools (tables of jumps, routines that return past their callers, code run from the RAM, a C compiler's
frames, an interrupt that stops a job for a later call to go on with), run through the reference, the decompiler
and the frame check in seconds each:

    python3 tests/genesis/run.py --keep-going

See `tests/genesis/README.md`.

## Where the C is

`decompile_genesis.py --out build/GAME/src` writes the game's C once, as one reads it, with its timing kept beside
it:

- `NAME.c`, the readable source. The C that runs as the game keeps the reference's time: about a third of its lines
  are `md_block(address)` (the board catches up, an interrupt may be taken) and `cycles(n)` (the instructions'
  time). The readable source has those lines taken out, and what their absence leaves tidied away
  (`tools/core/genesis/reading.py`): empty branches go; temporaries only the timing read go; a temporary read once,
  on the next line, is replaced by the variable or field it copies (when the types agree); the 68000's `(An)+` reads
  and `dbf` counters are written on the variable itself; `v = v + k` becomes `v += k`.
- `NAME.timing`, its sidecar: for each function, the hash of its readable text and the edits that put the timing
  back.

Every build merges the two: `check_c.py`, `check_z80.py` and the ports (`tools/port/port.cmake`) compile the merged
C, which is the C the frame check vouches for, byte for byte. The decompiler merges each file back as it writes it
and stops if that does not give the C it wrote. A function edited since its sidecar was made stops the merge with
its name, rather than build C whose time is no longer the original's. `python3 tools/core/genesis/reading.py merge
build/GAME/src OUT` writes the merged C into OUT. `decompile_z80.py` writes the Z80's C the same way.

The C is a tree, each function in the folder of what it does (`tools/core/genesis/domains.py`), decided by the
hardware it touches, the same way for any game:

    input/      the pads' I/O ports
    graphics/   the VDP's ports, and the work RAM its DMA sends to VRAM, CRAM and VSRAM
    sound/      the Z80's side and its bus, the PSG
    system/     the reset, the interrupts' handlers, the board's other registers
    game/       the game's own state in work RAM
    game.h, ram.h, table.c

A function that touches no hardware and no memory goes where all it calls is, else where all its callers are.
`build/GAME/src_domains.txt` says why each function went where it did.

Sonic 1's C is 71,000 lines with its timing, 46,000 as one reads it.

## Third-party code

See THIRD_PARTY.md: MAME's 68000 and Z80 cores and ymfm (BSD-3-Clause) for the reference, and console-decomp's
board model. GPL emulators were only read, never copied.
