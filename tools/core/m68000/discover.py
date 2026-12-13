"""
Name:        discover.py
Description: finds a 68000 program's code from its ROM alone: a recursive descent from the vectors, and the jumps
             through registers and memory resolved from the code before them (m68000/values.py), in turn until
             neither finds more

The 68000's form of w65816/discover.py, for a cartridge whose program is its ROM from address 0 (the Mega Drive's).
Each round decodes the program from the vectors (the reset's PC, the exceptions', the interrupts', the traps') with
what the rounds before resolved, then runs the window of straight-line code that leads to each JMP or JSR through a
register or memory, and to each RTS whose window pushed what it returns to. What resolves:
    one target                          followed from the jump
    a table (base + k*i)                read entry by entry: 16-bit offsets ("move.w T(pc,d0.w),d1; jmp
                                        T(pc,d1.w)"), longs ("movea.l T(pc,d0.w),a1; jsr (a1)"), each followed
    code in steps (base + k*i)          a jump into a table of BRA.W or JMP: each entry decoded while it is the
                                        same instruction as the first
    a register the window does not set  taken from each way into the window: each call of the routine when it
                                        starts at its entry, else each instruction that leads to where it starts
    a pointer the game keeps in RAM     from the code that writes it: each store to its bytes (at a fixed address,
                                        or at the same offset from any address register: an object's handler slot,
                                        "movea.l $3C(a0),a1; jsr (a1)") run in its own window
Tables have no stated length. An index masked by the code ("andi.w #$1C,d0") bounds it; otherwise one is read from
its first entry (up to LEADING entries on code are skipped first: "Index-4(pc,d0.w)" with index 0 meaning none)
while each entry
    lies in the ROM on bytes no instruction was decoded from,
    lies before the lowest target in the table that lies after the table's start (code that follows a table is
        usually one of its targets), and before any address other code names (the next table or data),
    is a target in the ROM, even, whose first instruction decodes, not inside a decoded instruction nor in the
        table itself;
256 entries at most. Code in steps is read while each entry decodes as the same instruction as the first.
"""
from collections import deque
from dataclasses import dataclass, field

from . import disassembler as dis
from . import lift, values

# the most entries a table is read for: the code, other code's references or a target that is no code end it before
# (Rocket Knight Adventures' objects: 391 longs, indexed by a word)
MAX_ENTRIES = 4096
LEADING = 2           # entries on code a table may start with ("Index-4(pc,d0.w)", index 0 meaning none)
MAX_DEPTH = 8
MAX_SOURCES = 64
BUDGET = 2000           # window runs to resolve one jump
VECTORS = range(1, 48)  # the reset's PC, the exceptions', the interrupts' and the traps'


class Program:
    """A cartridge's ROM as the 68000 sees it from address 0."""

    def __init__(self, rom):
        self.rom = bytes(rom)
        self.mem = dis.FlatMemory(self.rom)
        self.decoded = {}

    def in_rom(self, address):
        return 0 <= (address & 0xFFFFFF) < len(self.rom)

    def read8(self, address):
        address &= 0xFFFFFF
        return self.rom[address] if address < len(self.rom) else None

    def read32(self, address):
        return self.mem.r32(address)

    def decode(self, address):
        found = self.decoded.get(address)
        if found is None:
            found = self.decoded[address] = dis.decode(self.mem, address)
        return found

    def entries(self):
        """The vectors' targets in the ROM: (address, vector)"""
        found = []
        for vector in VECTORS:
            target = self.read32(4 * vector) & 0xFFFFFF
            if self.plausible(target) and target >= 0x200:
                found.append((target, vector))
        return found

    def ram_vectors(self):
        """The vectors' targets in the work RAM (code the program puts there): (address, vector)"""
        found = []
        for vector in VECTORS:
            target = self.read32(4 * vector) & 0xFFFFFF
            if target >= 0xE00000 and (target, vector) not in found:
                found.append((target, vector))
        return found

    def plausible(self, target):
        """A target the ROM could hold code at: in the ROM, even, its first instruction valid, not a fill."""
        target &= 0xFFFFFF
        if target & 1 or not self.in_rom(target) or not self.in_rom(target + 3):
            return False
        if target < 0x100:
            return False    # (the exception vectors: a RAM pointer cleared, or set to a small number, is no code)
        if self.rom[target:target + 4] in (b"\xFF\xFF\xFF\xFF", b"\x00\x00\x00\x00"):
            return False
        return self.decode(target).flow != dis.FLOW_INVALID

    def runs_as_code(self, target, limit=16):
        """A table's entry that reads as code: plausible, and its straight-line code up to its first jump or return
        ('limit' instructions at most, None: all the way) has no invalid instruction (Sonic 2's 022412: three words
        past its five entries whose targets decode once, then run into data)"""
        if not self.plausible(target):
            return False
        address = target & 0xFFFFFF
        for _ in (range(limit) if limit is not None else iter(int, 1)):
            if not self.in_rom(address):
                return False
            instruction = self.decode(address)
            if instruction.flow == dis.FLOW_INVALID:
                return False
            if instruction.flow in (dis.FLOW_JUMP, dis.FLOW_RETURN):
                return True
            address += instruction.length
        return True



