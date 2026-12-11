# Third-party code

This repository is self-contained: the tools it builds on are copied in, not linked as submodules. From the
moment they were copied, they are this project's code, changed here as the project needs. Only the parts the
Mega Drive's tools use are kept.

| Folder | Origin | Commit | Licence |
|---|---|---|---|
| `tools/core/` | [cheviman/arcade-decomp](https://github.com/cheviman/arcade-decomp), branch `simpsons` (the 68000's decompiler) | `3a214410495eca3d2062ce715e12be05742f812d` | BSD-3-Clause (`tools/core/LICENSE`) |
| `tools/console/` | [cheviman/console-decomp](https://github.com/cheviman/console-decomp) (`megadrive/`: the console in C) | `4981836b2827597c866117816e87bf75f38c91b2` | BSD-3-Clause (`tools/console/LICENSE`) |

Both came here through the SNES_TO_C project (the shared decompiler's later work: its IR in `tools/core/v60`, the
affine values and lifting helpers in `tools/core/w65816`, which the 68000's and the Z80's passes reuse).

Inside them, each with its own LICENSE and built only into the reference tools, never into a game:

- MAME 0.289's sources (BSD-3-Clause): the 68000 core (`tools/core/konami/reference/mame/m68000/`), the Z80 core
  (`tools/core/system32/reference/mame/z80/`) and the SN76496 (`tools/console/megadrive/reference/mame/sound/`).
- ymfm (BSD-3-Clause, Aaron Giles): its YM2612 (OPN) in `tools/core/system32/reference/ymfm/`.

The Mega Drive's reference (`tools/core/genesis/`: `genref` and the machine library `runtime/md_machine.cpp`) is built
from that code: console-decomp's board (`tools/console/megadrive/runtime/`) and sound side
(`tools/console/megadrive/reference/sound/`), MAME's 68000, Z80 and SN76496, and ymfm's YM2612. None of it goes into
a game's C. The 68000's cycle model (`tools/core/m68000/timing.py`) follows Motorola's published tables and Jorge
Cwik's description of the divider's timing, checked against MAME's core.

Not copied, kept out of git (`external/`): community disassemblies, used only for reference (they hold game data,
and their licences may forbid commercial use). GPL emulators were only read, never copied.
