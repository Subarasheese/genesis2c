"""
Name:        timed_builder.py
Description: the 68000's function builder (m68000/function.py) with the lazy model's timing in the IR, so that the C
             keeps the reference's time (genref --lazy with the same leaders)

The lazy model (genesis/runtime/md_machine.cpp) counts the 68000's time at instruction starts: an access to the
board's registers (0x400000-0xDFFFFF) sees the cycles of every instruction before the one it is in, and the board
catches up and takes an interrupt only where a block starts (leaders.txt). The IR says so with two effects:

    md_block(address)    where a block of the lazy model starts: the board catches up, an interrupt may be taken
    cycles(n)            the cycles of the instructions before it, n a constant or an expression of the code's values
                         (a branch taken or not, a shift's count, a multiplier's bits, a division's operands)

Each instruction's cycles come after what it does (before a call: the callee's time comes after it), then
flush() sums them, block by block, and puts their sum only where the time is needed: before an access that may reach
the board, a call, an effect, and at the block's end. An access is known not to reach the board when its address
is a constant outside the board's range or a place on the stack.
"""
from v60 import ir
from m68000 import function as functions
from m68000 import lift, timing

TIME_FREE = frozenset({"write_sr", "return_from_exception", "read", "cycles"})


def const(value):
    return ir.const(value, 32)


def select(condition, when_true, when_false):
    if isinstance(when_true, int):
        when_true = const(when_true)
    if isinstance(when_false, int):
        when_false = const(when_false)
    return ir.op("select", (condition, when_true, when_false), 32)


def widened(value):
    return value if value.bits == 32 else ir.zext(value, 32)