PUSH_SIZES = {"b": 2, "w": 2, "l": 4}    # (a byte pushed on A7 takes a word)


def stack_change(instruction):
    """What 'instruction' pushes onto A7 (bytes, a pop negative): 0 for one that leaves A7 alone (a call, which comes
    back with it as it was), None for any other use of A7"""
    if instruction.flow == dis.FLOW_CALL:
        return 0
    operands = instruction.operands
    if "A7" not in instruction.text:
        return 0
    if instruction.mnemonic == "movem":
        registers = next(operand.registers for operand in operands if operand.mode == "reglist")
        size = len(registers) * (4 if instruction.size == "l" else 2)
        if operands[-1].mode == "predec" and operands[-1].reg == "A7":
            return size
        if operands[0].mode == "postinc" and operands[0].reg == "A7":
            return -size
        return None
    if len(operands) == 2 and operands[-1].mode == "predec" and operands[-1].reg == "A7" and operands[0].reg != "A7":
        return PUSH_SIZES.get(instruction.size, 2)
    if len(operands) == 2 and operands[0].mode == "postinc" and operands[0].reg == "A7" and operands[1].reg != "A7":
        return -PUSH_SIZES.get(instruction.size, 2)
    return None


def drops_pushed(instruction):
    """addq.l #4,A7 or lea 4(A7),A7: the long at the top of the stack dropped"""
    operands = instruction.operands
    if len(operands) != 2 or operands[1].mode != "areg" or operands[1].reg != "A7":
        return False
    if instruction.mnemonic in ("addq", "adda", "add") and instruction.size == "l":
        return operands[0].mode in ("quick", "immediate") and operands[0].value == 4
    return instruction.mnemonic == "lea" and operands[0].mode == "disp" and operands[0].reg == "A7" \
        and operands[0].disp == 4


def pushed_continuation(program, instructions, address, limit=512):
    """Where the RTS that ends the code after "pea continuation" goes, when 'address' is one: the code after the pea
    runs as a routine the pea calls by hand, and its RTS takes the pushed address (Golden Axe's "pea $b506.l" at
    00B638, then a loop over the objects and an RTS). Every way from the pea reaches an RTS with what it pushed
    since popped, none touches A7 otherwise (an argument pushed for a call has its "addq.l #4,a7"), and the pushed
    address reads as code all the way to its first jump or return. None if not one"""
    found = continuation(program, instructions, address, limit)
    return found[0] if found is not None else None


