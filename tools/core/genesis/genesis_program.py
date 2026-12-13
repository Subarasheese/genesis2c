"""
Name:        genesis_program.py
Description: a Mega Drive game's 68000 program as the 68000's writer (m68000/decompile.py) takes it: the functions
             of what the code discovery finds (m68000/discover.py), in place of an arcade game's static analysis

Loaded by decompile_genesis.py once the console's profile is in place (the writer reads it when it loads).
"""
import copy
import dataclasses
import os
import re
from pathlib import Path

from decompiler import cpu, dataflow, expressions, stack
from decompiler import emit as decompiler_emit
from v60 import ir
from m68000 import lift
from m68000 import decompile as writer
from m68000 import discover
from m68000 import disassembler as dis
from m68000 import function as functions
import domains
import genesis_emit
import reading
import timed_builder
import translate_68000

VECTORS = range(1, 48)


class Discovered:
    """What the writer asks of an arcade game's analysis, from the discovery: the instructions, the bytes of code,
    where each jump or call through a register or memory goes"""

    def __init__(self, found):
        result = found.result
        # (a jump to what is no code goes nowhere in the walk: the builder stops the C there, timed_builder.py)
        self.dead_jumps = dict(result.dead_jumps)
        self.instructions = {address: dataclasses.replace(instruction, target=None)
                             if address in self.dead_jumps else instruction
                             for address, instruction in result.instructions.items()}
        self.owner = {}
        for address, instruction in result.instructions.items():
            for byte in range(address, address + instruction.length):
                self.owner[byte] = address
        self.dispatch = found.dispatch
        self.effect_reads = set()
        self.computed_values = {}
        self.switch_tables = {}
        # (what the decompiler's data flow asks of the V60's analysis: none of it here)
        self.pointer_writes = []
        self.table_writes = []
        self.pointer_tables = {}
        self.table_targets = {}
        self.jump_tables = {}
        self.preserved = {}
        self.object_fields = {}

    def targets(self, address):
        # (and code the game copied to its RAM, which a reference run saw it call or jump to: Program.ram_calls
        # makes each a function the C runs on the translated instructions, Rock n' Roll Racing's FFB8E6)
        return sorted(t for t in self.dispatch.get(address, ()) if t in self.instructions or t >= 0xE00000)

    def switch_table(self, instruction):
        return None


def frame_builders(instructions, entries):
    """The routines that build their caller's frame (functions.FRAME_BUILDERS, {routine: (first, end, rest)}): they
    pop their return address into an address register ("movea.l (A7)+, A0"), push on the caller's stack (LINK, movem,
    the status register) and push the address back ("move.l A0, -(A7)"), then go on as a routine of their own whose
    "rts" returns to the caller, which ends the frame where it jumps to the shared epilogue (Sonic Spinball's GEMS
    senders' 0F6088). A call to one runs the pushes in the caller, then calls the rest."""
    found = {}
    for entry in sorted(entries):
        instruction = instructions.get(entry)
        popped = re.fullmatch(r"movea\.l\s+\(A7\)\+,\s*(A[0-6])", instruction.text.strip()) if instruction else None
        if not popped:
            continue
        register = popped.group(1)
        place = entry + instruction.length
        for _ in range(8):
            current = instructions.get(place)
            if current is None or current.flow != dis.FLOW_NORMAL:
                break
            text = " ".join(current.text.split())
            if re.fullmatch(rf"move\.l {register}, -\(A7\)", text):
                if place + current.length in instructions:
                    found[entry] = (entry + instruction.length, place, place + current.length)
                break
            if register in text:
                break       # (the address it holds, used or changed on the way)
            place += current.length
    return found


def hand_made_calls(instructions, targets, image=None):
    """The calls made by hand, a return address pushed and the routine jumped to ("pea (back,PC)" then "bra routine",
    Gunstar Heroes' 001CB2, or "jmp (A0)", Rock n' Roll Racing's 0148B6): ({address of the jump: (routine or None,
    back, None)}, {address of each pea})"""
    entered = {instruction.target & 0xFFFFFF for instruction in instructions.values() if instruction.target is not None}
    calls, pushes = {}, set()
    for address, instruction in instructions.items():
        if instruction.mnemonic != "pea" or instruction.operands[0].mode != "pc_disp":
            continue
        back = functions.key(instruction.operands[0].value)
        if back not in instructions:
            continue
        place = address + instruction.length
        for _ in range(4):
            current = instructions.get(place)
            if current is None or place in entered:
                break
            if current.mnemonic in ("bra", "jmp"):
                routine = None if current.target is None else functions.key(current.target)
                if routine is not None or targets(place):
                    calls[place] = (routine, back, None)
                    pushes.add(address)
                break
            if current.flow != dis.FLOW_NORMAL or "A7" in current.text or current.mnemonic == "pea":
                break
            place += current.length
    # (a continuation pushed for the code that follows: the pea calls it by hand, its RTS goes to the pushed address,
    # discover.pushed_continuation)
    # A drop of the continuation ("addq.l #4,A7" where the routine's stack stands at it) returns as if the routine
    # took it, the caller going on past the drop (m68000/function.py RESUMES): {drop: where the caller goes on},
    # and the pea goes on there too
    rom = discover.Program(bytes(image)) if image is not None else None
    CONTINUATION_DROPS.clear()
    CONTINUATION_RESUMES.clear()
    for address, instruction in instructions.items():
        if instruction.mnemonic != "pea" or address in pushes or rom is None:
            continue
        found = discover.continuation(rom, instructions, address)
        if found is None or found[0] not in instructions:
            continue
        back, drops = found
        calls[address] = ((address + instruction.length) & 0xFFFFFF, back, None)
        for drop in drops:
            past = functions.key(drop + instructions[drop].length)
            CONTINUATION_DROPS[drop] = past
            CONTINUATION_RESUMES.setdefault(address, []).append(past)
    return calls, pushes


CONTINUATION_DROPS = {}       # hand_made_calls: a drop of a pushed continuation -> where the caller goes on
CONTINUATION_RESUMES = {}     # the pea of such a continuation -> those places
functions.CONTINUATION_RESUMES = CONTINUATION_RESUMES    # (the same dict: the function builder's successors)


