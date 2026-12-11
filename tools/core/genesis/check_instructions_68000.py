"""
Name:        check_instructions_68000.py
Description: runs the 68000's single-instruction test suites on the lift (m68000/lift.py, run by
             m68000/interpreter.py) and on the cycle model (m68000/timing.py), and counts where they differ

Usage: python3 tools/core/genesis/check_instructions_68000.py SUITE [--only NAME ...] [--limit N] [--show N]

SUITE is a folder of test files in either of the two published forms, which are not part of this repository
(rom/tests is ignored):
  - Tom Harte's 680x0 tests (github.com/SingleStepTests/680x0, 68000/v1/*.json.gz): JSON, the PC at the
    instruction, memory as bytes;
  - the MAME-generated m68000 tests (github.com/SingleStepTests/m68000, v1/*.json.bin): a binary form, the PC 4
    bytes past the instruction (MAME's next prefetch address), memory as words.
Each test is one instruction from a full state: the registers, the status register, the two prefetched words
and the bytes of memory it touches, and the state after it with the cycles it took. The instruction is decoded
from the prefetched words (m68000/disassembler.py), lifted, and run on a machine whose memory is only the test's
bytes (0 elsewhere); the registers, the status register, the next PC and the memory it leaves must be the test's.
The cycles must be what the model gives for the state (genesis/compare_timing_68000.py expected), where it
gives one.

Not compared, and counted apart: an instruction the lift raises Unsupported for, a word access at an odd address
or a jump to one (the address error exception, which the lift does not model: the games never take it), a trace
bit left set, STOP and RESET; and the cycles of an instruction that takes an exception.
"""
import argparse
import gzip
import json
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m68000 import disassembler as dis  # noqa: E402
from m68000 import interpreter  # noqa: E402
from m68000 import lift  # noqa: E402
from m68000 import timing  # noqa: E402
from compare_timing_68000 import expected  # noqa: E402

REGISTER_ORDER = ("d0", "d1", "d2", "d3", "d4", "d5", "d6", "d7",
                  "a0", "a1", "a2", "a3", "a4", "a5", "a6", "usp", "ssp", "sr", "pc")


# ---- the two forms of the tests ----

def read_json_suite(path):
    """Tom Harte's form: a list of tests, the PC at the instruction"""
    with gzip.open(path, "rt") if path.suffix == ".gz" else open(path) as handle:
        return json.load(handle), 0


def read_binary_suite(path):
    """The m68000 suite's binary form (its README and decode.py describe it): a file header, then for each
    test its name, the state before, the state after and the bus transactions. The PC is 4 bytes past the
    instruction"""
    data = path.read_bytes()
    offset = 0

    def take(form):
        nonlocal offset
        values = struct.unpack_from(form, data, offset)
        offset += struct.calcsize(form)
        return values

    def state():
        _, magic = take("<II")
        assert magic == 0x01234567, "a state's header"
        found = dict(zip(REGISTER_ORDER, take("<19I")))
        found["prefetch"] = list(take("<II"))
        found["ram"] = []
        for _ in range(take("<I")[0]):
            address, word = take("<IH")
            found["ram"] += [[address, word >> 8], [address | 1, word & 0xFF]]
        return found

    magic, count = take("<II")
    assert magic == 0x1A3F5D71, "not an m68000 test file"
    tests = []
    for _ in range(count):
        _, magic = take("<II")
        assert magic == 0xABC12367, "a test's header"
        _, magic = take("<II")
        assert magic == 0x89ABCDEF, "a name's header"
        length = take("<I")[0]
        name = data[offset:offset + length].decode()
        offset += length
        before, after = state(), state()
        _, magic = take("<II")
        assert magic == 0x456789AB, "the transactions' header"
        cycles, transactions = take("<II")
        for _ in range(transactions):
            kind, _ = take("<BI")
            if kind:
                take("<5I")
        tests.append({"name": name, "initial": before, "final": after, "length": cycles})
    return tests, 4


def read_suite(path):
    return read_binary_suite(path) if path.name.endswith(".json.bin") else read_json_suite(path)


# ---- one test ----

class Memory:
    """The test's bytes, 0 elsewhere: what the disassembler reads the instruction from"""

    def __init__(self, contents):
        self.contents = contents

    def r8(self, address):
        return self.contents.get(address & 0xFFFFFF, 0)

    def r16(self, address):
        return self.r8(address) << 8 | self.r8(address + 1)

    def r32(self, address):
        return self.r16(address) << 16 | self.r16(address + 2)


class Machine(interpreter.Machine):
    """The interpreter's machine on the test's bytes alone"""

    def __init__(self, contents, registers, flags):
        super().__init__(b"", registers, flags)
        self.contents = contents

    def byte(self, address):
        address &= 0xFFFFFF
        value = self.written.get(address)
        return value if value is not None else self.contents.get(address, 0)