def continuation(program, instructions, address, limit=512, inside=frozenset()):
    """pushed_continuation's (continuation, drops): the drops are the "addq.l #4,A7" on its ways that throw the
    continuation away and go on (Golden Axe's 006E72, which then runs into the continuation itself), where the
    routine returns as if it took the pushed address, its caller going on past the drop. A pea on the way that is a
    continuation of its own is a call coming back at its continuation (Golden Axe's 003CE4 inside 003C34's)."""
    instruction = instructions.get(address)
    if instruction is None or instruction.mnemonic != "pea" or address in inside:
        return None
    operand = instruction.operands[0]
    if operand.mode not in ("abs_long", "abs_short", "pc_disp"):
        return None
    back = operand.value & 0xFFFFFF
    if not program.plausible(back) or not program.runs_as_code(back, limit=None):
        return None
    seen, work, returns, drops = set(), [(address + instruction.length, 0)], False, []
    while work:
        place, depth = work.pop()
        if (place, depth) in seen:
            continue
        seen.add((place, depth))
        current = instructions.get(place)
        if len(seen) > limit or current is None:
            return None
        if current.mnemonic == "pea":
            inner = continuation(program, instructions, place, limit, inside | {address})
            if inner is None:
                return None
            work.append((inner[0], depth))
            continue
        if current.mnemonic == "rts":
            if depth != 0:
                return None
            returns = True
            continue
        if current.flow == dis.FLOW_RETURN:
            return None
        if depth == 0 and drops_pushed(current):
            drops.append(place)
            continue
        change = stack_change(current)
        if change is None or depth + change < 0:
            return None
        depth += change
        if current.flow == dis.FLOW_JUMP:
            if current.target is None:
                return None
            work.append((current.target & 0xFFFFFF, depth))
            continue
        if current.flow == dis.FLOW_BRANCH:
            work.append((current.target & 0xFFFFFF, depth))
        work.append(((place + current.length) & 0xFFFFFF, depth))
    return (back, sorted(drops)) if returns or drops else None


@dataclass
class Result:
    instructions: dict = field(default_factory=dict)     # address -> Instruction
    successors: dict = field(default_factory=dict)       # address -> addresses that follow it
    functions: set = field(default_factory=set)          # entries: the vectors', calls' targets
    dead_jumps: dict = field(default_factory=dict)       # direct jumps to what is no code -> their targets
    indirect: set = field(default_factory=set)           # jumps and calls through a register or memory
    invalid: dict = field(default_factory=dict)          # address -> the address that led there
    overlaps: set = field(default_factory=set)           # addresses decoded inside another instruction

    def code_bytes(self):
        found = set()
        for address, instruction in self.instructions.items():
            found.update(range(address, address + instruction.length))
        return found


def analyze(program, entries, dispatch):
    """The code reached from 'entries', following each indirect jump's targets in 'dispatch' (address -> targets;
    a call's targets are functions)."""
    result = Result()
    work = deque()
    for address in entries:
        result.functions.add(address)
        work.append((address, None))
    while work:
        address, source = work.pop()
        if address in result.instructions:
            continue
        if address & 1 or not program.in_rom(address):
            result.invalid[address] = source
            continue
        instruction = program.decode(address)
        if instruction.flow == dis.FLOW_INVALID:
            result.invalid[address] = source
            continue
        result.instructions[address] = instruction
        following = (address + instruction.length) & 0xFFFFFF
        successors = []
        flow, target = instruction.flow, instruction.target
        if target is not None:
            target &= 0xFFFFFF
        if flow == dis.FLOW_NORMAL:
            successors.append(following)
        elif flow == dis.FLOW_JUMP:
            if target is not None and not program.runs_as_code(target):
                # (a jump to what does not read as code: a way the program never goes with this cartridge, Sonic &
                # Knuckles' jump into the patch ROM of a cartridge locked on that is not there)
                result.dead_jumps[address] = target
            elif target is not None:
                successors.append(target)
            else:
                result.indirect.add(address)
                successors.extend(dispatch.get(address, ()))
        elif flow == dis.FLOW_BRANCH:
            successors += [target, following]
        elif flow == dis.FLOW_CALL:
            if target is not None:
                result.functions.add(target)
                work.append((target, address))
            else:
                result.indirect.add(address)
                for t in dispatch.get(address, ()):
                    result.functions.add(t)
                    work.append((t, address))
            successors.append(following)
        elif flow == dis.FLOW_RETURN:
            successors.extend(dispatch.get(address, ()))
        result.successors[address] = successors
        for s in successors:
            work.append((s, address))
    starts = sorted(result.instructions)
    ends = {}
    for address in starts:
        for inside in range(address + 2, address + result.instructions[address].length, 2):
            ends[inside] = address
    result.overlaps = {a for a in starts if a in ends}
    return result


