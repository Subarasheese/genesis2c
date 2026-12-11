"""
Name:        leaders_c.py
Description: a game's leaders (decompile_genesis.py --leaders: lines "AAAAAA L" where a block of the timing model
             starts, "AAAAAA -" inside one) as C, built into its port: the board takes them with
             machine_set_leaders (md_machine.h), as genref and check_c.py take the file

Usage: python3 tools/port/leaders_c.py LEADERS.txt OUT.c
"""
import sys
from pathlib import Path


def main(arguments):
    if len(arguments) != 2:
        raise SystemExit(__doc__)
    source, out = Path(arguments[0]), Path(arguments[1])
    entries = []
    for line in source.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) == 2:
            entries.append(int(parts[0], 16) | (0x80000000 if parts[1] == "L" else 0))
    rows = [", ".join(f"0x{entry:08X}u" for entry in entries[i:i + 8]) for i in range(0, len(entries), 8)]
    text = ("/* the game's leaders (tools/port/leaders_c.py, from " + source.name + "): each instruction's address,\n"
            "   bit 31 set where a block of the timing model starts there (md_machine.h machine_set_leaders) */\n"
            "#include <stddef.h>\n#include <stdint.h>\n\n"
            "const uint32_t game_leaders[] = {\n\t" + ",\n\t".join(rows) + "\n};\n"
            f"const size_t game_leader_count = {len(entries)};\n")
    if not out.exists() or out.read_text(encoding="ascii") != text:
        out.write_text(text, encoding="ascii")


if __name__ == "__main__":
    main(sys.argv[1:])