class Program(functions.Program):
    """The discovered program split into functions (functions.Program's ways, from the discovery)"""

    def __init__(self, image, found):
        self.image = image
        self.missing = {}       # entry -> an address its code runs into that is no instruction
        self.mem = dis.FlatMemory(image)
        self.symbols = {}
        self.analysis = Discovered(found)
        instructions = self.analysis.instructions
        self.handlers = [functions.key(self.mem.r32(4 * vector)) for vector in VECTORS]
        self.register_calls, self.pushed_returns = hand_made_calls(instructions, self.analysis.targets, image)
        self.register_routines = {}
        self.register_returns, self.return_points = set(), set()
        entries = set(found.result.functions)
        entries.update(handler for handler in self.handlers if handler in instructions)
        # the handlers a vector into the work RAM reaches, through the "jmp" the program puts there ({vector: the
        # handlers it stores in the jump}, discover.py)
        self.ram_vectors = {vector: {handler for handler in found.ram_handlers.get(self.handlers[vector - 1], ())
                                     if handler in instructions}
                            for vector in VECTORS if self.handlers[vector - 1] in found.ram_handlers}
        for handlers in self.ram_vectors.values():
            entries.update(handlers)
        for address, targets in found.dispatch.items():
            instruction = instructions.get(address)
            if instruction is not None and instruction.flow in (dis.FLOW_JUMP, dis.FLOW_CALL):
                entries.update(targets)
        # (a routine that builds its caller's frame: functions.FRAME_BUILDERS, the rest of it an entry the calls go to)
        functions.FRAME_BUILDERS = frame_builders(instructions, entries)
        entries.update(routine for routine, *_ in self.register_calls.values() if routine is not None)
        entries.update(rest for *_, rest in functions.FRAME_BUILDERS.values())
        self.entries = {address for address in entries if address in instructions}
        self.bodies = {entry: self.walk(entry) for entry in sorted(self.entries)}
        covered = set().union(*self.bodies.values())
        self.orphans = sorted(address for address in instructions if address not in covered)
        while True:
            covered = set().union(*self.bodies.values())
            starts = [address for address in self.orphans if address not in covered]
            if not starts:
                break
            self.entries.add(starts[0])
            self.bodies[starts[0]] = self.walk(starts[0])
        self.split_shared_code()
        # code the game calls in its RAM (what it copied there): a function the C runs on the translated
        # instructions of what the RAM holds (translate_68000.py --ram-code), a core stub
        self.ram_calls = {functions.key(instruction.target) for instruction in instructions.values()
                          if instruction.flow in (dis.FLOW_CALL, dis.FLOW_JUMP) and instruction.target is not None
                          and functions.key(instruction.target) >= 0xE00000}
        self.ram_calls |= {target for address, targets in found.dispatch.items() for target in targets
                           if target >= 0xE00000}
        self.entries |= self.ram_calls
        self.names = {entry: f"func_{entry:06X}" for entry in self.entries}
        for entry in self.ram_calls:
            self.names[entry] = f"ram_{entry:06X}"
            self.bodies[entry] = {}     # (none of the ROM's instructions)
        self.unreached = set()
        self.second_entries = {}
        self.inner_entries = {}

    def walk(self, entry):
        """The function's instructions; where its code runs into an address the discovery has no instruction at,
        the walk stops there, and the builder refuses the function (it runs on the translated instructions)"""
        body = {}
        stack = [entry]
        while stack:
            address = stack.pop()
            if address in body or (address != entry and address in self.entries):
                continue
            instruction = self.analysis.instructions.get(address)
            if instruction is None:
                self.missing.setdefault(entry, address)
                continue
            body[address] = instruction
            stack += self.successors(instruction)
        return body


def keeps_supervisor(value, temps=None):
    """Whether a value written to the status register keeps the supervisor bit when it was set: a constant with
    it, the register ANDed with a mask that keeps it, ORed with anything, XORed with a mask without it ('temps':
    the instruction's temporaries, name -> value, followed)"""
    if isinstance(value, ir.Temp) and temps and value.name in temps:
        return keeps_supervisor(temps[value.name], temps)
    if isinstance(value, ir.Const):
        return bool(value.value & lift.SR_S)
    if isinstance(value, ir.Op) and value.name in ("zext", "trunc"):
        return keeps_supervisor(value.args[0], temps)
    if isinstance(value, ir.Op) and value.name in ("and", "or", "xor") and isinstance(value.args[1], ir.Const):
        mask = value.args[1].value
        return value.name == "or" or (value.name == "and") == bool(mask & lift.SR_S)
    return False


def saves_status(instruction):
    """MOVE SR, -(A7): the status register pushed"""
    operands = instruction.operands
    return instruction.mnemonic == "move" and len(operands) == 2 and operands[0].mode == "sr" \
        and operands[1].mode == "predec" and operands[1].reg == "A7"


def restores_status(instruction):
    """MOVE (A7)+, SR: the status register popped"""
    operands = instruction.operands
    return instruction.mnemonic == "move" and len(operands) == 2 and operands[1].mode == "sr" \
        and operands[0].mode == "postinc" and operands[0].reg == "A7"


def puts_back_read_status(instruction, instructions, targets):
    """MOVE Dn, SR whose Dn a MOVE SR, Dn just before it read, in straight code no jump enters and nothing between
    writes Dn: the status register put back as it was (The Lion King's 000F1A-000F1E keeps its flags across a
    MOVEA)"""
    operands = instruction.operands
    if instruction.mnemonic != "move" or len(operands) != 2 or operands[1].mode != "sr" \
            or operands[0].mode != "dreg":
        return False
    number = lift.register(operands[0].reg)
    address = instruction.address
    for _ in range(8):
        if address in targets:
            return False
        before = next((instructions[address - size] for size in range(2, 12, 2)
                       if address - size in instructions
                       and instructions[address - size].length == size), None)
        if before is None or before.flow != dis.FLOW_NORMAL:
            return False
        operands = before.operands
        if before.mnemonic == "move" and len(operands) == 2 and operands[0].mode == "sr" \
                and operands[1].mode == "dreg" and lift.register(operands[1].reg) == number:
            return True
        try:
            lifter = lift.lift(before)
        except lift.Unsupported:
            return False
        if any(isinstance(statement, ir.SetReg) and statement.index == number for statement in lifter.statements):
            return False
        address = before.address
    return False


