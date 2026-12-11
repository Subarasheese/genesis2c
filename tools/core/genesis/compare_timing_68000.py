"""
Name:        compare_timing_68000.py
Description: checks the 68000's cycle model (m68000/timing.py) against MAME's 68000 core, every opcode

Usage: python3 tools/core/genesis/compare_timing_68000.py [--states N] [--seed N] [--only MNEMONIC ...] [--show N]

Needs build/bin/oracle_m68k_step (tools/core/genesis/CMakeLists.txt): MAME's core running one instruction at a time.
An image holds every opcode, each followed by the same extension words (as konami/reference/compare_lift_with_mame.py
builds it); every one that decodes as a valid 68000 instruction runs from --states random states (8 by default) on
the core, and the cycles it took must be what the model gives for that state: the branch's condition, the shift's
count, the divider's operands... States whose accesses would be at an odd address (the address error exception)
are left out: the registers are even, and an instruction that took an exception the model does not expect is
counted apart. No interrupt is held on the lines.
"""
import argparse
import random
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
ROOT = CORE.parents[1]
sys.path.insert(0, str(CORE))
from m68000 import disassembler as dis  # noqa: E402
from m68000 import timing  # noqa: E402

ORACLE = ROOT / "build" / "bin" / "oracle_m68k_step"
OPCODE_BASE = 0x1000
OPCODE_RECORD = 10
EXTENSION_WORDS = (0x3012, 0x0056, 0x7078, 0x1234)
VECTOR_TARGET = 0x000400
EDGES = (0, 1, 2, 7, 8, 15, 16, 31, 32, 63, 64, 0x7F, 0x80, 0xFF, 0x100, 0x7FFF, 0x8000, 0xFFFF, 0x10000,
         0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, 0xFFFF8000, 0x12345678)
CONDITIONS = {
    "t": lambda n, z, v, c: True, "f": lambda n, z, v, c: False,
    "hi": lambda n, z, v, c: not c and not z, "ls": lambda n, z, v, c: c or z,
    "cc": lambda n, z, v, c: not c, "cs": lambda n, z, v, c: c,
    "ne": lambda n, z, v, c: not z, "eq": lambda n, z, v, c: z,
    "vc": lambda n, z, v, c: not v, "vs": lambda n, z, v, c: v,
    "pl": lambda n, z, v, c: not n, "mi": lambda n, z, v, c: n,
    "ge": lambda n, z, v, c: n == v, "lt": lambda n, z, v, c: n != v,
    "gt": lambda n, z, v, c: n == v and not z, "le": lambda n, z, v, c: z or n != v,
}


def opcode_image():
    image = bytearray(OPCODE_BASE + 0x10000 * OPCODE_RECORD)
    for vector in range(256):
        image[4 * vector:4 * vector + 4] = VECTOR_TARGET.to_bytes(4, "big")
    tail = b"".join(word.to_bytes(2, "big") for word in EXTENSION_WORDS)
    for opcode in range(0x10000):
        where = OPCODE_BASE + opcode * OPCODE_RECORD
        image[where:where + OPCODE_RECORD] = opcode.to_bytes(2, "big") + tail
    image = bytes(image)
    mem = dis.FlatMemory(image)
    instructions = {}
    for opcode in range(0x10000):
        instruction = dis.decode(mem, OPCODE_BASE + opcode * OPCODE_RECORD)
        if instruction.flow != dis.FLOW_INVALID:
            instructions[opcode] = instruction
    return image, instructions


def data_value(rng):
    kind = rng.random()
    if kind < 0.4:
        return rng.choice(EDGES)
    if kind < 0.55:
        return rng.randrange(0, 0x40)
    if kind < 0.7:
        return rng.getrandbits(16)
    return rng.getrandbits(32)


def random_state(rng):
    # even data registers too: an index register's value can make an address
    registers = [data_value(rng) & ~1 for _ in range(8)]
    registers += [(0x060000 + rng.randrange(0x4000)) & ~1 for _ in range(7)]
    usp, ssp = (0x062000 + rng.randrange(0x1000)) & ~1, (0x063000 + rng.randrange(0x1000)) & ~1
    sr = 0x2000 | rng.randrange(8) << 8 | rng.randrange(32)
    return registers, usp, ssp, sr


def register_value(instruction_registers, name):
    number = int(name[1])
    return instruction_registers[number if name[0] == "D" else 8 + number]