def predecessors(result):
    preds = {}
    for a, following in result.successors.items():
        for b in following:
            preds.setdefault(b, set()).add(a)
    return preds


def window(result, preds, jump):
    """The straight-line instructions that end at 'jump', and whether they start at a function's entry."""
    chain = [jump]
    current = jump
    while len(chain) < values.MAX_WINDOW:
        if current in result.functions:
            return chain, True
        before = preds.get(current, ())
        if len(before) != 1:
            return chain, False
        (previous,) = before
        instruction = result.instructions.get(previous)
        if instruction is None or instruction.flow == dis.FLOW_CALL:
            return chain, False
        chain.insert(0, previous)
        current = previous
    return chain, False


def call_sites(result, dispatch):
    """routine -> the calls of it"""
    sites = {}
    for address, instruction in result.instructions.items():
        if instruction.flow != dis.FLOW_CALL:
            continue
        targets = [instruction.target & 0xFFFFFF] if instruction.target is not None else dispatch.get(address, ())
        for t in targets:
            sites.setdefault(t, set()).add(address)
    return sites


def read_table(program, d, code, limit_entries=MAX_ENTRIES):
    """The targets of a table Dispatch (see the module's notes)."""
    targets, limit, start, end = [], None, None, None
    if d.count is not None:
        limit_entries = min(limit_entries, d.count)
    if d.steps:
        first = program.decode(d.table.const & 0xFFFFFF)
        for n in range(limit_entries):
            target, _ = d.entry(n, program.read8)
            instruction = program.decode(target)
            if instruction.flow == dis.FLOW_INVALID or instruction.mnemonic != first.mnemonic \
                    or instruction.length != d.steps:
                break
            targets.append(target)
        return targets
    whole = read_entries(program, d, code, limit_entries, False)
    if whole is not None:
        return whole
    return read_entries(program, d, code, limit_entries, True)


def read_entries(program, d, code, limit_entries, with_references):
    """A table's targets, read up to what ends it: without 'with_references', only a table whose entries run up to
    the code its lowest target starts (a table the code it names follows), else None; there an absolute address
    other code names in it does not cut it (Rocket Knight Adventures' 00C74C: "lea $c780.l, A6" is a base other
    code indexes), a PC-relative one does (Sonic 1's LTag_ColTypes after LTag_Index)"""
    targets, limit, start, end = [], None, None, None
    for n in range(limit_entries):
        target, addresses = d.entry(n, program.read8)
        if target is None:
            break
        if any(a in code["bytes"] for a in addresses):
            if not targets and n < LEADING:
                continue                # an entry the index does not take: the table's base lies before it
            break
        if start is None:
            start = min(addresses)
        if limit is not None and max(addresses) >= limit:
            break
        if any(a > start and a in (code["refs"] if with_references else code["pc_refs"]) for a in addresses):
            break                       # an address other code reads: the next table or data begins
        if not program.runs_as_code(target):
            break
        if target in code["inside"]:
            break                       # (into the middle of an instruction: data past the table)
        end = max(end or 0, max(addresses))
        if start <= target <= end:
            break                       # into the table itself: data past its end
        targets.append(target)
        if target > start:
            limit = target if limit is None else min(limit, target)
    if not with_references:
        return targets if targets and limit is not None and end + 1 == limit else None
    return targets