def always_supervisor(instructions, bodies=()):
    """True when no instruction of the program can leave supervisor mode (the 68000 starts in it): every write
    of the status register keeps the bit, RTE puts back what an exception, taken in supervisor mode, saved, and
    MOVE (A7)+, SR what its function saved with MOVE SR, -(A7) ('bodies': the functions' instructions).
    Then no privileged instruction needs its check (a Mega Drive game seldom has user code)."""
    restoring = set()
    bodies = list(bodies)
    saved = [body for body in bodies if any(saves_status(instruction) for instruction in body.values())]
    for body in bodies if saved else ():
        # (a restore in a function of its own puts back what another saved: Sonic Spinball's lock of the Z80's
        # bus saves SR and returns with it on the stack, and its release pops it; the program saves SR only in
        # supervisor mode, so what it puts back keeps the mode)
        restoring.update(address for address, instruction in body.items() if restores_status(instruction))
    targets = {instruction.target & 0xFFFFFF for instruction in instructions.values()
               if instruction.target is not None}
    for instruction in instructions.values():
        if instruction.mnemonic == "rte" or instruction.address in restoring \
                or puts_back_read_status(instruction, instructions, targets):
            continue
        try:
            lifter = lift.lift(instruction)
        except lift.Unsupported:
            continue
        temps = {}
        for statement in lifter.statements:
            if isinstance(statement, ir.SetTemp):
                temps[statement.temp.name] = statement.value
            if isinstance(statement, ir.Effect) and statement.name == "write_sr" \
                    and not keeps_supervisor(statement.args[0], temps):
                print(f"  {instruction.address:06X}  {instruction.text} may leave supervisor mode")
                return False
    return True


def transferred_to(built):
    """The entries some function reaches by a tail call (a branch, a jump, a switch's case)"""
    found = set()
    for function in built.values():
        for block in function.blocks.values():
            if isinstance(block.end, ir.TailCall):
                found.add(block.end.target)
    return found


def called_entries(program):
    """The entries a call reaches (BSR, JSR, a call through a register or memory), and the vectors' handlers"""
    found = set(program.handlers)
    for address, instruction in program.analysis.instructions.items():
        if instruction.flow == dis.FLOW_CALL:
            found.update([functions.key(instruction.target)] if instruction.target is not None
                         else program.analysis.targets(address))
    for address, (routine, *_) in program.register_calls.items():
        found.update([routine] if routine is not None else program.analysis.targets(address))
    return found


CORE_REGISTERS = tuple(range(16))


def core_stub(entry, name):
    """A function the decompiler refuses (its stack, which the C does not have, decides where it goes): the
    runtime runs it on the 68000's translated instructions (translate_68000.py), with the registers and flags the C
    has, and hands back what it leaves in them"""
    function = functions.Function(entry, name)
    args = (ir.const(entry, 32),) + tuple(ir.Reg(index, 32) for index in CORE_REGISTERS if index != lift.SP) \
        + tuple(ir.Flag(flag) for flag in lift.FLAGS)
    statements = [ir.Effect("core_call", args)]
    statements += [ir.SetReg(index, ir.op("helper:core_register", (ir.const(index, 8),), 32))
                   for index in CORE_REGISTERS if index != lift.SP]
    statements += [ir.SetFlag(flag, ir.op("helper:core_flag", (ir.const(number, 8),), 1))
                   for number, flag in enumerate(lift.FLAGS)]
    block = functions.Block(entry, statements, ir.Return())
    for statement in statements + [block.end]:
        statement.origin = entry
    function.on_core = True     # (decompiler/stack.py's CORE_TARGETS)
    function.blocks[entry] = block
    return function


