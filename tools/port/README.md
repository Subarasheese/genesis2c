# Mega Drive port toolkit

A game's readable C (from `tools/core/genesis/decompile_genesis.py`) as a native program. The game logic is the
decompiled C, compiled for the PC. The frontend uses SDL3 for the window, sound, keyboard and gamepads; SDL3's
gamepad API uses XInput for Xbox controllers on Windows.

The same frontend serves every Mega Drive game. A game adds two small files.

## How it fits together

| Part | File | What it does |
|---|---|---|
| Game logic | the game's generated C (`build/<game>/src`), its translated instructions (`build/<game>/translated`) and leaders | the decompiled game, not in git |
| Board | `tools/core/genesis/runtime/md_machine.cpp`, console-decomp's board, MAME's 68000, Z80 and PSG, ymfm's YM2612 (all BSD-3-Clause) | VDP (picture), sound, I/O; the runtime the C calls (`runtime/game/support.h`) |
| Frontend | `tools/port/src/port_main.c`, `port_config.c` | SDL3 window, sound, input, config file |
| Game layer | `games/<game>/port/game.c`, `CMakeLists.txt` | the title, file names, and which ROM is the right one |

`md_machine` is also what the frame check (`check_c.py`, `genref_readable`) runs the C on, and the port builds the
game's C with the check's options (`-O1`). The frame-by-frame check therefore covers the code the port ships.

The translated instructions are there for what the C cannot say (a function that keeps its return address, an
interrupt's handler that reads its frame): the decompiler names them, and the runtime runs them where the C calls them.
A game whose Z80 program was decompiled too (`decompile_z80.py`) can ship it as C (`Z80_DIR`, with its timing model,
`Z80_TIMING`); otherwise MAME's Z80 runs it.

The game's C is the readable source the decompiler writes: `src/` holds each function without the timing model's
calls (`md_block`, `cycles`; `tools/core/genesis/reading.py`), and beside each file is its timing sidecar
(`NAME.timing` beside `NAME.c`) with what puts them back. The build (`port.cmake`) merges the two into the checked C,
byte for byte, with `merge_timing.py`; the decompiler has already merged and compared every file. A function edited
in `src/` no longer matches the hash its sidecar has for it, so the build stops and names it rather than build C
that is no longer the original's. The Z80's C (`Z80_DIR`) is built the same way.

A port's build can be copied into a repository of its own (`export_repo.py BUILD OUT --target GAME --title TITLE`),
with the same readable sources and sidecars, merged the same way by its own build.

The game runs on its own thread, because its reset function never returns. At the end of each frame (the start of
the vertical blank) it hands over the picture and the sound, then waits for the main thread to let the next frame run.

## Porting a new game

1. Translate it and generate its C:
   `python3 tools/core/genesis/translate_68000.py ROM build/<game>/translated [--jumps ...] [--ram-code ...]`, then
   `python3 -u tools/core/genesis/decompile_genesis.py ROM --out build/<game>/src --leaders build/<game>/leaders.txt
   [--jumps ...]`.
2. Check it: `python3 tools/core/genesis/check_c.py ROM --c build/<game>/src --translated build/<game>/translated
   --input INPUT --leaders build/<game>/leaders.txt --out build/check_<game>`. It must be equal.
3. Make `games/<game>/port/` with a `game.c` (the title, file names, ROM size and header checksum, the word at
   `$18E`) and a `CMakeLists.txt`:

       // game.c
       #include "port.h"
       const PortGame port_game = {
           .title = "Game Title",
           .short_name = "game",
           .rom_name = "Game Title (USA).md",
           .rom_size = 1024 * 1024,
           .checksum = 0x0000,
       };

       # CMakeLists.txt
       cmake_minimum_required(VERSION 3.20)
       project(game_port C CXX)
       get_filename_component(GENESIS_TO_C_ROOT ${CMAKE_CURRENT_LIST_DIR}/../../.. ABSOLUTE)
       set(GAME_BUILD ${GENESIS_TO_C_ROOT}/build/game)
       include(${GENESIS_TO_C_ROOT}/tools/port/port.cmake)
       genesis_port(game
           C_DIR ${GAME_BUILD}/src
           TRANSLATED_DIR ${GAME_BUILD}/translated
           LEADERS ${GAME_BUILD}/leaders.txt
           GAME ${CMAKE_CURRENT_LIST_DIR}/game.c)

4. Build:
   `cmake -S games/<game>/port -B build/<game>/port -G Ninja -DCMAKE_BUILD_TYPE=Release && cmake --build build/<game>/port`.
5. Check the port itself against the reference:
   `SDL_VIDEO_DRIVER=dummy SDL_AUDIO_DRIVER=dummy build/<game>/port/<game> ROM --input INPUT --hashes out.txt
   --blank LOW HIGH --fast --frames N`, and compare `out.txt` with `genref ROM N --input INPUT --lazy --leaders
   build/<game>/leaders.txt --blank LOW HIGH --hashes ref.txt` (LOW HIGH: the stack's range, as `check_c.py` prints
   it). They must be equal.

## Running

`<game> [ROM]`. Without an argument, the ROM comes from the config file, else from the default file name next to the
program. The player supplies their own ROM; nothing copyrighted is shipped. The ROM's size and header checksum are
checked.

The first run writes `<game>.ini` next to the program, with these sections:

| Section | Settings |
|---|---|
| `[General]` | `rom` |
| `[Graphics]` | `scale`, `fullscreen`, `vsync`, `aspect` (4:3 or square), `filter` (nearest or linear) |
| `[Sound]` | `enabled`, `latency_frames` |
| `[Keyboard]` | one SDL key name per button, plus Quit and Fullscreen |
| `[Gamepad]` | `enabled`, `deadzone` |

On a gamepad the face buttons go by place: west is A, south is B, east is C, as the row A B C on a Mega Drive pad
(north and the left shoulder are A too, the right shoulder C). Start and Back are Start. The left stick also works as
the D-pad.

Default keys:

| Mega Drive | Key |
|---|---|
| D-pad | arrows |
| A | Z |
| B | X |
| C | C |
| Start | Enter |

F11 or Alt+Enter toggles fullscreen; Esc quits.

The pace is NTSC's, 59.92 frames a second. It follows the sound queue, or a timer when sound is off. The sound is the
board's mix at the YM2612's rate (about 53267 Hz), which SDL converts to the device's.

### Check options

| Option | What it does |
|---|---|
| `--frames N` | quit after N frames |
| `--screenshot FRAME file.bmp` | save the picture after FRAME frames |
| `--input script.txt` | replay the pads (genref's format) |
| `--hashes file.txt [--blank LOW HIGH]...` | write genref's per-frame hashes |
| `--fast` | no pacing, no sound, no vsync |

## Platforms

Linux for now (CMake, Ninja, SDL3 3.4, a C++20 compiler for the board). The CMake already copies `SDL3.dll` beside the
program on Windows. A Windows build (MinGW) is planned but not set up.