class TimedBuilder(functions.Builder):
    lazy_leaders = frozenset()      # the lazy model's block starts (set by the driver)
    timed = True                    # False: no timing at all (the clean view, for reading)

    def lift(self, function, block, instruction):
        before = len(block.statements)
        dead = getattr(self.analysis, "dead_jumps", {}).get(instruction.address)
        if dead is not None and instruction.mnemonic == "bra":
            # (a BRA to what is no code has no target to lift: The Lion King's data read as code; the C stops
            # there before it, as below)
            block.statements.append(ir.Effect("invalid_jump", (const(dead),)))
            block.end = ir.Return()
            block.end.origin = instruction.address
            block.end.unreached = True
            return None
        ended = self.timed_lift(function, block, instruction)
        # the stack pointer set to a constant (the reset's "lea $FE00.w, A7"): the C has no A7, and tells the
        # runtime where the game's stack is (set_stack), for the stacks of what it runs on the translated
        # instructions (md_machine.cpp core_call)
        for statement in block.statements[before:]:
            if isinstance(statement, ir.SetReg) and statement.index == lift.SP \
                    and isinstance(statement.value, ir.Const):
                block.statements.append(ir.Effect("set_stack", (const(statement.value.value & 0xFFFFFF),)))
                break
        if dead is not None:
            # a jump to what is no code (the discovery's dead_jumps): the C stops there, as for a jump it does not
            # have
            block.statements.append(ir.Effect("invalid_jump", (const(dead),)))
            block.end = ir.Return()
            block.end.origin = instruction.address
            block.end.unreached = True
            return ended
        if isinstance(block.end, ir.ComputedJump):
            # a jump whose targets neither the ROM nor a run gives (code the run did not reach): the C stops
            # there, saying where it was going (invalid_jump), the way the runtime stops for a jump it does not have
            block.statements.append(ir.Effect("invalid_jump", (block.end.address,)))
            block.end = ir.Return()
            block.end.origin = instruction.address
            block.end.unreached = True
        return ended

    def frame_builder_call(self, function, block, instruction):
        """A call of a routine that builds its caller's frame (functions.FRAME_BUILDERS) with the 68000's time: the
        call's, the routine's block and the cycles of its "movea.l (A7)+, A0", the pushes it makes in the caller
        (timed as any instruction), the cycles of its "move.l A0, -(A7)", then the call of the rest"""
        target = instruction.target
        first, end, rest = functions.FRAME_BUILDERS[target]
        routine = self.program.bodies[target]

        def plain_cycles(step):
            model = timing.timing(step)
            if model is None or model.kind is not None:
                raise lift.Unsupported(f"{step.address:06X}: no plain timing for {step.text}")
            block.statements.append(ir.Effect("cycles", (const(model.cycles),)))
        plain_cycles(instruction)
        if target in self.lazy_leaders:
            block.statements.append(ir.Effect("md_block", (const(target),)))
        plain_cycles(routine[target])
        for place in sorted(routine):
            if first <= place < end:
                ended = self.lift(function, block, routine[place])
                if ended is not None or block.end is not None:
                    raise lift.Unsupported(f"{instruction.address:06X}: the frame builder's {place:06X} ends a block")
        if end in self.lazy_leaders:
            block.statements.append(ir.Effect("md_block", (const(end),)))
        plain_cycles(routine[end])
        block.statements.append(ir.Call(target=functions.key(rest),
                                        return_address=functions.key(instruction.address + instruction.length)))
        return None

    def timed_lift(self, function, block, instruction):
        if not self.timed:
            before = len(block.statements)
            ended = super().lift(function, block, instruction)
            for statement in block.statements[before:]:
                ir.map_statement(statement, system_byte)
            return ended
        address = instruction.address
        if address in self.lazy_leaders:
            block.statements.append(ir.Effect("md_block", (const(address),)))
        if instruction.mnemonic in ("bsr", "jsr") and instruction.target in functions.FRAME_BUILDERS:
            return self.frame_builder_call(function, block, instruction)
        before, extra = len(block.statements), len(self.extra_blocks)
        ended = super().lift(function, block, instruction)
        for statement in block.statements[before:]:
            # (the status register's system byte, the mask and the mode, is the runtime's: status_system())
            ir.map_statement(statement, system_byte)
        added = block.statements[before:]
        made = self.extra_blocks[extra:]
        model = timing.timing(instruction)
        if model is None:
            raise lift.Unsupported(f"{address:06X}: no timing for {instruction.text}")
        temps = {}
        for statement in added + [s for b in made for s in b.statements] \
                + (ended.statements if ended is not None else []):
            if isinstance(statement, ir.SetTemp):
                temps[statement.temp.name.rpartition("_")[2]] = statement.temp

        def temp(role):
            found = temps.get(role)
            if found is None:
                raise lift.Unsupported(f"{address:06X}: no {role} value for the timing of {instruction.text}")
            return found

        def source(role="source"):
            if role in temps:
                return temps[role]
            operand = instruction.operands[0]
            if operand.mode == "immediate":
                return ir.const(operand.value & 0xFFFF, 16)
            raise lift.Unsupported(f"{address:06X}: no {role} value for the timing of {instruction.text}")

        kind = model.kind
        exception = next((b for b in made if isinstance(b.label, tuple) and b.label[0] == "exception"), None)
        if kind == "dbcc":
            counting = next((b for b in made if isinstance(b.label, tuple) and b.label[0] == "count"), block)
            counter = next(s.temp for s in counting.statements
                           if isinstance(s, ir.SetTemp) and s.temp.name == f"t{address:06X}_1_counter")
            expired = ir.op("eq", (counter, ir.const(0xFFFF, 16)), 1)
            counting.statements.append(ir.Effect("cycles", (select(expired, model.expired, model.taken),)))
            if counting is not block:
                effect = ir.Effect("cycles", (select(block.end.condition, model.cycles, 0),))
                effect.arms = (model.cycles, 0)
                block.statements.append(effect)
            return ended
        arms = None     # (when the block's branch is taken, when not): branch_cycles() gives it its final condition
        if kind == "branch":
            cycles = select(block.end.condition, model.taken, model.cycles)
            arms = (model.taken, model.cycles)
        elif kind in (None, "trapv", "chk"):
            cycles = const(model.cycles)
        elif kind == "scc":
            cycles = select(ir.op("ne", (temp("value"), ir.const(0, temp("value").bits)), 1), model.taken,
                            model.cycles)
        elif kind == "shift":
            count = widened(temp("count"))
            cycles = ir.op("add", (const(model.cycles), ir.op("add", (count, count), 32)), 32)
        elif kind == "bit":
            cycles = select(ir.op("ult", (widened(temp("bit")), const(16)), 1), model.cycles, model.taken)
        elif kind in ("mulu", "muls"):
            cycles = ir.op("add", (const(model.cycles), ir.op(f"helper:cycles_{kind}", (source(),), 32)), 32)
        elif kind in ("divu", "divs"):
            cycles = ir.op("add", (const(model.cycles), ir.op(f"helper:cycles_{kind}",
                                                              (temp("dividend"), source("divisor")), 32)), 32)
        else:
            raise lift.Unsupported(f"{address:06X}: no timing kind {kind} for {instruction.text}")
        if exception is not None:
            # the cycles when the exception is taken go before its handler's call, the others on the other way
            condition = block.end.condition
            if kind in ("divu", "divs"):
                taken = const(model.zero)
            elif kind == "chk":
                taken = ir.op("add", (const(model.high), ir.op("helper:cycles_chk", (temp("operand"),
                                                                                    temp("bound")), 32)), 32)
            elif kind == "trapv":
                taken = const(model.taken)
            else:
                taken = const(model.cycles if kind is None else timing.EXCEPTION_CYCLES)
            exception.statements.insert(0, ir.Effect("cycles", (taken,)))
            block.statements.append(ir.Effect("cycles", (select(condition, 0, cycles),)))
            return ended
        target = ended if ended is not None else block
        place = next((position for position, statement in enumerate(target.statements)
                      if isinstance(statement, ir.Call) and position >= (before if target is block else 0)), None)
        effect = ir.Effect("cycles", (cycles,))
        if arms is not None:
            effect.arms = arms
        if place is None:
            target.statements.append(effect)
        else:
            target.statements.insert(place, effect)
        return ended

    def build(self, entry):
        function = super().build(entry)
        if not self.timed:
            return function
        for block in function.blocks.values():
            flush(block)
        return function