@dataclass
class Discovery:
    result: object
    dispatch: dict = field(default_factory=dict)       # jump address -> targets
    unresolved: dict = field(default_factory=dict)     # jump address -> why
    kinds: dict = field(default_factory=dict)          # jump address -> how it was resolved
    rounds: int = 0
    ram_handlers: dict = field(default_factory=dict)   # a vector's target in RAM -> the handlers stored in its jump


class Resolver:
    """Targets of a jump's target Lin: tables read, registers from the ways in, RAM pointers from their writers."""

    def __init__(self, program, evaluator, result, preds, dispatch, code):
        self.program, self.evaluator, self.result, self.preds = program, evaluator, result, preds
        self.dispatch, self.code = dispatch, code
        self.callers = None
        self.stores = None
        self.budget = BUDGET
        self.visited = set()

    def run(self, chain, at_entry):
        """(whether the window ran, the target it leaves: None for a window that ends in no jump)"""
        if self.budget <= 0:
            return False, None
        self.budget -= 1
        try:
            return True, self.evaluator.run(chain, self.program.decode, at_entry)
        except (lift.Unsupported, KeyError, ValueError, TypeError, ZeroDivisionError, IndexError):
            return False, None

    def targets(self, target, chain, at_entry):
        self.budget = BUDGET
        self.visited = {(chain[0], at_entry, target.key())}
        found = set()
        kinds = set()
        self.resolve(target, chain, at_entry, 0, found, kinds)
        # (each target reads as code up to its first jump or return: a RAM variable that other code uses for
        # something else gives values that are no case of this jump, Sonic 3's $EEC0 at 05214A; all the way to it,
        # not 16 instructions: Moonwalker's object fields, other objects' values at the offset its "jmp 2(pc,d0.w)"
        # reads, take it into a table of words that read as 66 ORIs before an invalid one, 002C1A)
        return sorted(t for t in found if self.program.runs_as_code(t, limit=None)), kinds

    def resolve(self, target, chain, at_entry, depth, found, kinds):
        d = values.classify(target)
        if d is not None:
            if d.table is None:
                found.update(t & 0xFFFFFF for t in d.targets)
                kinds.add("constant")
            else:
                read = read_table(self.program, d, self.code)
                found.update(read)
                kinds.add("steps" if d.steps else "table")
            if d.table is None or read:
                return
        if depth >= MAX_DEPTH:
            return
        registers = {s for s in values.leaves(target) if s[0] in ("D", "A")}
        if registers:
            # what the registers held where the window starts: from each way into it
            for replacements, source_chain, source_entry in self.sources(chain, at_entry, registers):
                value = values.replace(target, replacements)
                if (source_chain[0], source_entry, value.key()) in self.visited:
                    continue
                self.visited.add((source_chain[0], source_entry, value.key()))
                self.resolve(value.masked(24), source_chain, source_entry, depth + 1, found, kinds)
            kinds.add("registers")
            return
        if target.terms and all(s[0] in ("ram", "tb") for s in target.terms):
            for written in self.writes(target):
                self.resolve(values.replace(target, written).masked(24), chain, at_entry, depth + 1, found, kinds)
                kinds.add("RAM pointer")

    def sources(self, chain, at_entry, registers):
        """For each way into the window: {register symbol: what it holds there}."""
        if self.callers is None:
            self.callers = call_sites(self.result, self.dispatch)
        if at_entry:
            ways = sorted(self.callers.get(chain[0], ()))
        else:
            ways = sorted(self.preds.get(chain[0], ()))
        for way in ways[:MAX_SOURCES]:
            source_chain, source_entry = window(self.result, self.preds, way)
            if not self.run(source_chain, source_entry)[0]:
                continue
            regs = self.evaluator.regs          # (after the way in: a call's push included)
            replacements = {s: regs[s[1] + (8 if s[0] == "A" else 0)] for s in registers}
            yield replacements, source_chain, source_entry

    def store_index(self):
        """(fixed RAM byte -> the instructions that write it, offset from an address register -> the instructions
        that write a long there)"""
        fixed, slots = {}, {}
        for address, instruction in self.result.instructions.items():
            operands = instruction.operands
            if not operands:
                continue
            dest = operands[-1]
            if instruction.mnemonic in ("move", "movea", "clr", "addq", "subq", "add", "sub", "movem") \
                    and dest.mode in ("abs_short", "abs_long"):
                base = dest.value & 0xFFFFFF
                size = {"b": 1, "w": 2, "l": 4}.get(instruction.size, 4)
                for i in range(size):
                    fixed.setdefault((base + i) & 0xFFFFFF, set()).add(address)
            elif instruction.mnemonic == "move" and instruction.size == "l" and dest.mode in ("disp", "indirect"):
                slots.setdefault(dest.disp if dest.mode == "disp" else 0, set()).add(address)
        return fixed, slots

    def stored_longs(self, address):
        """The constant longs the program stores at the fixed RAM 'address' (a window before each store run)"""
        if self.stores is None:
            self.stores = self.store_index()
        fixed, _ = self.stores
        for store in sorted(fixed.get(address, set()))[:MAX_SOURCES]:
            chain, at_entry = window(self.result, self.preds, store)
            if not self.run(chain, at_entry)[0]:
                continue
            parts = [self.evaluator.memory.get(values.Lin((address + i) & 0xFFFFFF).key()) for i in range(4)]
            if all(part is not None and part.is_const for part in parts):
                yield int.from_bytes(bytes(part.const & 0xFF for part in parts), "big") & 0xFFFFFF

    def writes(self, target):
        """For each window that writes the target's bytes: {symbol: what it writes}"""
        if self.stores is None:
            self.stores = self.store_index()
        fixed, slots = self.stores
        cells = {}
        for s in target.terms:
            if s[0] == "ram":
                cells[s] = ("fixed", s[1])
            elif s[0] == "tb":
                address = values.Lin(s[1][0], dict(s[1][1]))
                registers = [t for t in address.terms if t[0] == "A"]
                if len(address.terms) != 1 or not registers or address.terms[registers[0]] != 1:
                    return
                cells[s] = ("slot", values.signed(address.const & 0xFFFF, 16), address.const)
            elif s[0] == "sx":
                return
        if not cells:
            return
        kinds = {c[0] for c in cells.values()}
        if len(kinds) != 1:
            return
        if kinds == {"fixed"}:
            writers = set()
            for c in cells.values():
                writers |= fixed.get(c[1], set())
        else:
            offsets = sorted({c[2] for c in cells.values()})
            writers = set()
            # a long stored at the first byte, or up to 3 bytes before it (a 24-bit address: the low 3 bytes of the
            # long, Sonic 2's "lea routine(pc),a2; move.l a2,$2A(a1)" read as $2B-$2D)
            for back in range(4):
                base = (offsets[0] - back) & 0xFFFF
                if base + 3 < offsets[-1]:
                    continue
                writers |= slots.get(values.signed(base, 16), set()) | slots.get(base, set())
        for store in sorted(writers)[:MAX_SOURCES]:
            chain, at_entry = window(self.result, self.preds, store)
            if not self.run(chain, at_entry)[0]:
                continue
            found = {}
            for s, c in cells.items():
                if c[0] == "fixed":
                    value = self.evaluator.memory.get(values.Lin(c[1]).key())
                else:
                    value = slot_byte(self.evaluator, s)
                if value is None:
                    break
                found[s] = value
            else:
                if all(v.is_const for v in found.values()):
                    yield found


