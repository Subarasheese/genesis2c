"""
Name:        text_c.py
Description: a text file as a C string, built into a port (the Z80 program's timing model, decompile_z80.py's
             _timing.txt, which the board reads with ms_use_timing_text as genref reads the file)

Usage: python3 tools/port/text_c.py NAME FILE OUT.c
"""
import sys
from pathlib import Path


def main(arguments):
    if len(arguments) != 3:
        raise SystemExit(__doc__)
    name, source, out = arguments[0], Path(arguments[1]), Path(arguments[2])
    lines = source.read_text(encoding="ascii").splitlines()
    quoted = ["\t\"" + line.replace("\\", "\\\\").replace("\"", "\\\"") + "\\n\"" for line in lines]
    text = (f"/* {source.name}, as C (tools/port/text_c.py) */\n"
            f"const char {name}[] =\n" + "\n".join(quoted or ["\t\"\""]) + ";\n")
    if not out.exists() or out.read_text(encoding="ascii") != text:
        out.write_text(text, encoding="ascii")


if __name__ == "__main__":
    main(sys.argv[1:])