def system_byte(node):
    if isinstance(node, ir.Reg) and node.index == lift.SR_SYSTEM:
        return ir.op("helper:status_system", (), 32)
    return None


def safe_address(address, stack_temps=frozenset()):
    """True when an access at 'address' cannot reach the board's registers: a constant outside them, or a place on
    the stack (SP, or a temporary that holds an address on it, plus or minus a constant)"""
    if isinstance(address, ir.Const):
        value = address.value & 0xFFFFFF
        return value < 0x400000 or value >= 0xE00000
    return on_stack(address, stack_temps)


def on_stack(value, stack_temps):
    if isinstance(value, ir.Reg):
        return value.index == lift.SP
    if isinstance(value, ir.Temp):
        return value.name in stack_temps
    if isinstance(value, ir.Op) and value.name in ("add", "sub") and isinstance(value.args[1], ir.Const):
        return on_stack(value.args[0], stack_temps)
    return False


def needs_time(statement, stack_temps=frozenset()):
    if isinstance(statement, ir.Call):
        return True
    if isinstance(statement, ir.Effect):
        return statement.name not in TIME_FREE
    if isinstance(statement, ir.Store) and not safe_address(statement.address, stack_temps):
        return True
    return any(isinstance(node, ir.Load) and not safe_address(node.address, stack_temps)
               for value in ir.statement_expressions(statement) for node in ir.walk(value))


def total(pending):
    constant = sum(value.value for value in pending if isinstance(value, ir.Const))
    terms = [value for value in pending if not isinstance(value, ir.Const)]
    result = None
    for term in terms:
        result = term if result is None else ir.op("add", (result, term), 32)
    if result is None:
        return const(constant)
    return ir.op("add", (result, const(constant)), 32) if constant else result


def flush(block):
    """The block's cycles effects summed and put only where the time is needed (see the module's comment)"""
    out, pending = [], []
    stack_temps = set()

    armed = []

    def put(origin, last=False):
        if pending:
            effect = ir.Effect("cycles", (total(pending),))
            effect.origin = origin
            constant = [value for value in pending if isinstance(value, ir.Const)]
            if last and armed and len(constant) == len(pending) - 1:
                # (the branch's cycles and constants: the constant goes into both of the branch's arms)
                rest = sum(value.value for value in constant)
                effect.arms = (armed[0][0] + rest, armed[0][1] + rest)
                effect.args = (select(armed[0][2], *effect.arms),)
            out.append(effect)
            pending.clear()
            armed.clear()
    for statement in block.statements:
        if isinstance(statement, ir.Effect) and statement.name == "cycles":
            if getattr(statement, "arms", None) is not None:
                armed.append(statement.arms + (statement.args[0].args[0],))
            pending.append(statement.args[0])
            continue
        if needs_time(statement, stack_temps):
            put(getattr(statement, "origin", None))
        if isinstance(statement, ir.SetTemp):
            if on_stack(statement.value, stack_temps):
                stack_temps.add(statement.temp.name)
            else:
                stack_temps.discard(statement.temp.name)
        out.append(statement)
    put(getattr(block.end, "origin", None), last=True)
    block.statements = out


def branch_cycles(function):
    """The cycles of a block's branch on the branch's own condition, as the data flow left it (conditions.recover
    compares values where the lift tested flags): the flags the lift's copy reads then need not be kept for it"""
    changed = 0
    for block in function.blocks.values():
        end = block.end
        if not isinstance(end, ir.Branch) or not block.statements:
            continue
        last = block.statements[-1]
        arms = getattr(last, "arms", None)
        if isinstance(last, ir.Effect) and last.name == "cycles" and arms is not None:
            last.args = (select(end.condition, *arms),)
            changed += 1
    return changed