def machine_state(start):
    """(registers, flags) as lift.py numbers them, from a test's state"""
    sr = start["sr"]
    registers = [start[name] for name in REGISTER_ORDER[:15]]
    supervisor = sr & lift.SR_S
    registers += [start["ssp"] if supervisor else start["usp"], start["usp"] if supervisor else start["ssp"],
                  sr & lift.SR_MASK]
    flags = {name: sr >> position & 1 for name, position in lift.FLAG_BITS.items()}
    return registers, flags


def first_read(machine):
    """The first data word the instruction read: a multiply's or a divide's operand in memory"""
    for kind, _, _, word in machine.accesses:
        if kind == "R":
            return word
    return None


def run_test(test, pc_offset):
    """(kind, details): 'same', 'differs' with the fields, 'cycles' with (model, test), or a reason it is not
    compared"""
    start, end = test["initial"], test["final"]
    address = (start["pc"] - pc_offset) & 0xFFFFFF
    contents = {item[0] & 0xFFFFFF: item[1] for item in start["ram"]}
    contents[address], contents[address + 1] = start["prefetch"][0] >> 8, start["prefetch"][0] & 0xFF
    contents[address + 2], contents[address + 3] = start["prefetch"][1] >> 8, start["prefetch"][1] & 0xFF
    instruction = dis.decode(Memory(contents), address)
    if instruction.flow == dis.FLOW_INVALID:
        return "invalid", None
    if instruction.mnemonic in ("stop", "reset"):
        return "stop or reset", None
    try:
        lifted = lift.lift(instruction)
    except lift.Unsupported as problem:
        return "unsupported", str(problem)
    registers, flags = machine_state(start)
    machine = Machine(contents, registers, flags)
    try:
        next_pc = machine.run(lifted)
    except interpreter.AddressError:
        return "address error", None
    except interpreter.Traced:
        return "trace", None
    except interpreter.Stopped:
        return "stop or reset", None
    found = {name: machine.regs[number] for number, name in enumerate(REGISTER_ORDER[:15])}
    sr = machine.sr()
    supervisor = sr & lift.SR_S
    found["ssp"] = machine.regs[lift.SP] if supervisor else machine.regs[lift.OTHER_SP]
    found["usp"] = machine.regs[lift.OTHER_SP] if supervisor else machine.regs[lift.SP]
    found["sr"] = sr
    found["pc"] = (next_pc + pc_offset) & 0xFFFFFFFF
    wrong = [name for name in REGISTER_ORDER if (found[name] ^ end[name]) & 0xFFFFFFFF]
    for address, value in end["ram"]:
        if machine.byte(address) != value:
            wrong.append(f"ram {address & 0xFFFFFF:06X}")
            break
    if wrong:
        return "differs", (instruction.text, wrong, {name: (found[name], end[name]) for name in wrong
                                                     if not name.startswith("ram")})
    vector = next_pc != (lifted.next_address if lifted.control.kind == "next" else next_pc)
    model = expected(instruction, timing.timing(instruction), registers, start["sr"], first_read(machine))
    if model is None or test.get("length") in (None, 0):
        return "same", None
    if model != test["length"]:
        took_exception = any(statement.__class__.__name__ == "Effect" and statement.name == "exception_if"
                             for statement in lifted.statements) and vector
        return ("exception cycles" if took_exception else "cycles"), (instruction.text, model, test["length"])
    return "same", None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("--only", nargs="*", help="test files whose name starts with one of these (ADD.w, DIVS)")
    parser.add_argument("--limit", type=int, default=0, help="at most this many tests of each file")
    parser.add_argument("--show", type=int, default=2, help="examples of each kind of difference, per file")
    arguments = parser.parse_args()
    files = sorted(path for path in arguments.suite.iterdir()
                   if path.name.endswith((".json", ".json.gz", ".json.bin")))
    if arguments.only:
        files = [path for path in files if any(path.name.startswith(name + ".") for name in arguments.only)]
    if not files:
        raise SystemExit(f"no test files in {arguments.suite}")
    totals = Counter()
    for path in files:
        tests, pc_offset = read_suite(path)
        if arguments.limit:
            tests = tests[:arguments.limit]
        counts = Counter()
        examples = defaultdict(list)
        for test in tests:
            kind, details = run_test(test, pc_offset)
            counts[kind] += 1
            if kind in ("differs", "cycles", "unsupported") and len(examples[kind]) < arguments.show:
                examples[kind].append((test["name"], details))
        totals.update(counts)
        name = path.name.split(".json")[0]
        print(f"{name:12} {len(tests):6} tests: " + ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items())),
              flush=True)
        for kind, found in examples.items():
            for test_name, details in found:
                print(f"    {kind}: {test_name}: {details}")
    print("total: " + ", ".join(f"{kind} {count}" for kind, count in sorted(totals.items())))
    return 1 if totals["differs"] or totals["cycles"] or totals["unsupported"] else 0


if __name__ == "__main__":
    sys.exit(main())
