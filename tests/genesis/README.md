# Regression tests of the Mega Drive tools

Each case is a small program of its own (`cases/NAME.s`), written for these tests, with one way of writing 68000
code that a game has shown the tools: a jump through a table, a routine that returns past its caller, code copied
to the work RAM, a C compiler's frames, a job an interrupt stops and a later call goes on with. No game's code or
data is here. A case runs through the whole of the tools as a game does (the reference, the translated
instructions, the readable C, the frame check), in seconds, so a change to the tools can be checked without
running the games themselves for hours.

    cmake -S tools/core/genesis -B build/genesis -G Ninja -DCMAKE_BUILD_TYPE=Release
    cmake --build build/genesis
    python3 tests/genesis/run.py                  # every case, stopping at the first that fails
    python3 tests/genesis/run.py --keep-going     # every case
    python3 tests/genesis/run.py NAME...          # some of them
    python3 tests/genesis/run.py --list           # the cases and what each reproduces

The first case builds the frame check's board and 68000 core (a minute); the others reuse that build and take a
few seconds each. What a case leaves is under `build/tests/NAME` (its cartridge, the reference's jumps, the
decompiler's log, the C).

## How a case is checked

`run.py` assembles `skeleton.s` and the case (`asm68k.py`, an assembler of its own that reads each instruction it
writes back with the project's disassembler), then:

1. the reference runs it (`genref --lazy`), saying where its jumps through registers went and what it ran from the
   work RAM;
2. `translate_68000.py` and `decompile_genesis.py` write its translated instructions and its readable C;
3. the decompiler's log and the C are matched against what the case expects (no problems, a `switch`, no stray
   register, the C stopping where it must);
4. `check_c.py` runs the C against the reference: every frame's hashes must be equal.

The decompiler checks one thing of its own on every case: a note of the typing (which structure's field an access
is) goes by the id of a node, so the node must be kept for good. A note on a node nobody kept would be lent, once
Python put a new node where it was, to that node: a field read at another offset, in some runs and not others. The
decompiler stops on such a note, so a case that copies nodes (`loop_entered_twice_over_objects`, the ways a
function's exits are joined) fails every time rather than now and then.

The skeleton sets the VDP up and enables the vertical interrupt, then calls the case's `case_frame` once a frame
from a loop that waits for the vertical blank; the vertical blank calls `case_vblank` and writes the case's
checksum (`STATE`) to the background's colour, so the picture follows the case's state as the work RAM does.

## Writing a case

A case defines `case_init`, `case_frame` and `case_vblank`, keeps its state in the work RAM (`STATE`, `WORK` on),
and says what it needs in comment lines:

    ; quirk: what it reproduces (lines of their own run on)
    ; frames: 120                 frames to check (240 by default)
    ; input: 0 -, 300 S           pad 1, as genref --input reads it
    ; jumps: run                  the decompiler takes the reference run's jumps and RAM code (--jumps), as a
                                  game does whose ROM alone is not enough
    ; expect-log: REGEX           a line of the decompiler's log must match (as many as wanted)
    ; forbid-log: REGEX           no line may
    ; expect-c: REGEX             the readable C must match somewhere
    ; forbid-c: REGEX             it must not
    ; vector N = VALUE            the vector table's entry N
    ; z80: run                    the case runs a Z80 program of its own, which decompile_z80.py writes as C and
                                  check_z80.py checks against the reference

A `z80_` case puts its Z80 program between the labels `z80_program` and `z80_end`, and its `case_init` copies it into
the Z80's RAM and starts the Z80 with the skeleton's `load_z80` (A0 the start, A1 the end). Write the program as
`dc.b` lines, each with its address and instruction in a comment (`dc.b $E5 ; 0019  push hl`): the runner checks that
the Z80 disassembler reads each line as its comment says.

A program with four LINKs or more is taken for one a C compiler wrote (its stack kept in memory): the `compiled_`
cases have them, called, for that.

A case should fail without the fix it guards: after adding one, undo the fix in the tools and see it fail.

## What the C does not keep

The C's condition codes where an interrupt is taken are only those the code after it still reads; a handler that
copies the interrupted status (its flags) from the exception's frame into the RAM sees different flags in the C.
`job_spread_over_frames` goes on with a status of its own for that reason.

An interrupt's handler that reads the place the interrupted code was straight from its exception's frame and
moves it on there (rather than through a routine it calls, which `job_spread_over_frames` does) is not supported:
the C reads that place as a local nothing sets.