def struct_arrays(instructions):
    """The work RAM's arrays of structures, from the loops that walk them: "lea BASE,An; moveq #C,Dk; L: ...
    lea SIZE(An),An ... dbf Dk,L" walks C+1 structures of SIZE bytes from BASE. Loops of one size whose ranges
    overlap walk one array (a loop over one field of each: Rocket Knight Adventures' "lea $C318.w,a0" in its objects
    from FFC000): it starts at the lowest base and ends at the highest end. [(name, base, size, count)]: object_XXXX
    for an array whose loop calls through a register (the objects' routines), record_XXXX for others.
    Only how accesses read: OBJECT(a0)->unk_0C for mem_read16(a0 + 0xC)."""
    order = sorted(instructions)
    index = {address: number for number, address in enumerate(order)}
    walked = []         # (base, size, count, calls)
    for address in order:
        loop = instructions[address]
        if not loop.mnemonic.startswith("db") or loop.target is None or loop.target > address \
                or loop.target not in index:
            continue
        counter = loop.operands[0].reg
        body = [instructions[place] for place in order[index[loop.target]:index[address]]]
        steps = {}
        for instruction in body:
            operands = instruction.operands
            if len(operands) != 2 or operands[1].mode != "areg":
                continue
            register = operands[1].reg
            if instruction.mnemonic == "lea" and operands[0].mode == "disp" and operands[0].reg == register:
                steps.setdefault(register, []).append(operands[0].disp)
            elif instruction.mnemonic in ("adda", "addq", "add") and operands[0].mode in ("immediate", "quick"):
                steps.setdefault(register, []).append(operands[0].value)
            else:
                steps.setdefault(register, []).append(None)
        calls = any(instruction.flow == dis.FLOW_CALL and instruction.target is None for instruction in body)
        bases, count = {}, None
        for place in reversed(order[max(0, index[loop.target] - 12):index[loop.target]]):
            instruction = instructions[place]
            if instruction.flow in (dis.FLOW_JUMP, dis.FLOW_RETURN):
                break
            operands = instruction.operands
            if len(operands) != 2:
                continue
            if operands[1].mode == "areg" and operands[1].reg not in bases and instruction.mnemonic in ("lea", "movea") \
                    and operands[0].mode in ("abs_short", "abs_long"):
                bases[operands[1].reg] = operands[0].value & 0xFFFFFF
            elif operands[1].mode == "areg":
                bases.setdefault(operands[1].reg, None)
            if count is None and operands[1].mode == "dreg" and operands[1].reg == counter \
                    and instruction.mnemonic in ("moveq", "move") and operands[0].mode in ("immediate", "quick"):
                count = (operands[0].value & 0xFFFF) + 1
        for register, step in steps.items():
            base = bases.get(register)
            if len(step) == 1 and step[0] and 8 <= step[0] <= 0x200 and base is not None and base >= 0xFF0000 \
                    and count and count >= 4:
                walked.append((base, step[0], count, calls))
    arrays = []
    for size in sorted({size for _, size, _, _ in walked}):
        ranges = sorted((base, base + size * count, calls) for base, each, count, calls in walked if each == size)
        clusters = []
        for start, end, calls in ranges:
            if clusters and start < clusters[-1][1]:
                clusters[-1][1] = max(clusters[-1][1], end)
                clusters[-1][2] |= calls
            else:
                clusters.append([start, end, calls])
        for start, end, calls in clusters:
            arrays.append((start, size, (end - start) // size, calls))
    # (two sizes over the same bytes: the one that covers more, the other a loop over a part of it)
    arrays.sort(key=lambda array: -array[1] * array[2])
    kept = []
    for array in arrays:
        if not any(other[0] < array[0] + array[1] * array[2] and array[0] < other[0] + other[1] * other[2]
                   for other in kept):
            kept.append(array)
    kept.sort()
    return [(f"{'object' if calls else 'record'}_{base & 0xFFFF:04X}", base, size, count)
            for base, size, count, calls in kept]


RESUME = 34     # a register the 68000 does not have: where the caller goes on, set by a routine that drops its own
                # return address and jumps into its caller (m68000/function.py RESUMES), 0 on its other ways out


def drops_return_address(instruction):
    """addq.l #4,A7 or lea 4(A7),A7: the 4 bytes at the top of the stack dropped"""
    operands = instruction.operands
    if len(operands) != 2 or operands[1].mode != "areg" or operands[1].reg != "A7":
        return False
    if instruction.mnemonic in ("addq", "adda", "add") and instruction.size == "l":
        return operands[0].mode in ("quick", "immediate") and operands[0].value == 4
    return instruction.mnemonic == "lea" and operands[0].mode == "disp" and operands[0].reg == "A7" \
        and operands[0].disp == 4


def resume_points(program):
    """The jumps that follow a drop of the return address ("addq.l #4,A7; bra X") in routines that calls reach:
    {the jump: X}. Whether the routine's stack stands at its return address there, and whether every caller has X,
    the stack pass and link_resumes check."""
    instructions = program.analysis.instructions
    ending = {address + instruction.length: instruction for address, instruction in instructions.items()}
    found = {}
    for address, instruction in instructions.items():
        if not (instruction.mnemonic == "bra" or instruction.mnemonic == "jmp" and instruction.target is not None):
            continue
        before = ending.get(address)
        if before is not None and drops_return_address(before):
            found[address] = functions.key(instruction.target)
    found.update(CONTINUATION_DROPS)    # (a pushed continuation dropped: hand_made_calls)
    return found


def call_targets(call):
    return [call.target] if call.target is not None else list(call.choices)


def link_resumes(built):
    """A call of a routine that may go on in its caller elsewhere (a return with 'resume', or a tail call of such a
    routine) is followed by a branch to that place, a block of the caller, when RESUME says so; the routine sets
    RESUME to 0 on its other ways out. Returns the entries of the callers that do not have the place (their calls
    cannot be written so)."""
    resumes = {}
    for entry, function in built.items():
        places = {block.end.resume for block in function.blocks.values()
                  if isinstance(block.end, ir.Return) and getattr(block.end, "resume", None) is not None}
        if places:
            resumes[entry] = places
    changed = True
    while changed:
        changed = False
        for entry, function in built.items():
            places = set(resumes.get(entry, ()))
            for block in function.blocks.values():
                if isinstance(block.end, ir.TailCall):
                    places |= resumes.get(ir.function_of(block.end.target), set())
            if places != resumes.get(entry, set()):
                resumes[entry] = places
                changed = True
    if not resumes:
        return set()
    for entry, places in resumes.items():
        function = built[entry]
        for block in function.blocks.values():
            end = block.end
            if isinstance(end, ir.Return) and getattr(end, "resume", None) is None \
                    or isinstance(end, ir.TailCall) and ir.function_of(end.target) not in resumes:
                clear = ir.SetReg(RESUME, ir.const(0, 32))
                clear.origin = getattr(end, "origin", None)
                block.statements.append(clear)
    refused = set()
    for entry, function in built.items():
        pending = list(function.blocks)
        while pending:
            label = pending.pop()
            block = function.blocks[label]
            found = next((index for index, statement in enumerate(block.statements) if isinstance(statement, ir.Call)
                          and any(ir.function_of(target) in resumes for target in call_targets(statement))), None)
            if found is None:
                continue
            call = block.statements[found]
            places = sorted(set().union(*(resumes.get(ir.function_of(target), set())
                                          for target in call_targets(call))))
            if any(place not in function.blocks for place in places):
                refused.add(entry)
                break
            origin = getattr(call, "origin", None)
            rest = type(block)(("after", label, found), block.statements[found + 1:], block.end)
            before = block.statements[:found]
            if not all(ir.function_of(target) in resumes for target in call_targets(call)):
                clear = ir.SetReg(RESUME, ir.const(0, 32))     # (a target that does not say)
                clear.origin = origin
                before.append(clear)
            block.statements = before + [call]
            following = rest.label
            for number, place in enumerate(reversed(places)):
                test = type(block)(("resume", label, found, number), [], ir.Branch(
                    ir.op("eq", (ir.Reg(RESUME, 32), ir.const(place, 32)), 1), place, following))
                test.end.origin = origin
                function.blocks[test.label] = test
                following = test.label
            block.end = ir.Goto(following)
            block.end.origin = origin
            function.blocks[rest.label] = rest
            pending.append(rest.label)
    return refused


def stopping_stub(entry, name):
    """A function the C cannot run as a call (a tail that pops what the code that branched to it saved): the call
    stops the program, saying where it went (invalid_call)"""
    function = functions.Function(entry, name)
    block = functions.Block(entry, [ir.Effect("invalid_call", (ir.const(entry, 32),))], ir.Return())
    for statement in block.statements + [block.end]:
        statement.origin = entry
    function.blocks[entry] = block
    return function


def reads_above(function):
    """True when a function that goes back past its caller (stack.link_caller_exits) reads what it pops there: it
    does not drop return addresses but takes back what the code that went to it saved (registers, the end of an
    interrupt's handler), and is a tail of that code (SHARED_TAILS)"""
    if not getattr(function, "exits_caller", False):
        return False
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            if isinstance(statement, ir.Effect) and statement.name in stack.REAL_STACK_EFFECTS:
                continue
            for value in ir.statement_expressions(statement):
                if any(isinstance(node, ir.Stack) and node.offset >= 0 for node in ir.walk(value)):
                    return True
    return False


REDIRECTS = set()       # (the places a handler has the interrupted code go on at: frame_writes)


def frame_writes(function):
    """The constants a function writes over its caller's stack far enough up to be an exception's frame (Sonic 3's
    001BF0, called by the vertical blank, whose RTE then goes there), or None"""
    found = None
    for block in function.blocks.values():
        for statement in block.statements:
            value, offset = None, None
            if isinstance(statement, ir.SetStack):
                value, offset = statement.value, statement.offset
            elif isinstance(statement, ir.Store) and isinstance(statement.address, ir.Op) \
                    and statement.address.name == "stack_address" and statement.address.args[0].value < 0x80000000:
                value, offset = statement.value, statement.address.args[0].value
            if offset is not None and offset >= stack.EXCEPTION_FRAME:
                found = found or set()
                if isinstance(value, ir.Const):
                    found.add(value.value & 0xFFFFFF)
    return found


def goes_back_in(function):
    return any(isinstance(statement, ir.Effect) and statement.name == "return_from_exception"
               for block in function.blocks.values() for statement in block.statements)


def reads_return_address(function):
    """Whether a function, its stack followed, reads the slot of its own return address"""
    return any(isinstance(node, ir.Stack) and node.offset == 0 and node.bits == 32
               for block in function.blocks.values() for statement in block.statements + [block.end]
               if not (isinstance(statement, ir.Effect) and statement.name in stack.REAL_STACK_EFFECTS)
               for value in ir.statement_expressions(statement) for node in ir.walk(value))


def build_functions(program):
    """The functions built and checked by the stack pass: an entry other functions branch or jump to whose own
    stack goes past where it started (it pops what the function that went there pushed: the end of an interrupt
    handler, of a routine that saved registers) becomes blocks of each of them instead (the writer's SHARED_TAILS),
    and stays a function of its own only where a call reaches it. Returns (built, failures)."""
    tails = set()
    refused_resumes = set()
    while True:
        functions.SHARED_TAILS = frozenset(tails)
        builder = timed_builder.TimedBuilder(program)
        # (a compiler's "addq.l #4,A7; bra" takes back a call's arguments, never its return address)
        functions.RESUMES = {} if stack.REAL_STACK else {
            jump: place for jump, place in resume_points(program).items() if jump not in refused_resumes}
        functions.RESUME_REGISTER = RESUME
        functions.UNKNOWN_CALLS_STOP = True
        built, failures = {}, []
        called = called_entries(program)
        for entry in sorted(program.entries):
            if entry in tails and entry not in called:
                continue        # (only blocks of the functions that go there)
            if entry in program.ram_calls:
                built[entry] = core_stub(entry, program.names[entry])
                continue
            try:
                built[entry] = builder.build(entry)
            except lift.Unsupported as problem:
                failures.append((entry, str(problem)))
        refused = link_resumes(built)
        if refused:
            # (a caller without the place: those routines' jumps stay jumps, and all is built again)
            before = len(refused_resumes)
            for entry in refused:
                for statement in (s for block in built[entry].blocks.values() for s in block.statements):
                    if isinstance(statement, ir.Call):
                        for target in call_targets(statement):
                            callee = built.get(ir.function_of(target))
                            if callee is not None:
                                refused_resumes.update(jump for jump in functions.RESUMES
                                                       if jump in program.bodies.get(callee.entry, ()))
            if len(refused_resumes) > before:
                continue
            failures += [(entry, "calls a routine that goes on in it at a place it does not have") for entry in refused]
        popping = set()
        stack.RETURN_READERS = frozenset()
        if stack.REAL_STACK:
            stack.FRAME_READERS = writer.frame_readers(built, stack.FRAME_REGISTERS)
        stack.FRAME_LEAVERS = frozenset()
        stack.COROUTINES = frozenset()
        leavers = set()
        needs_frames = False
        readers = set()     # (the functions that read their return address: stack.RETURN_READERS)
        for entry, function in built.items():
            try:
                analysed = copy.deepcopy(function)
                try:
                    stack.analyse(analysed)
                except stack.EndsCallersFrame:
                    # (a call reaches it: it returns from the function that calls it, whose frame it ends)
                    if not stack.REAL_STACK or entry not in called:
                        raise
                    stack.FRAME_LEAVERS = frozenset(leavers | {entry})
                    analysed = copy.deepcopy(function)
                    stack.analyse(analysed)
                    leavers.add(entry)
                except stack.StackError as problem:
                    if "returns with SP -6" not in str(problem) \
                            or not goes_back_in(function):
                        raise
                    # (it goes on where an interrupt's handler stopped it: stack.COROUTINES)
                    stack.COROUTINES = stack.COROUTINES | {entry}
                    stack.COROUTINE_STATE = tuple(ir.Reg(index, 32) for index in range(15)) \
                        + tuple(ir.Flag(flag) for flag in lift.FLAGS)
                    analysed = copy.deepcopy(function)
                    stack.analyse(analysed)
                redirected = frame_writes(analysed)
                if redirected is not None:
                    REDIRECTS.update(redirected)
                    if not stack.REAL_STACK:
                        stack.REAL_STACK = needs_frames = True
                if reads_above(analysed):
                    popping.add(entry)
                if reads_return_address(analysed):
                    readers.add(entry)
            except stack.StackError as problem:
                # (or ends the LINK frame of the code that branched to it: its tail too)
                if "returns with SP +" in str(problem) or isinstance(problem, stack.EndsCallersFrame):
                    popping.add(entry)
                failures.append((entry, str(problem)))
        # (what the writer could not write, in an earlier run: decompile_genesis.py --core-functions)
        failures += [(entry, f"{program.names[entry]}: the writer cannot say it (it hands its frame to a callee "
                             "that reads it)" if entry in FRAME_LENDERS else
                      f"{program.names[entry]}: the writer cannot say it (it reads its return address or "
                      "writes its caller's stack)") for entry in sorted(CORE_FUNCTIONS & set(built))
                     if all(entry != failed for failed, _ in failures)]
        if needs_frames:
            print("frames:     a routine writes over its interrupt's frame: the stack is kept in memory "
                  "(decompiler/stack.py REAL_STACK)")
            continue
        stack.FRAME_LEAVERS = frozenset(leavers)
        # (a function that jumps to one of them hands it its own return address)
        grown = True
        while grown:
            grown = False
            for entry, function in built.items():
                if entry not in readers and any(isinstance(block.end, ir.TailCall) and ir.function_of(block.end.target)
                                                in readers for block in function.blocks.values()):
                    readers.add(entry)
                    grown = True
        stack.RETURN_READERS = frozenset(readers - {entry for entry, _ in failures})
        for entry in sorted(stack.RETURN_READERS):
            try:
                stack.analyse(copy.deepcopy(built[entry]))
            except stack.StackError as problem:
                failures.append((entry, str(problem) + " (return address)"))
        stack.RETURN_READERS = frozenset(stack.RETURN_READERS - {entry for entry, _ in failures})
        failures += callers_returned_past(built, failures, program.names)
        more = (popping & transferred_to(built)) - tails
        if not more:
            # a tail that a call reaches too (a jump table's entry that a call through the table runs as well): the
            # C cannot run it as a call (it takes back what the code that branched to it saved), so the call runs it
            # on the translated instructions (core_stub)
            # Called, such a tail pops the caller's return address as what was saved: no C does that, and the call
            # stops the program (invalid_call), as a jump the C does not have does (Sonic 1's 000B88, the VBlank
            # routine of index 0, which VBlank itself branches to before its call through the table)
            for entry in sorted(popping & tails & set(built)):
                if all(entry != failed for failed, _ in failures):
                    built[entry] = stopping_stub(entry, program.names[entry])
            for entry, problem in failures:
                # (what runs into no code is data, a table the discovery took for code: a call stops the program)
                built[entry] = (stopping_stub if ": no code at " in problem else
                                core_stub)(entry, program.names[entry])
            return built, failures
        tails |= more


def callers_returned_past(built, failures, names):
    """[(entry, problem)]: the callers of the functions that read their return address (return_address_use), which
    run on the translated instructions. Such a function returns past its caller (Sonic 3's 085AAE keeps its return
    address in the object, to go on there in a later frame, and its RTS goes back to the object loop): the caller
    then runs on the translated instructions too, so that the two share a real stack. A function that jumps to one
    (a tail call) hands it its own return address: its callers too."""
    reading = {entry for entry, problem in failures if "return address" in problem or "caller's stack" in problem}
    calls, jumps = {}, {}
    for entry, function in built.items():
        for block in function.blocks.values():
            for statement in block.statements + [block.end]:
                if isinstance(statement, ir.Call):
                    targets = [statement.target] if statement.target is not None else list(statement.choices or ())
                    for target in targets:
                        calls.setdefault(target, set()).add(entry)
                elif isinstance(statement, ir.TailCall):
                    jumps.setdefault(ir.function_of(statement.target), set()).add(entry)
    passing = set(reading)
    work = list(reading)
    while work:
        for caller in jumps.get(work.pop(), ()):
            if caller not in passing:
                passing.add(caller)
                work.append(caller)
    failed = {entry for entry, _ in failures}
    found = []
    for entry in sorted(passing - failed):
        found.append((entry, f"{names[entry]}: jumps to code that returns past it"))
        failed.add(entry)
    for callee in sorted(passing):
        for caller in sorted(calls.get(callee, ())):
            if caller not in failed:
                found.append((caller, f"{names[caller]}: calls {names[callee]}, which returns past it"))
                failed.add(caller)
    return found


DESCRIPTIONS = {
    "input": "the pads: reading the I/O ports",
    "graphics": "the VDP: its ports, and the buffers its DMA sends to VRAM, CRAM and VSRAM",
    "sound": "the sound: the Z80's side, its bus, the PSG",
    "system": "the board: the reset, the interrupts' handlers, its other registers",
    "game": "the game's own state in work RAM",
}


ROM_INTERRUPT_HANDLERS = writer.interrupt_handlers


def interrupt_handlers(program):
    """The interrupts' handlers: the vectors' in the ROM, and those a vector into the work RAM jumps to"""
    found = set(ROM_INTERRUPT_HANDLERS(program))
    for vector, handlers in program.ram_vectors.items():
        if vector in writer.INTERRUPT_VECTORS:
            found |= handlers
    return sorted(found - CORE_HANDLERS)


# handlers that have no C (decompile_genesis.py --core-handlers): the runtime runs them on the translated
# instructions, with the exception's frame in memory (md_machine.cpp, interrupt_to_c)
CORE_HANDLERS = set()
# functions the writer could not write in an earlier run (decompile_genesis.py --core-functions): they, and the
# callers they return past, run on the translated instructions (core_stub)
CORE_FUNCTIONS = set()
FRAME_LENDERS = set()       # (of those, the ones that only hand their frame to a callee: decompile_genesis.py)


REPORTS = None      # where source_tree says why each function went where it did (DIR_domains.txt)


def source_tree(built, entries, roots):
    """The C's files: a folder for each part of the game the functions belong to (domains.py: input, graphics,
    sound, system, game), FUNCTIONS_PER_FILE to a file in the order of their addresses"""
    import decompile as shared
    reasons = {}
    domain_of = domains.classify({entry: built[entry] for entry in entries}, set(roots), reasons)
    if REPORTS is not None:
        # (why each function is where it is: the accesses it was sorted by)
        REPORTS.write_text("# the DMA's buffers in work RAM: " + " ".join(f"{first:06X}-{last:06X}" for first, last
                                                                       in reasons["buffers"]) + "\n"
                           + "".join(f"{entry:06X} {domain_of[entry]:8} {reasons.get(entry, '')}\n"
                                     for entry in sorted(entries)), encoding="ascii")
    print("domains:    " + ", ".join(f"{domain} {sum(1 for entry in entries if domain_of[entry] == domain)}"
                                     for domain in domains.DOMAINS), flush=True)
    files = []
    for domain in domains.DOMAINS:
        mine = sorted(entry for entry in entries if domain_of[entry] == domain)
        for number, first in enumerate(range(0, len(mine), shared.FUNCTIONS_PER_FILE)):
            files.append((f"{domain}/{domain}_{number:02}", f"{DESCRIPTIONS[domain]}, part {number:02} (in the order of "
                          "their 68000 addresses)", mine[first:first + shared.FUNCTIONS_PER_FILE]))
    return files


def use_profile():
    """The 68000's profile for the decompiler, with what a Mega Drive game adds: the count of levels a call went back
    past its caller (stack.LEFT_CALLER), and the lazy model's block starts, where an interrupt's handler may run"""
    profile = cpu.current
    cpu.use(dataclasses.replace(
        profile, registers=profile.registers + (stack.LEFT_CALLER, RESUME, stack.RETURN_ADDRESS,
                                                  stack.SP_VARIABLE),
        register_bits={**profile.register_bits, stack.LEFT_CALLER: 8, RESUME: 32, stack.RETURN_ADDRESS: 32,
                       stack.SP_VARIABLE: 32},
        register_names={**profile.register_names, stack.LEFT_CALLER: "left_caller", RESUME: "resume_at",
                        stack.RETURN_ADDRESS: "return_address", stack.SP_VARIABLE: "sp"},
        variable_names={**profile.variable_names, stack.LEFT_CALLER: "left_caller", RESUME: "resume_at",
                        stack.RETURN_ADDRESS: "return_address", stack.SP_VARIABLE: "sp"},
        interrupt_effects=profile.interrupt_effects + ("md_block",)))
    expressions.FLAG_KEEPING_EFFECTS = {"md_block", "cycles"} | stack.REAL_STACK_EFFECTS


# a game compiled from C makes its functions' frames with LINK: this many of them and it is one (Sonic Spinball has
# 80; Rock n' Roll Racing, assembly with some compiled routines, 4)
COMPILED_LINKS = 4


def compiled(instructions):
    """Whether the game was compiled from C: GENESIS_REAL_STACK=1 or 0 says so in place of its LINKs"""
    said = os.environ.get("GENESIS_REAL_STACK")
    links = sum(1 for instruction in instructions.values() if instruction.mnemonic == "link")
    return said != "0" if said else links >= COMPILED_LINKS


def file_header(name, description):
    """The header of a file the writer makes (in place of an arcade game's project header)"""
    return ("/*\n"
            f" * {name}: {description}\n"
            " *\n"
            " * Decompiled from the game's ROM by tools/core/genesis/decompile_genesis.py: the game's code, which must\n"
            " * not be shared. The names are the writer's own where nothing names the code.\n"
            " */\n")


FAR = 0x40      # (bytes past a table of branches that a jump into it may still reach: the last one's code, in place)


def drop_far_targets(found, traced):
    """A jump into the table of branches that follows it ("jmp ($2,PC,D2.w)" over "bra a; bra b; bra c") goes to one
    of them, or to code in place right after: an offset some other routine keeps in the same variable (Sonic 3's
    EED2) says nothing of it. The targets far past the table that no run saw go"""
    instructions = found.result.instructions
    for jump, targets in found.dispatch.items():
        instruction = instructions.get(jump)
        if instruction is None or instruction.flow != dis.FLOW_JUMP or not targets:
            continue
        end = jump + instruction.length
        branches = 0
        while end in instructions and instructions[end].mnemonic == "bra":
            end += instructions[end].length
            branches += 1
        if branches < 2 or min(targets) != jump + instruction.length:
            continue
        found.dispatch[jump] = [target for target in targets if target <= end + FAR or target in traced.get(jump, ())]


def ram_handler_registers(program, path):
    """The registers the code in the RAM that an interrupt's vector goes to names, straight on from its start (genref
    --ram-code's file, what a run saw there)"""
    seen = {}
    if path.exists():
        for address, _, instruction in translate_68000.ram_code(path):
            seen.setdefault(address, []).append(instruction)
    found = set()
    for vector in VECTORS:
        work, done = [program.handlers[vector - 1]], set()
        while work:
            address = work.pop()
            if address in done or address < 0xE00000:
                continue
            done.add(address)
            for instruction in seen.get(address, ()):
                found |= {int(number) + (8 if bank == "A" else 0)
                          for bank, number in re.findall(r"\b([DA])([0-7])\b", instruction.text)}
                if instruction.flow == dis.FLOW_NORMAL:
                    work.append(address + instruction.length)
    return frozenset(found - {lift.SP})


def written_ram_code(program, path):
    """The routines the game put in its RAM that the run saw as one code each (genref --ram-code's file, beside the
    jumps), straight to their RTS: functions with those instructions, in C as the others. The addresses of their
    instructions, each the start of a block of the lazy model (the RAM's code has no blocks of its own)"""
    if not path.exists():
        return set()
    seen = {}
    for address, _, instruction in translate_68000.ram_code(path):
        seen.setdefault(address, []).append(instruction)
    starts = set()
    for entry in sorted(program.ram_calls):
        body, address = {}, entry
        while len(seen.get(address, ())) == 1:
            instruction = seen[address][0]
            body[address] = instruction
            if instruction.flow != dis.FLOW_NORMAL:
                break
            address += instruction.length
        if body and body[max(body)].mnemonic == "rts":
            program.ram_calls.discard(entry)
            program.bodies[entry] = body
            starts |= set(body)
    return starts


def run(rom, options):
    writer.configure()
    use_profile()
    genesis_emit.install()
    decompiler_emit.STACK_ADDRESS_VALUES = True
    # (a jump through a table to an entry the C does not have stops the program, saying where it was going: a
    # switch without the case would go round its loop for ever, Moonwalker's game modes)
    decompiler_emit.CHECKED_JUMPS = True
    # (0xFFFFE000, the short form of the work RAM's 0xFFE000, by name: SHORT_ADDRESS(OBJECT_E000_ADDRESS(0)))
    decompiler_emit.SHORT_ADDRESSES = True
    traced = discover.read_jumps(options.jumps) if options.jumps else None
    found = discover.discover(rom, traced_jumps=traced)
    if traced:
        alone = discover.discover(rom).dispatch      # (what the ROM alone gives: the trace's part, to say)
        only = sorted((jump, target) for jump, targets in traced.items() for target in targets
                      if target not in alone.get(jump, ()))
        print(f"traced:     {sum(len(t) for t in traced.values())} targets of {len(traced)} jumps in "
              f"{options.jumps.name}, {len(only)} that the ROM alone does not give: "
              + " ".join(f"{jump:06X}->{target:06X}" for jump, target in only[:8]))
    drop_far_targets(found, traced or {})
    stack.REAL_STACK = not options.untimed and compiled(found.result.instructions)
    if stack.REAL_STACK:
        stack.FOLLOWED_SP = True
        print("compiled:   the 68000's stack is kept in memory (decompiler/stack.py REAL_STACK)")
    program = Program(rom, found)
    lazy_leaders = translate_68000.leaders(found.result, found)
    if options.jumps:
        lazy_leaders = set(lazy_leaders) | written_ram_code(program, Path(options.jumps).with_name("ram_code.txt"))
        dataflow.RAM_HANDLER_REGISTERS = ram_handler_registers(program, Path(options.jumps).with_name("ram_code.txt"))
        if dataflow.RAM_HANDLER_REGISTERS:
            print("interrupts: the code in the RAM a vector goes to reads registers "
                  + ", ".join(f"{'DA'[number >> 3]}{number & 7}" for number in sorted(dataflow.RAM_HANDLER_REGISTERS)))
    timed_builder.TimedBuilder.lazy_leaders = frozenset(lazy_leaders)
    timed_builder.TimedBuilder.timed = not options.untimed
    if options.leaders:
        with open(options.leaders, "w") as out:
            for address in sorted(program.analysis.instructions):
                out.write(f"{address:06X} {'L' if address in lazy_leaders else '-'}\n")
    if always_supervisor(program.analysis.instructions, program.bodies.values()):
        functions.Builder.supervisor = lambda self, address: True
    print(f"analysis:   {len(program.entries)} functions, {len(program.analysis.instructions)} instructions")
    CORE_FUNCTIONS.update(getattr(options, "core_functions", ()))
    FRAME_LENDERS.update(getattr(options, "frame_lenders", ()))
    built, failures = build_functions(program)
    # (an interrupt's handler that runs on the translated instructions, as a function that returns past it: no C
    # handler, the runtime takes the interrupt on the core, as for --core-handlers)
    CORE_HANDLERS.update(set(interrupt_handlers(program)) & {entry for entry, _ in failures})
    print(f"functions:  {len(built)}, {len(functions.SHARED_TAILS)} shared tails")
    print(f"problems:   {len(failures)}")
    for entry, problem in failures[:40]:
        print(f"  {entry:06X}  {problem}")
    if options.check:
        return 1 if failures else 0
    out = options.out
    out.mkdir(parents=True, exist_ok=True)
    arrays = struct_arrays(program.analysis.instructions)
    import game_profile
    game_profile.STRUCT_ARRAYS = {name: (base, count) for name, base, _, count in arrays}
    print(f"structures: {len(arrays)} arrays the loops walk: "
          + ", ".join(f"{name} ({count} of {size:#x})" for name, _, size, count in arrays[:8]))
    symbols = out.parent / (out.name + "_symbols.txt")
    symbols.write_text(options.symbols_text + "".join(f"struct {name} {size:X}\n" for name, _, size, _ in arrays))
    writer.SYMBOLS = symbols
    writer.REPORTS = out.parent / (out.name + "_reports")
    writer.build_functions = lambda program: (built, [])
    writer.file_header = file_header
    analyse = writer.analyse

    def analysed(program, functions_built):
        flow = analyse(program, functions_built)
        if sum(timed_builder.branch_cycles(function) for function in functions_built.values()):
            flow.reset()
            flow.solve()
        return flow
    writer.analyse = analysed
    # (the runtime calls the reset's and the interrupts' handlers; an exception's is called by the C that takes it)
    # (a vector into the RAM, code the game puts there, has no C: the runtime stops if it is taken)
    writer.interrupt_handlers = interrupt_handlers
    writer.runtime_handlers = lambda program: [handler for handler in [program.handlers[0]]
                                               + writer.interrupt_handlers(program)
                                               + (sorted(REDIRECTS) if stack.COROUTINES else [])
                                               if handler in program.entries]
    writer.SOURCE_TREE = source_tree
    CORE_HANDLERS.update(getattr(options, "core_handlers", ()))
    if CORE_HANDLERS:
        print("on the translated instructions: the handlers at "
              + " ".join(f"{handler:06X}" for handler in sorted(CORE_HANDLERS)))
    global REPORTS
    REPORTS = out.parent / (out.name + "_domains.txt")
    result = writer.write_c(program, out)
    if not options.untimed:
        # (the C as one reads it, its timing in a sidecar beside each file, which the builds merge back)
        print(f"timing: {reading.split_directory(out)} lines in the sidecars (NAME.timing)", flush=True)
    return result
