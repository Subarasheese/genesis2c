# AGENTS.md

Notes for coding agents working on genesis2c. Read `README.md` first: it says what the tools give, how to run them
and where the C goes. `tests/genesis/README.md` covers the regression tests.

## Rules

- **No game code or data in the repository.** ROMs go in `rom/` and everything the tools write goes in `build/`;
  both are ignored by git, as is `games/`. Never commit a ROM, an archive of one, an input recording, or C,
  assembly or tables the tools wrote from a game. Don't paste decompiled game code into chat, issues or commits
  either. Naming a game and an address in a comment, to say which case a rule is for, is fine and is the house style.
- **Regression tests are original programs.** A case in `tests/genesis/cases/` reproduces a quirk with code of its
  own. It is named after the quirk, never after the game, and copies no game's instructions or data.
- **No personal data.** No real names, personal email addresses or local paths (user names, disk layout) in
  commits, comments, docs or test files.
- **Commit only when asked.** Commit on a branch unless told to commit on `main`.

## Checking a change

A change to the tools is done when:

1. `python3 tests/genesis/run.py --keep-going` passes (28 cases, a few seconds each after the first CMake build of
   about a minute). `--list` lists the cases; give names to run only some.
2. Any game the change could affect still matches the reference: `decompile_genesis.py` then `check_c.py` (see
   README "Running it") must give `frames that differ: ram 0, vram 0, ...` and `first frame that differs: None` on
   6000 frames. The decompile log should say `problems: 0` and `gotos: 0`.
3. A fix for a game's problem comes with a case that **fails without the fix**. Check that directly: copy `tools/`
   and `tests/` to a scratch folder, symlink `build/bin` into it, undo the fix there, and run
   `python3 SCRATCH/tests/genesis/run.py CASE`. It must fail there and pass in the repo.

A case is a `.s` file assembled over `tests/genesis/skeleton.s` by `tests/genesis/asm68k.py`. Its header
directives (`; quirk:`, `; frames:`, `; jumps: run`, `; expect-log:`, `; forbid-log:`, `; expect-c:`,
`; forbid-c:`, `; vector N = VALUE`) are documented in `tests/genesis/README.md`. The assembler has no `dcb` or
`rept`; write repeated data out with `dc` lines.

Game runs are slow. A large game's decompile alone can take from several minutes to over half an hour. Run them in
the background, and several at once if the machine allows. A running decompile imports the tools when it starts, so
don't edit `tools/` and expect a running job to see the change. Don't edit the files a job is still importing
either.

## Things that have bitten before

- **Notes keyed by `id()`.** The typing's field notes (`pointers.py`) and the structuring's copies of them are
  keyed by `id(node)`. Every node a note refers to must be kept alive (`pointers.KEPT`, `structure.NOTED`,
  `m68000/decompile.py`'s `JOINED`). If it isn't, a later node at the same address takes the dead node's field. That
  happens only in some runs, depending on the hash seed. `check_notes` in `m68000/decompile.py` stops the decompile
  on any note whose node nobody keeps. Code that copies notes onto new nodes must append the copies to one of those
  lists.
- **Results that change between runs.** Reproduce with a fixed `PYTHONHASHSEED`; try a few seeds. If even a fixed
  seed doesn't repeat it, look for something keyed by object identity.
- **Data taken for code.** Discovery (`m68000/discover.py`) accepts a resolved jump target, or a planted return
  address, only if it reads as code all the way to its first jump or return (`Program.runs_as_code(limit=None)`).
  Sixteen instructions weren't enough: tables of words can decode as long runs of `ori` instructions. The log line
  `function XXXXXX: no code at YYYYYY` usually means some data became a function.
- **A small change can have side effects far away.** Removing the divide-by-zero check from divisions by a constant
  changed how the decompiler typed fields in a different function of another game. After a change to the lifter or
  to a dataflow pass, re-check more than the game it was for.
- **Debugging a game.** Add prints in a scratch copy of the tools, never in the repo, and run that copy's
  `decompile_genesis.py` on the game. To see what discovery resolved for a jump, call
  `discover.discover(rom, traced_jumps=discover.read_jumps(JUMPS))` and read `.dispatch`, `.kinds` and
  `.unresolved`.

## Layout

- `tools/core/genesis/`: the Mega Drive pipeline: `genref` (the reference, C++/CMake), `translate_68000.py`,
  `decompile_genesis.py`, `check_c.py`, the Z80 counterparts, and `reading.py` (the reading copy).
- `tools/core/m68000/`: the 68000 disassembler, discovery, lifter, function builder and C driver.
- `tools/core/decompiler/`: the shared passes: stack, dataflow, typing (`pointers.py`), structuring, C writer.
- `tools/port/`: native SDL3 ports built from the readable C.
- `tests/genesis/`: the regression tests and their runner.

## Style

Comments in the tools are full sentences about what the code handles, and often end with a parenthetical naming the
game and address that called for it, for example `(Sonic Spinball's data addresses pushed for a call, 0124F8 at
0E5BD2)`. Keep that style when adding a rule. A case's `; quirk:` lines describe the 68000 pattern, not the game.