def expected(instruction, model, registers, sr, first_read):
    """The model's cycles for this state, or None when it depends on what the state cannot say"""
    n, z, v, c = sr >> 3 & 1, sr >> 2 & 1, sr >> 1 & 1, sr & 1
    kind = model.kind
    if kind is None:
        return model.cycles
    if kind == "branch":
        return model.taken if CONDITIONS[instruction.condition](n, z, v, c) else model.cycles
    if kind == "scc":
        return model.taken if CONDITIONS[instruction.condition](n, z, v, c) else model.cycles
    if kind == "dbcc":
        if CONDITIONS[instruction.condition](n, z, v, c):
            return model.cycles
        counter = register_value(registers, instruction.operands[0].reg) & 0xFFFF
        return model.expired if counter == 0 else model.taken
    if kind == "shift":
        count = register_value(registers, instruction.operands[0].reg) & 63
        return model.cycles + 2 * count
    if kind == "trapv":
        return model.taken if v else model.cycles
    source = instruction.operands[0]
    if source.mode == "dreg":
        value = register_value(registers, source.reg) & 0xFFFF
    elif source.mode == "immediate":
        value = source.value & 0xFFFF
    else:
        value = first_read
    if value is None:
        return None
    if kind == "mulu":
        return model.cycles + timing.mulu_extra(value)
    if kind == "muls":
        return model.cycles + timing.muls_extra(value)
    if kind in ("divu", "divs"):
        if value == 0:
            return model.zero
        dividend = register_value(registers, instruction.operands[1].reg)
        function = timing.divu_cycles if kind == "divu" else timing.divs_cycles
        return model.cycles + function(dividend, value)
    if kind == "bit":
        number = register_value(registers, instruction.operands[0].reg) & 31
        return model.taken if number >= 16 else model.cycles
    if kind == "chk":
        checked = register_value(registers, instruction.operands[1].reg) & 0xFFFF
        signed = checked - 0x10000 if checked & 0x8000 else checked
        bound = value - 0x10000 if value & 0x8000 else value
        if signed < 0 or signed > bound:
            return model.high + timing.chk_extra(checked, value)
        return model.cycles
    if kind == "trapv":
        return model.taken if v else model.cycles
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--states", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--show", type=int, default=3)
    arguments = parser.parse_args()
    rng = random.Random(arguments.seed)
    image, instructions = opcode_image()
    work = ROOT / "build" / "timing_check"
    work.mkdir(parents=True, exist_ok=True)
    (work / "image.bin").write_bytes(image)
    cases = []
    for opcode, instruction in instructions.items():
        if arguments.only and instruction.mnemonic not in arguments.only:
            continue
        if instruction.mnemonic in ("stop", "reset"):
            continue
        if instruction.target is not None and instruction.target & 1:
            continue                            # (a jump to an odd address: the address error exception)
        for _ in range(arguments.states):
            cases.append((instruction, random_state(rng)))
    with open(work / "states.txt", "w") as out:
        for instruction, (registers, usp, ssp, sr) in cases:
            values = registers + [usp, ssp]
            out.write(f"{instruction.address:06X} {sr:04X} 0 " + " ".join(f"{v & 0xFFFFFFFF:08X}" for v in values) + "\n")
    subprocess.run([str(ORACLE), str(work / "image.bin"), str(work / "states.txt"), str(work / "results.txt")], check=True)
    results = (work / "results.txt").read_text().splitlines()
    same, unknown, exceptions = 0, Counter(), Counter()
    wrong = defaultdict(list)
    for (instruction, (registers, usp, ssp, sr)), line in zip(cases, results):
        if line.startswith("STOPPED"):
            unknown["stopped"] += 1
            continue
        head, _, accesses = line.partition(" |")
        fields = head.split()
        cycles = int(fields[-1])
        next_pc = int(fields[0], 16)
        model = timing.timing(instruction)
        if model is None:
            wrong[instruction.mnemonic + " (no model)"].append((instruction, cycles, None, sr, registers))
            continue
        reads = [int(access.split(":")[3], 16) for access in accesses.split() if access.startswith("R:")]
        want = expected(instruction, model, registers, sr, reads[0] if reads else None)
        took_exception = next_pc == VECTOR_TARGET and instruction.mnemonic not in ("jmp", "jsr", "bra", "bsr", "bcc",
                                                                                    "dbcc", "rts", "rte", "rtr")
        if took_exception and instruction.mnemonic not in ("trap", "trapv", "chk", "divu", "divs"):
            exceptions[instruction.mnemonic] += 1
            continue
        if want is None:
            unknown[instruction.mnemonic] += 1
            continue
        if want == cycles:
            same += 1
        else:
            key = f"{instruction.mnemonic}.{instruction.size} " + " ".join(op.mode for op in instruction.operands)
            wrong[key].append((instruction, cycles, want, sr, registers))
    print(f"{len(cases)} states: {same} as the model, {sum(len(w) for w in wrong.values())} not, "
          f"{sum(exceptions.values())} took an exception the model does not expect, {sum(unknown.values())} unknown")
    print("  unknown:", dict(unknown.most_common(10)))
    if exceptions:
        print("  exceptions:", dict(exceptions.most_common(10)))
    for key, cases_wrong in sorted(wrong.items(), key=lambda item: -len(item[1])):
        counts = Counter((cycles, want) for _, cycles, want, _, _ in cases_wrong)
        print(f"  {key}: {len(cases_wrong)} (MAME, model): {dict(counts.most_common(4))}")
        for instruction, cycles, want, sr, registers in cases_wrong[:arguments.show]:
            print(f"      {instruction.text}  SR={sr:04X} D={' '.join(f'{r:X}' for r in registers[:8])}  "
                  f"MAME {cycles}, model {want}")


if __name__ == "__main__":
    main()