def slot_byte(evaluator, symbol):
    """The byte a window wrote at a slot byte's offset from an address register: the window's store through one
    address register (any) that covers that displacement."""
    wanted = values.Lin(symbol[1][0], dict(symbol[1][1])).const & 0xFFFFFF
    for written in evaluator.addresses.values():
        if len(written.terms) == 1 and next(iter(written.terms.values())) == 1 \
                and next(iter(written.terms))[0] == "A":
            # (the byte may lie inside a store that starts before it: a long's low 3 bytes, a 24-bit address)
            inside = (wanted - written.const) & 0xFFFFFF
            if inside < 4:
                value = evaluator.memory.get((written + values.Lin(inside)).masked(24).key())
                if value is not None:
                    return value
    return None


def references(result, relative_only=False):
    """The ROM addresses the code names: PC-relative operands' and absolute ones' (where a table or data starts)"""
    found = set()
    for instruction in result.instructions.values():
        for operand in instruction.operands:
            if operand.mode == "pc_disp" or operand.mode == "abs_long" and not relative_only:
                found.add(operand.value & 0xFFFFFF)
            elif operand.mode == "pc_index":
                found.add((operand.base + operand.disp) & 0xFFFFFF)
    return found


def branch_table(program, instruction):
    """The entries of the table of branches a jump through (d8,PC,Xn) goes into: from where the index is 0, each
    unconditional "bra" one stride (the first one's length) after the last, the places within the jump itself or
    before the first branch passed over (an index that starts at 4, "jsr (PC,D0.w)" two bytes before its table).
    None where that is no such table."""
    if instruction.flow not in (dis.FLOW_JUMP, dis.FLOW_CALL) or not instruction.operands:
        return None
    operand = instruction.operands[0]
    if operand.mode != "pc_index":
        return None
    base = (operand.base + operand.disp) & 0xFFFFFF

    def branch(address):
        if not program.in_rom(address) or address & 1:
            return None
        found = program.decode(address)
        return found if found is not None and found.mnemonic == "bra" and found.flow == dis.FLOW_JUMP else None

    # the first branch: at the base, or within the few bytes after the jump (the table starts after it)
    # (a branch a whole number of strides from the base, the start of the longest run: the short "bra back" right
    # after "jsr (PC,D0.w)" is not the table's)
    best = []
    for first in range(base, base + 10, 2):
        if branch(first) is None or (first - base) % branch(first).length:
            continue
        stride = branch(first).length
        entries = []
        address = first
        while len(entries) < MAX_ENTRIES and branch(address) is not None and branch(address).length == stride:
            entries.append(address)
            address += stride
        if len(entries) > len(best):
            best = entries
    return best if len(best) >= 2 else None


