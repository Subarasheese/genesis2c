# Working on {title} as C

This repository is the Mega Drive game *{title}* as C that compiles to a native program (SDL3). The C was
generated from the game's 68000 code and checked frame by frame against a reference emulator. Read `README.md`
first: it says where everything is.

## The one rule

The program must stay the original. `checks/` holds a recorded input and the reference emulator's hash of every
frame for it; `tools/check.py` replays the input on the built program and compares. Run it after every change:

```
cmake -S . -B build -G Ninja && cmake --build build
python3 tools/check.py build/{target} "path/to/the ROM"
```

It must print "equal on every frame". The ROM is not in the repository; ask for its path, and never add it.

## How the source is built

- `src/` (and `z80/`) is the readable source: the game's logic, no timing calls.
- Beside each source file is its timing sidecar, `NAME.timing` beside `NAME.c`. At build time
  `tools/merge_timing.py` merges each source with its sidecar into `build/merged/`, which is what gets compiled. That
  merged C is the C the frame check proved equal.
- Each function's sidecar entry holds a hash of the function's readable text. If a function's text changes, the
  build stops and names it. Do not edit the `.timing` files by hand, and do not "fix" the stop by changing hashes.

## Renaming (the usual work)

The names are generated: `func_011722`, `unk_FFA013`, `RECORD_0080(a2)->unk_06`, `rom_0500D2_ADDRESS`. Giving
them meaning is the work this repository wants most. Rename with the tool, never by hand:

```
python3 tools/rename.py func_011722 update_player
python3 tools/rename.py unk_14 speed_x --fields    # a structure's field: every field of that name
```

It renames the whole word in `src/`, `z80/`, `translated/`, `port/` and `generated/` (the sidecars too), rewrites the sidecars'
hashes, and first checks that the merged C is the old merged C with only the name changed. Then build and run
`tools/check.py`; a rename cannot change the program, so it must still be equal.

Good names come from what the code does: what a function reads and writes, which hardware ports it touches
(`graphics/`, `sound/`, `input/` already sort them), what the RAM it uses is for. Keep the ones you are unsure of
as they are rather than guess. Generated labels for addresses (`rom_XXXXXX_ADDRESS`, `unk_XXXXXX_ADDRESS`) are
renamed whole, `_ADDRESS` included.

## Changing behaviour

Changing what a function does (a fix, a feature) breaks its timing hash on purpose: its time is no longer the
original's. That is a decision for the person you work for, not a side effect of tidying. Say what you want to
change and why before doing it.

## What not to touch

- `board/`: the Mega Drive the C runs on (VDP, 68000, Z80, sound chips, runtime), third-party code under its own
  licences (see `board/THIRD_PARTY.md`).
- `generated/` and `translated/`: made by the decompiler; only `tools/rename.py` edits them.
- `checks/`: the reference. If the check fails after your change, your change is wrong, not the reference.
