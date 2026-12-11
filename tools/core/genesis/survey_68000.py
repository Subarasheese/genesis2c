"""
Name:        survey_68000.py
Description: the code discovery from the ROM alone (m68000/discover.py) checked against what a reference run executed

Usage: python3 tools/core/genesis/survey_68000.py ROM TRACE [JUMPS] [--show N]

TRACE and JUMPS are genref's --trace and --jumps. Every instruction the run executed in the ROM must be one the
discovery found (an address it decoded an instruction from), and no instruction found may cover an executed
address past its first byte (data taken for code, or code read at the wrong offset). Each computed jump of the run
must have its target among the discovery's targets for that jump.
"""
import argparse
import sys
import time
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
from m68000 import discover  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("rom")
    parser.add_argument("trace")
    parser.add_argument("jumps", nargs="?")
    parser.add_argument("--show", type=int, default=20)
    arguments = parser.parse_args()
    rom = Path(arguments.rom).read_bytes()
    started = time.time()
    found = discover.discover(rom)
    result = found.result
    executed = set()
    for line in open(arguments.trace):
        fields = line.split()
        address = int(fields[0], 16)
        if address < len(rom):
            executed.add(address)
    inside = {}
    for address, instruction in result.instructions.items():
        for a in range(address + 1, address + instruction.length):
            inside[a] = address
    missing = sorted(executed - set(result.instructions))
    covered = sorted(a for a in executed if a in inside)
    print(f"{len(result.instructions)} instructions found in {found.rounds} rounds ({time.time() - started:.1f} s), "
          f"{len(result.functions)} functions; {len(found.dispatch)} jumps resolved, {len(found.unresolved)} not")
    print(f"executed in the ROM: {len(executed)}; not found: {len(missing)}; inside a found instruction: "
          f"{len(covered)}; found instructions overlapping others: {len(result.overlaps)}")
    for a in missing[:arguments.show]:
        print(f"  not found: {a:06X}")
    for a in covered[:arguments.show]:
        print(f"  inside {inside[a]:06X}: {a:06X}")
    if arguments.jumps:
        wrong = 0
        for line in open(arguments.jumps):
            source, target = (int(x, 16) for x in line.split()[:2])
            if target >= len(rom):
                continue
            if target not in found.dispatch.get(source, ()):
                wrong += 1
                if wrong <= arguments.show:
                    print(f"  jump {source:06X} -> {target:06X} not predicted ({found.kinds.get(source)}; "
                          f"{found.unresolved.get(source, '')})")
        print(f"computed jumps of the run not predicted: {wrong}")
    for jump, why in sorted(found.unresolved.items())[:arguments.show]:
        print(f"  unresolved {jump:06X}: {result.instructions[jump].text}: {why[:120]}")


if __name__ == "__main__":
    main()