def read_jumps(path):
    """A reference run's indirect jumps (genref --jumps: lines "JUMP TARGET COUNT"): {jump: {targets}}"""
    jumps = {}
    for line in open(path, encoding="ascii"):
        fields = line.split()
        if len(fields) >= 2:
            jumps.setdefault(int(fields[0], 16), set()).add(int(fields[1], 16))
    return jumps


def discover(rom, max_rounds=64, extra_entries=(), traced_jumps=None):
    """The program's code ('traced_jumps': {jump: targets} a reference run took, kept as targets of those jumps
    besides what the rounds resolve: for a jump the code before it does not say enough about, a pointer that a
    record a table names holds, kept on the stack across calls (Rocket Knight Adventures' 008250))"""
    program = rom if isinstance(rom, Program) else Program(rom)
    evaluator = values.Evaluator(program.read8)
    found = Discovery(None)
    traced = {jump: set(targets) for jump, targets in (traced_jumps or {}).items()}
    for jump, targets in traced.items():
        found.dispatch[jump] = sorted(targets)
        found.kinds[jump] = "traced"
    entries = [address for address, _ in program.entries()] + list(extra_entries)
    tried = {}
    settled = False
    for found.rounds in range(1, max_rounds + 1):
        result = analyze(program, entries, found.dispatch)
        found.result = result
        code_bytes = result.code_bytes()
        inside = set()
        for address, instruction in result.instructions.items():
            inside.update(range(address + 1, address + instruction.length))
        code = {"bytes": code_bytes, "inside": inside, "starts": set(result.instructions),
                "refs": references(result), "pc_refs": references(result, relative_only=True)}
        preds = predecessors(result)
        resolver = Resolver(program, evaluator, result, preds, found.dispatch, code)
        changed = False
        # a code address the program writes into the stack, where a return (RTS, RTE) will take it: Sonic 3's
        # vertical blank puts "move.l #$1D0C, ($42,A7)" over the return address of the code it interrupted
        for address, instruction in result.instructions.items():
            operands = instruction.operands
            if instruction.mnemonic == "move" and instruction.size == "l" and len(operands) == 2 \
                    and operands[0].mode == "immediate" and operands[1].mode in ("disp", "predec", "indirect") \
                    and operands[1].reg == "A7":
                value = operands[0].value & 0xFFFFFF
                # (as code all the way to its first jump or return: a C compiler pushes its constant arguments
                # with the same instruction, Sonic Spinball's data addresses pushed for a call, 0124F8 at 0E5BD2)
                if value not in entries and program.plausible(value) and program.runs_as_code(value, limit=None):
                    entries.append(value)
                    changed = True
        # a continuation pushed for the RTS of the code that follows ("pea continuation", pushed_continuation)
        for address, instruction in list(result.instructions.items()):
            if instruction.mnemonic == "pea":
                back = pushed_continuation(program, result.instructions, address)
                if back is not None and back not in entries:
                    entries.append(back)
                    changed = True
        # a vector into the work RAM, where the program puts "jmp handler" (Sonic 3's FFFFF0 and FFFFF6): the handlers
        # are the code addresses it stores in the jump's long, two bytes past the vector's target
        for target, _ in program.ram_vectors():
            for handler in resolver.stored_longs((target + 2) & 0xFFFFFF):
                if program.plausible(handler) and handler not in entries:
                    entries.append(handler)
                    found.ram_handlers.setdefault(target, set()).add(handler)
                    changed = True
        candidates = sorted(result.indirect)
        # a jump or call into a table of branches, "jsr (PC,D0.w)" over "bra mode_0; bra mode_1; ...": each entry
        # the jump reaches is one of the table's branches (Moonwalker's game modes at 000366)
        for jump in candidates:
            instruction = result.instructions[jump]
            targets = branch_table(program, instruction)
            if targets and not set(targets) <= set(found.dispatch.get(jump, ())):
                found.dispatch[jump] = sorted(set(found.dispatch.get(jump, ())) | set(targets))
                found.kinds.setdefault(jump, "branch table")
                found.unresolved.pop(jump, None)
                changed = True
        for address, instruction in result.instructions.items():
            if instruction.mnemonic in ("rts", "rtr") and address not in result.indirect:
                candidates.append(address)
        for jump in candidates:
            chain, at_entry = window(result, preds, jump)
            signature = (tuple(chain), at_entry, len(code_bytes))
            if tried.get(jump) == signature:
                continue
            tried[jump] = signature
            instruction = result.instructions[jump]
            if instruction.flow == dis.FLOW_RETURN:
                pushes = any(op.mode == "predec" and op.reg == "A7" or result.instructions[a].mnemonic == "pea"
                             for a in chain[:-1] for op in result.instructions[a].operands[-1:])
                if not pushes:
                    continue
            resolver.budget = BUDGET
            ran, target = resolver.run(chain, at_entry)
            if not ran or target is None:
                if jump not in traced:
                    found.unresolved[jump] = "the window does not run"
                continue
            targets, kinds = resolver.targets(target, chain, at_entry)
            if instruction.flow == dis.FLOW_RETURN:
                targets = [t for t in targets if t != 0]
            if not targets:
                if instruction.flow != dis.FLOW_RETURN and jump not in traced:
                    found.unresolved[jump] = f"target {target!r}"
                continue
            before = set(found.dispatch.get(jump, ()))
            after = (set(targets) if settled else before | set(targets)) | traced.get(jump, set())
            if after != before:
                found.dispatch[jump] = sorted(after)
                found.kinds[jump] = "+".join(sorted(kinds))
                found.unresolved.pop(jump, None)
                changed = True
        if not changed and settled:
            break
        if not changed:
            settled = True
            tried.clear()
    for jump in found.dispatch:
        found.unresolved.pop(jump, None)
    return found
