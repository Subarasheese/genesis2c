"""
Name:        stack.py
Description: follows the V60 stack pointer through each function and turns stack memory into slots
Version:     0.1.0
Created:     11-10-2026
Modified:    24-11-2026
Author:      Sebastian Toyos

The game passes nothing on the stack: it saves registers there (PUSH, PUSHM) and the V60 keeps return
addresses there. Knowing how far SP is from where it stood when the function started, every push,
pop and [SP] access becomes a numbered slot (ir.Stack / ir.SetStack) that data flow treats like a
register, and SP itself drops out. Slot 0 holds the caller's return address. A call leaves SP where
it was. Code that sets SP to an address of its own (boot) starts a new stack there. A function that
drops its own return address before returning (add.w #4, SP; rsr) returns from its caller as well:
link_caller_exits makes its callers return too.
"""
import copy

from v60 import ir

from . import cpu

NEW_STACK = -0x100000    # slot offsets after code sets SP itself: far from anything the caller's stack holds
# a block that starts by setting SP to an address of its own takes any SP in: ways with SP in different places
# may meet there (The Simpsons' Z80, whose failed self test loops back to its LD SP); off by default, where such
# ways are an error (decompile_sound.py sets it from the profile's SOUND_STACK_RESTARTS)
RESTARTS = False
MEMORY_SP = 32           # the register SP becomes in a function whose stack stays in memory (the V60; the 68000's
                         # to_memory())
# the registers a frame may go through (the 68000's LINK An: An = SP, the frame's places An+n, UNLK gives SP back):
# one set to a stack address is followed as that offset, its loads and stores are slots; empty (the V60, the Z80,
# Konami's) such a register is not followed (m68000/decompile.py sets it from the profile's LINK_FRAMES)
FRAME_REGISTERS = frozenset()
# functions that read a frame register their caller set (FRAME_REGISTERS) before setting it: a nested routine of
# the compiler's that reads its caller's locals through A6 (Rock n' Roll Racing's 009004, called from 008EC2's
# frame). A call to one while a frame is in the register hands the frame's address on: the frame cannot be the
# caller's slots alone (m68000/decompile.py fills it)
FRAME_READERS = frozenset()
# the functions that run on the translated instructions (the Mega Drive's core_call): a call of one from the C puts
# the slots the caller wrote from SP up into the memory of the stack the callee runs on (core_argument), where it
# reads the arguments the caller pushed (Sonic Spinball's 0F4538, which hands its frame on)
CORE_TARGETS = frozenset()
# a game compiled from C (decompile_genesis.py finds its LINKs): its functions read stack memory they never wrote (a
# buffer filled in part and copied whole to VRAM), what earlier calls left there. The C then says where the 68000's
# stack stands and what it holds, in effects the runtime keeps in the console's memory (real_stack_effects below),
# on lines the readable source leaves out to its timing sidecar, as the timing's. Off: the stack is the C's variables only
REAL_STACK = False
# the functions that read their own return address (popped into a register or kept in an object, to go on there in a
# later frame: Sonic 3's 085AAE), and the register it is to the C: an argument their callers pass
# (genesis/genesis_program.py finds them)
RETURN_READERS = frozenset()
RETURN_ADDRESS = 35
REAL_STACK_EFFECTS = frozenset({"stack_enter", "stack_call", "stack_back", "stack_at", "stack_base", "stack_write",
                                "stack_frame", "stack_frame_saved", "stack_frame_restored", "stack_frame_plain",
                                "stack_call_to", "stack_back_to", "stack_frame_left",
                                "interrupt_registers"})
# a function whose SP the slots cannot follow (bytes pushed in a loop, a buffer of a size it works out: a decompressor,
# a number turned into digits) has SP as a variable of its own, its pushes and pops on the stack's memory (followed())
FOLLOWED_SP = False
SP_VARIABLE = 36
# functions a call reaches that end the LINK frame of the function that calls them (an UNLK and an RTS: they return from
# it): genesis/genesis_program.py finds them
FRAME_LEAVERS = frozenset()
# functions an interrupt's handler may stop part way, by a place of its own over the interrupted code's in the
# exception's frame, and a later call goes on with (they push the place they stopped at and the status, and RTE: Sonic
# 3's 001C1A, the decompression it spreads over frames): the runtime runs them on a stack of their own. And the
# offset in its caller's stack past which a place is the exception's frame, not an argument
COROUTINES = frozenset()
EXCEPTION_FRAME = 0x40
COROUTINE_STATE = ()    # (the registers and flags such a function is stopped with: genesis/genesis_program.py)

# the stack's temporaries are followed where memory is read and written too, not only where a stack address is
# computed (the 68000's pushes and "($n,A7)" reads go through one); off, as before (decompiler/stackargs.py)
STACK_ARGUMENTS = False
# a function whose stack addresses serve as values (a buffer's address handed to a callee or walked with an address
# register: the marker the C writer refuses) keeps its slots for the data flow and is marked memory_frame, for
# to_memory() to put its frame in memory once the slots have served (m68000/decompile.py sets it from the profile's
# MEMORY_STACK; off, as before)
ADDRESSES_IN_MEMORY = False
LEFT_CALLER = 33         # a register the V60 does not have: set when the function just called returned for
                         # its caller too (link_caller_exits)


class StackError(Exception):
    pass


class EndsCallersFrame(StackError):
    """SP set to a frame register the function never set: it ends the frame of the code that branched to it (the
    UNLK of its LINK: Sonic Spinball's shared epilogues, 0D5604), a tail of that code"""


MAX_DEPTH_COPIES = 64       # blocks copied per function where ways with SP in different places meet


def offset_of(expression, sp, temps=None, frames=None):
    """The stack offset 'expression' computes when SP is 'sp' bytes from the start, or None.
    'temps' maps temporaries already known to hold stack addresses to their offsets, 'frames' the frame
    registers (FRAME_REGISTERS) that hold one."""
    bits = cpu.current.address_bits
    if isinstance(expression, ir.Reg) and expression.index == cpu.current.sp:
        return sp
    if isinstance(expression, ir.Reg) and frames and expression.index in frames:
        return frames[expression.index]
    if isinstance(expression, ir.Temp) and temps:
        return temps.get(expression.name)
    if isinstance(expression, ir.Op) and expression.name in ("add", "sub") and expression.bits == bits:
        base, amount = expression.args
        if isinstance(amount, ir.Const):
            inner = offset_of(base, sp, temps, frames)
            if inner is not None:
                delta = amount.value if amount.value < 1 << (bits - 1) else amount.value - (1 << bits)
                return inner + delta if expression.name == "add" else inner - delta
    return None


def redirect(end, old, new):
    """Sends the ways of a block end that go to 'old' to 'new' instead."""
    if isinstance(end, ir.Goto) and end.target == old:
        end.target = new
    elif isinstance(end, ir.Branch):
        end.target = new if end.target == old else end.target
        end.otherwise = new if end.otherwise == old else end.otherwise
    elif isinstance(end, ir.Switch):
        end.cases = {case: new if target == old else target for case, target in end.cases.items()}


def slot_reader(sp, frames=None, temps=None):
    """A rebuild() change that turns reads of stack memory into slots."""
    def change(node):
        if isinstance(node, ir.Load):
            offset = offset_of(node.address, sp, temps, frames)
            if offset is not None:
                return ir.Stack(offset, node.bits)
        return None
    return change


def ends_callers_frame(function, block, statement):
    """True when 'statement' sets SP to a frame register the function sets nowhere else and not before it in its
    block: the UNLK of a frame the code that branched there made"""
    value = statement.value
    if not (isinstance(value, ir.Reg) and value.index in FRAME_REGISTERS):
        return False

    def sets(statements):
        return any(isinstance(other, ir.SetReg) and other.index == value.index for other in statements)
    for number, earlier in enumerate(block.statements):
        if earlier is statement and sets(block.statements[:number]):
            return False
    # (a way there from the start on which nothing sets the register)
    seen, work = set(), [function.entry]
    while work:
        label = work.pop()
        if label in seen:
            continue
        seen.add(label)
        if function.blocks[label] is block:
            return True
        if not sets(function.blocks[label].statements):
            work += [following for following in function.blocks[label].successors() if following in function.blocks]
    return False


def mentions_sp(expression):
    return any(isinstance(node, ir.Reg) and node.index == cpu.current.sp for node in ir.walk(expression))


def analyse(function):
    """Rewrites 'function' in place; returns the SP offset at the start of each block. A function whose
    stack addresses serve as values (an address into the frame handed on, SP set to a register that walked
    the frame) keeps its stack in memory instead: SP becomes MEMORY_SP, a register the whole program
    shares, and pushes, pops and [SP] accesses go to memory, as on the V60 (code the game never calls is
    all that does it)."""
    if FOLLOWED_SP:
        before = copy.deepcopy(function.blocks)
        try:
            found = slots(function)
            if not leftovers(function):
                return found
            # (an SP read the slots do not follow, The Lion King's "movea.w A7, A3" at 0026D4: SP a variable)
            function.blocks = before
            function.exits_caller = False
            return followed(function)
        except EndsCallersFrame:
            raise
        except StackError as problem:
            if not any(said in str(problem) for said in ("SP set to", " meet at ", "returns with SP -")):
                raise
            function.blocks = before
            function.exits_caller = False
            return followed(function)
    if MEMORY_SP not in cpu.current.registers:
        return slots(function)
    if ADDRESSES_IN_MEMORY:
        before = copy.deepcopy(function.blocks)
        try:
            found = slots(function)
        except StackError:
            # (SP the slots cannot follow: the whole stack in memory, from the start)
            function.blocks = before
            return whole(function)
        function.memory_frame = addresses_left(function)
        return found
    saved = copy.deepcopy(function.blocks)
    try:
        found = slots(function)
        if not leftovers(function):
            return found
    except StackError:
        pass
    function.blocks = saved
    function.exits_caller = False
    function.memory_stack = True

    def change(node):
        if isinstance(node, ir.Reg) and node.index == cpu.current.sp:
            return ir.Reg(MEMORY_SP, node.bits)
        return None
    for block in function.blocks.values():
        for index, statement in enumerate(block.statements):
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                block.statements[index] = statement = ir.SetReg(MEMORY_SP, statement.value)
            ir.map_statement(statement, change)
        ir.map_statement(block.end, change)
    return {label: 0 for label in function.blocks}


def slots(function):
    """The stack as slots: see analyse()."""
    function.exits_caller = False
    function.deepest = 0    # (the lowest SP the function's own stack reaches: to_memory())
    stacks = 0
    restarts = {label for label, block in function.blocks.items() if sets_sp_first(block)} if RESTARTS else set()
    start = {function.entry: 0}
    start_frames = {function.entry: {}}
    originals = {label: list(block.statements) for label, block in function.blocks.items()}
    pristine = {}           # (the blocks as they came, for a copy made after the walk has rewritten one)
    for label, block in function.blocks.items():
        pristine[label] = copy.deepcopy(block)
    pending = [function.entry]
    done = set()
    written = {}            # (the slots the function writes, offset -> bits: CORE_TARGETS)
    while pending:
        label = pending.pop()
        if label in done:
            continue
        done.add(label)
        block = function.blocks[label]
        sp = start[label]
        frames = dict(start_frames[label])
        statements = []
        # the frame registers where each statement reads them: a read before the register became a frame (LINK's
        # push of the caller's A6) is the register's value, not the frame's address
        frames_at = []
        pushed = []         # (REAL_STACK: the slots written since the last statement, to be said to the runtime)
        values = {}         # (what each temporary holds)
        unlinking = None    # (the frame register of an UNLK under way: what is left of it says nothing more)
        depth = None        # (where the runtime last heard the stack stands in this block)

        def say(name, *args, where=None):
            effect = ir.Effect(name, tuple(args))
            effect.origin = origin
            statements.append(effect)
            frames_at.append(dict(frames if where is None else where))

        def say_pushed():
            for offset, bits, value, where in joined_pushes(pushed):
                while isinstance(value, ir.Temp) and value.name in values:
                    value = values[value.name]
                if isinstance(value, ir.Reg) and value.index in FRAME_REGISTERS and bits == 32 \
                        and value.index not in where:
                    say("stack_frame_saved", signed(offset))
                    continue
                if not isinstance(value, (ir.Reg, ir.Const)) or isinstance(value, ir.Reg) \
                        and value.index == cpu.current.sp:
                    value = ir.Stack(offset, bits)
                say("stack_write", signed(offset), value, ir.const(bits // 8, 8), where=where)
            pushed.clear()
        temps = {}
        origin = None
        if REAL_STACK and label == function.entry:
            say("stack_enter")
        if label == function.entry and function.entry in RETURN_READERS:
            if any(label in other.successors() for other in function.blocks.values()):
                raise StackError(f"{function.name}: reads its return address, and goes back to its start")
            statements.append(ir.SetStack(0, ir.Reg(RETURN_ADDRESS, 32), 32))
            statements[-1].origin = getattr(block.statements[0] if block.statements else block.end, "origin", None)
            frames_at.append(dict(frames))
        known = temps if STACK_ARGUMENTS else None    # (the temporaries the 68000's lift reaches memory through)
        for statement in block.statements:
            origin = getattr(statement, "origin", None)
            if unlinking is not None and not isinstance(statement, ir.Effect):
                if isinstance(statement, ir.SetReg) and statement.index == unlinking:
                    unlinking = None
                continue
            if isinstance(statement, ir.SetTemp):
                # (with the slots it reads where SP stands here: an UNLK's pop moves SP before A6 is set)
                values[statement.temp.name] = ir.rebuild(statement.value, slot_reader(sp, frames, temps)) \
                    if REAL_STACK else statement.value
                offset = offset_of(statement.value, sp, temps, frames)
                if offset is not None:
                    # a stack address held for a moment: followed as an offset, the temporary goes away
                    temps[statement.temp.name] = offset
                    continue
            if isinstance(statement, ir.SetReg) and statement.index in FRAME_REGISTERS:
                offset = offset_of(statement.value, sp, temps, frames)
                if offset is not None:
                    if REAL_STACK:
                        say_pushed()
                        say("stack_frame", signed(offset))
                    frames[statement.index] = offset    # (a frame: its places are slots, the register drops out)
                    continue
                if REAL_STACK:
                    say_pushed()
                    slot = restored_from(statement.value, values, slot_reader(sp, frames, known))
                ir.map_statement(statement, slot_reader(sp, frames, known))
                statements.append(statement)
                frames_at.append(dict(frames))
                frames.pop(statement.index, None)
                if REAL_STACK:
                    if slot is None:
                        say("stack_frame_plain")
                    else:
                        say("stack_frame_restored", signed(slot))
                continue
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                new = offset_of(statement.value, sp, temps, frames)
                if new is None:
                    if ends_callers_frame(function, block, statement):
                        if function.entry in FRAME_LEAVERS:
                            # (the caller's frame is gone and A6 is what its LINK pushed: an RTS from here returns
                            # from the caller, as with this function's own return address dropped)
                            if REAL_STACK:
                                say_pushed()
                                say("stack_frame_left")
                            statements.append(ir.SetReg(statement.value.index, ir.Load(statement.value, 32)))
                            statements[-1].origin = origin
                            frames_at.append(dict(frames))
                            unlinking = statement.value.index
                            sp = cpu.current.return_address_bytes
                            continue
                        raise EndsCallersFrame(f"{function.name}: SP set to {statement.value}, a frame it did not "
                                               "make")
                    if not isinstance(statement.value, ir.Const):
                        raise StackError(f"{function.name}: SP set to {statement.value}")
                    stacks += 1    # the code's own stack: a fresh range of slots
                    new = NEW_STACK * stacks
                    if REAL_STACK:
                        say_pushed()
                        say("stack_base", statement.value, signed(new))
                elif new > NEW_STACK // 2:
                    function.deepest = min(function.deepest, new)
                sp = new
                continue
            if isinstance(statement, ir.Effect) and statement.name == "return_from_interrupt":
                # RETIS to code the function pushed: the PC it pops is the jump, the PSW takes effect
                frame = statement.args[0]
                if not isinstance(frame, ir.Const):
                    raise StackError(f"{function.name}: RETIS with a computed frame")
                statements.append(ir.Effect("write_psw", (ir.Stack(sp + 4),)))
                frames_at.append(dict(frames))
                sp += 8 + frame.value
                continue
            if isinstance(statement, ir.Store):
                offset = offset_of(statement.address, sp, known, frames)
                if offset is not None:
                    value = ir.rebuild(statement.value, slot_reader(sp, frames, known))
                    slot = ir.SetStack(offset, value, statement.bits)
                    if hasattr(statement, "origin"):
                        slot.origin = statement.origin    # the instruction that stores it ("local" lines)
                    if REAL_STACK:
                        source = statement.value
                        while isinstance(source, ir.Temp) and source.name in values:
                            source = values[source.name]
                        pushed.append((offset, statement.bits, source, dict(frames)))
                    written[offset] = max(written.get(offset, 0), statement.bits)
                    statements.append(slot)
                    frames_at.append(dict(frames))
                    continue
            if STACK_ARGUMENTS and isinstance(statement, ir.Call):
                statement.sp = sp    # where the stack stood at the call: its arguments are the slots from here up
            if REAL_STACK:
                say_pushed()
                if isinstance(statement, ir.Effect) and statement.name == "md_block" and depth != sp:
                    say("stack_at", signed(sp))
                    depth = sp
                if isinstance(statement, ir.Effect) and statement.name == "md_block" \
                        and function.entry in COROUTINES:
                    say("interrupt_registers", *COROUTINE_STATE)
                if isinstance(statement, ir.Call):
                    depth = None
                    say("stack_call", signed(sp - cpu.current.return_address_bytes if isinstance(statement.return_address, int)
                           and statement.return_address else sp),
                        ir.const(statement.return_address if isinstance(statement.return_address, int) else 0))
            if isinstance(statement, ir.Call) and RETURN_READERS and isinstance(statement.return_address, int):
                targets = [statement.target] if statement.target is not None else list(statement.choices)
                if any(ir.function_of(target) in RETURN_READERS for target in targets):
                    say_return = ir.SetReg(RETURN_ADDRESS, ir.const(statement.return_address))
                    say_return.origin = origin
                    statements.append(say_return)
                    frames_at.append(dict(frames))
            if isinstance(statement, ir.Call) and not REAL_STACK and CORE_TARGETS and sp is not None and sp > NEW_STACK // 2:
                targets = [statement.target] if statement.target is not None else list(statement.choices)
                if any(ir.function_of(target) in CORE_TARGETS for target in targets):
                    for offset, bits in sorted(written.items()):
                        if sp <= offset < 0:
                            statements.append(ir.Effect("core_argument", (ir.const(offset - sp, 16),
                                                                          ir.Stack(offset, bits),
                                                                          ir.const(bits // 8, 8))))
                            frames_at.append(dict(frames))
            if isinstance(statement, ir.Call) and frames and FRAME_READERS:
                targets = [statement.target] if statement.target is not None else list(statement.choices)
                if any(ir.function_of(target) in FRAME_READERS for target in targets):
                    function.hands_frame = True
                    for index in sorted(frames):
                        # (the register keeps the frame's address for the callee, which reads the frame in memory:
                        # a marker the C writer refuses, the function then runs on the translated instructions)
                        statements.append(ir.SetReg(index, ir.op("stack_address" if REAL_STACK else "handed_frame", (ir.const(frames[index] & 0xFFFFFFFF),),
                                                                 cpu.current.address_bits)))
                        frames_at.append(dict(frames))
            ir.map_statement(statement, slot_reader(sp, frames, known))
            statements.append(statement)
            frames_at.append(dict(frames))
            if REAL_STACK and isinstance(statement, ir.Call):
                say("stack_back", signed(sp - cpu.current.return_address_bytes if isinstance(statement.return_address, int)
                           and statement.return_address else sp))
        if isinstance(block.end, ir.TailCall) and ir.function_of(block.end.target) in RETURN_READERS \
                and not getattr(block.end, "never_returns", False):
            if sp != 0:
                raise StackError(f"{function.name}: jumps with SP {sp:+d} to code that reads its return address")
            statements.append(ir.SetReg(RETURN_ADDRESS, ir.Stack(0, 32)))
            statements[-1].origin = getattr(block.end, "origin", None)
            frames_at.append(dict(frames))
        if REAL_STACK:
            say_pushed()
            if isinstance(block.end, ir.TailCall) and sp != 0:
                say("stack_call", signed(sp), ir.const(0))    # (on a stack of its own: the reset's, to the main loop)
        if function.entry in COROUTINES and sp == -6 and any(
                isinstance(statement, ir.Effect) and statement.name == "return_from_exception" for statement in statements):
            # (it goes on where it was stopped: the place and the status it pushed)
            kept = [(statement, where) for statement, where in zip(statements, frames_at)
                    if not (isinstance(statement, ir.Effect) and statement.name == "return_from_exception")]
            statements[:] = [statement for statement, _ in kept]
            frames_at[:] = [where for _, where in kept]
            statements.append(ir.Effect("resume_interrupted", (ir.Stack(-4, 32), ir.Stack(-6, 16))))
            statements[-1].origin = getattr(block.end, "origin", None)
            frames_at.append(dict(frames))
            returned = ir.Return()
            returned.origin = getattr(block.end, "origin", None)
            block.end = returned
            sp = 0
        block.statements = statements
        if STACK_ARGUMENTS and isinstance(block.end, ir.TailCall):
            block.end.sp = sp
        ir.map_statement(block.end, slot_reader(sp, frames, known))
        # a stack address that still serves as a value (the flags of "add.w #4, SP") has none in C: it
        # becomes a marker the C writer refuses, so it has to turn out unused
        def opaque(frames):
            def change(node):
                if isinstance(node, ir.Temp) and node.name in temps:
                    return ir.op("stack_address", (ir.const(temps[node.name] & 0xFFFFFFFF),), cpu.current.address_bits)
                if isinstance(node, ir.Reg) and node.index in frames:
                    return ir.op("stack_address", (ir.const(frames[node.index] & 0xFFFFFFFF),), cpu.current.address_bits)
                return None
            return change
        for statement, where in zip(statements + [block.end], frames_at + [frames]):
            ir.map_statement(statement, opaque(where))
        # (a CPU whose calls push nothing the C sees, the 65816's, never drops its return address this way)
        if isinstance(block.end, ir.TailCall) and cpu.current.return_address_bytes == 4 and sp > 0 and sp % 4 \
                and not getattr(block.end, "never_returns", False):
            # (it popped what the code that went to it pushed, and goes on: its tail, Sonic 3's 0598DC)
            raise StackError(f"{function.name}: returns with SP {sp:+d} from where it started")
        if isinstance(block.end, ir.Return) and getattr(block.end, "resume", None) is not None:
            # (a return to another place in the caller, its own return address dropped: m68000/function.py RESUMES)
            if sp != cpu.current.return_address_bytes:
                raise StackError(f"{function.name}: goes on in its caller with SP {sp:+d}")
        elif isinstance(block.end, ir.Return) and cpu.current.return_address_bytes \
                and sp == cpu.current.return_address_bytes:
            function.exits_caller = True
            block.end.leaves_caller = True
        elif isinstance(block.end, ir.Return) and cpu.current.return_address_bytes and sp > 0 \
                and sp % cpu.current.return_address_bytes == 0 and not getattr(block.end, "unreached", False):
            # (it drops its callers' return addresses too, "addq.w #8, SP; rts": it goes back that many levels up,
            # each caller returning in turn: link_caller_exits)
            function.exits_caller = True
            block.end.leaves_caller = sp // cpu.current.return_address_bytes
        elif isinstance(block.end, ir.TailCall) and cpu.current.return_address_bytes and sp > 0 \
                and sp % cpu.current.return_address_bytes == 0 and not getattr(block.end, "never_returns", False):
            # (a jump to another function with its own return address dropped, "addq.w #4, A7; bra": the callee
            # returns for this function's caller, Moonwalker's 0071A8; dropped k of them, k levels up)
            levels = sp // cpu.current.return_address_bytes
            call = ir.Call(target=block.end.target)
            call.origin = getattr(block.end, "origin", None)
            if REAL_STACK:
                # (the callee's return address is the caller's, the one above those dropped)
                block.statements.append(ir.Effect("stack_call", (signed(sp), ir.const(0))))
            block.statements.append(call)
            if REAL_STACK:
                block.statements.append(ir.Effect("stack_back", (signed(sp),)))
            block.end = ir.Return()
            block.end.origin = call.origin
            block.end.leaves_caller = True if levels == 1 else levels
            function.exits_caller = True
        elif not cpu.current.return_address_bytes and sp != 0 and sp != NEW_STACK * stacks \
                and isinstance(block.end, ir.Return) and sp == getattr(block.end, "pops", None):
            # (a CPU whose calls push nothing the C sees, the 65816's: a function that pulled its own return address,
            # as many bytes as its return pulls (PLA PLA RTS), returns to its caller's caller)
            function.exits_caller = True
            block.end.leaves_caller = True
        elif not cpu.current.return_address_bytes and sp in (2, 3) and isinstance(block.end, ir.TailCall):
            # (the same, by a jump to a function that returns: the callee returns for this function's caller)
            call = ir.Call(target=block.end.target)
            call.origin = getattr(block.end, "origin", None)
            block.statements.append(call)
            block.end = ir.Return()
            block.end.origin = call.origin
            block.end.leaves_caller = True
            function.exits_caller = True
        elif not cpu.current.return_address_bytes and sp != 0 and sp != NEW_STACK * stacks \
                and isinstance(block.end, ir.TailCall) and not getattr(block.end, "never_returns", False):
            raise StackError(f"{function.name}: jumps on with SP {sp:+d} from where it started")
        elif isinstance(block.end, (ir.Return, ir.InterruptReturn)) and sp != 0 and sp != NEW_STACK * stacks \
                and not getattr(block.end, "unreached", False):
            # (a block the code never leaves, marked so (w65816/function.py unreached): the stack may be anywhere)
            # (code that set up a stack of its own may hand over to its caller with that stack in place: the
            # Z80's reset gives the board its main loop)
            raise StackError(f"{function.name}: returns with SP {sp:+d} from where it started")
        for successor in block.successors():
            if successor in start and start[successor] != sp and successor in restarts:
                continue
            if successor in start and start[successor] != sp and frames                     and start_frames.get(successor) == frames and resets_sp_from_frame(function, successor, frames, originals):
                continue    # (SP where it is does not matter: the frame gives it back before anything uses it)
            if successor in start_frames and start_frames[successor] != frames:
                raise StackError(f"{function.name}: frames {start_frames[successor]} and {frames} meet at {successor}")
            start_frames[successor] = dict(frames)
            if successor in start and start[successor] != sp:
                target = function.blocks[successor]
                # code two ways share with SP in different places (0015C0, SMW's GetDrawInfo at 01A365: one
                # has dropped its own return address, PLA PLA, so it returns for its caller too): each SP gets a
                # copy of the block, whose successors are copied in turn where SP still differs there, down to
                # the returns
                original = successor[1] if isinstance(successor, tuple) and successor[0] == "depth" else successor
                clone = ("depth", original, sp)
                if clone not in function.blocks:
                    copies = sum(1 for label in function.blocks if isinstance(label, tuple) and label[0] == "depth")
                    if copies >= MAX_DEPTH_COPIES:
                        raise StackError(f"{function.name}: SP {start[successor]} and {sp} meet at {successor}")
                    made = copy.deepcopy(pristine[original])
                    made.label = clone
                    function.blocks[clone] = made
                    originals[clone] = list(made.statements)
                if clone == successor:
                    raise StackError(f"{function.name}: SP {start[successor]} and {sp} meet at {successor}")
                redirect(block.end, successor, clone)
                successor = clone
                start_frames[successor] = dict(frames)
                if successor in start:
                    if start[successor] != sp:
                        raise StackError(f"{function.name}: SP {start[successor]} and {sp} meet at {successor}")
                    continue
            start[successor] = sp
            pending.append(successor)
    if REAL_STACK:
        buffers_in_memory(function)
    return start


# ---- the 68000's stack in memory (REAL_STACK) ----

def followed(function):
    """A function whose SP slots() cannot follow: SP is a variable (SP_VARIABLE), set to the stack's place as it starts,
    and what it pushes and pops is in the console's memory, as on the 68000"""
    arguments = set()
    try:
        states = positions(function)
        for label, block in function.blocks.items():
            for statement, (sp, frames, temps) in zip(block.statements + [block.end], states.get(label, ())):
                for address, size in accesses(statement):
                    offset = offset_of(address, sp, temps, frames)
                    if offset is not None and offset >= cpu.current.return_address_bytes:
                        arguments.add((offset, size))
    except EndsCallersFrame:
        raise
    except StackError:
        if not REAL_STACK:
            raise
    variable = ir.Reg(SP_VARIABLE, 32)
    start = ir.op("stack_address", (ir.const(0),), cpu.current.address_bits)

    def from_start(address):
        return ir.op("sub", (address, start), 32)

    def register(node):
        return ir.Reg(SP_VARIABLE, node.bits) if isinstance(node, ir.Reg) and node.index == cpu.current.sp else None

    def on_stack(expression, held):
        return any(isinstance(node, ir.Reg) and node.index == SP_VARIABLE
                   or isinstance(node, ir.Temp) and node.name in held for node in ir.walk(expression))
    for label, block in function.blocks.items():
        statements = []
        held, frame_values, popped = set(), set(), set()
        later = {statement.value.name for statement in block.statements if isinstance(statement, ir.SetReg)
                 and statement.index in FRAME_REGISTERS and isinstance(statement.value, ir.Temp)}
        for statement in block.statements:
            origin = getattr(statement, "origin", None)

            def say(name, *args):
                effect = ir.Effect(name, args)
                effect.origin = origin
                statements.append(effect)
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                moved = ir.SetReg(SP_VARIABLE, statement.value)
                moved.origin = origin
                statement = moved
            ir.map_statement(statement, register)
            if REAL_STACK and isinstance(statement, ir.Effect) and statement.name == "md_block":
                say("stack_at", from_start(variable))
            if REAL_STACK and isinstance(statement, ir.Call):
                say("stack_call_to", ir.op("sub", (variable, ir.const(4)), 32),
                    ir.const(statement.return_address if isinstance(statement.return_address, int) else 0))
            statements.append(statement)
            if not REAL_STACK:
                continue
            if isinstance(statement, ir.Call):
                say("stack_back_to")
            elif isinstance(statement, ir.SetTemp):
                if isinstance(statement.value, ir.Load) and on_stack(statement.value.address, held) \
                        and statement.temp.name in later:
                    say("stack_frame_restored", from_start(statement.value.address))
                    popped.add(statement.temp.name)
                elif not isinstance(statement.value, ir.Load) and on_stack(statement.value, held):
                    held.add(statement.temp.name)
                if isinstance(statement.value, ir.Reg) and statement.value.index in FRAME_REGISTERS:
                    frame_values.add(statement.temp.name)
            elif isinstance(statement, ir.Store) and on_stack(statement.address, held) and any(
                    isinstance(node, ir.Reg) and node.index in FRAME_REGISTERS
                    or isinstance(node, ir.Temp) and node.name in frame_values for node in ir.walk(statement.value)) \
                    and (statement.bits == 32 or any(isinstance(node, ir.Op) and node.name == "shr"
                                                     for node in ir.walk(statement.value))):
                say("stack_frame_saved", from_start(statement.address))
            elif isinstance(statement, ir.SetReg) and statement.index in FRAME_REGISTERS \
                    and not (isinstance(statement.value, ir.Temp) and statement.value.name in popped):
                if on_stack(statement.value, held):
                    # (a frame made with LINK: the runtime's A6 is where it is, for what saves A6 after it,
                    # as slots() says; The Lion King's 193242, whose MOVEM saves the frame's A6)
                    say("stack_frame", from_start(statement.value))
                else:
                    say("stack_frame_plain")
        if REAL_STACK and isinstance(block.end, ir.TailCall):
            effect = ir.Effect("stack_call", (from_start(variable), ir.const(0)))
            effect.origin = getattr(block.end, "origin", None)
            statements.append(effect)
        block.statements = statements
        ir.map_statement(block.end, register)
    function.deepest = 0
    function.exits_caller = False
    function.stack_arguments = sorted(arguments)
    function.memory_stack = True
    function.memory_whole = True
    function.sp_variable = True
    function.preserved = {SP_VARIABLE}     # (its own: no function it calls changes it)
    return {label: 0 for label in function.blocks}


def signed(offset):
    return ir.const(offset & 0xFFFFFFFF)


def joined_pushes(pushed):
    """The slots written, the two 16-bit halves of a long as one"""
    from . import stackargs
    found = []
    for offset, bits, value, where in pushed:
        if found and bits == 16 and found[-1][1] == 16 and abs(found[-1][0] - offset) == 2 and found[-1][3] == where:
            last = found[-1]
            first, second = (last[2], value) if last[0] < offset else (value, last[2])
            whole = stackargs.joined(first, second)
            if whole is not None:
                found[-1] = (min(last[0], offset), 32, whole, where)
                continue
        found.append((offset, bits, value, where))
    return found


def restored_from(value, values, reader):
    """The offset of the 32-bit slot 'value' (a register's new value) is read from, or None"""
    for _ in range(4):
        if isinstance(value, ir.Temp) and value.name in values:
            value = values[value.name]
    slots_read = [node for node in ir.walk(ir.rebuild(value, reader)) if isinstance(node, ir.Stack)]
    return slots_read[0].offset if len(slots_read) == 1 else None


def buffers_in_memory(function):
    """A function that hands on the address of a place in its own stack (a buffer a callee fills): its places from
    the lowest such address up are read and written in the console's memory, where the callee finds them and where it
    leaves what it fills. The registers saved up there stay slots."""
    from . import stackargs
    def offset_in(node):
        value = node.args[0].value
        return value - (1 << 32) if value & 0x80000000 else value
    lowest = None
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            if isinstance(statement, ir.Effect) and statement.name in REAL_STACK_EFFECTS:
                continue
            for expression in ir.statement_expressions(statement):
                for node in ir.walk(expression):
                    if isinstance(node, ir.Op) and node.name == "stack_address" and NEW_STACK // 2 < offset_in(node) < 0:
                        lowest = min(lowest or 0, offset_in(node))
    frame_writes = any(isinstance(statement, ir.SetStack) and statement.offset >= EXCEPTION_FRAME
                       for block in function.blocks.values() for statement in block.statements)
    if getattr(function, "hands_frame", False):
        lowest = NEW_STACK // 2     # (the whole frame: a callee reads it through A6)
    if lowest is None and not frame_writes:
        return
    stackargs.merge_pushes(function)
    saved = set()
    frame_saves = set()     # (LINK's push of A6: no local is there)
    used = set()
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            if isinstance(statement, ir.SetStack) and statement.bits == 32 and isinstance(statement.value, ir.Reg) \
                    and statement.value.index in FRAME_REGISTERS:
                frame_saves.update(range(statement.offset, statement.offset + 4))
            elif isinstance(statement, ir.SetStack) and statement.bits == 32 and isinstance(statement.value, ir.Reg):
                saved.update(range(statement.offset, statement.offset + 4))
            elif isinstance(statement, ir.SetStack):
                used.update(range(statement.offset, statement.offset + statement.bits // 8))
            if isinstance(statement, ir.Effect) and statement.name in REAL_STACK_EFFECTS:
                continue
            restore = isinstance(statement, (ir.SetReg, ir.SetTemp)) and isinstance(statement.value, ir.Stack) \
                and statement.value.bits == 32
            for expression in ir.statement_expressions(statement):
                for node in ir.walk(expression):
                    if isinstance(node, ir.Stack) and not restore:
                        used.update(range(node.offset, node.offset + node.bits // 8))
    saved = saved - used | frame_saves

    def in_memory(offset):
        if frame_writes and offset >= EXCEPTION_FRAME:
            return True
        return lowest is not None and lowest <= offset < 0 and offset not in saved

    def place(offset):
        return ir.op("stack_address", (signed(offset),), cpu.current.address_bits)

    def change(node):
        if isinstance(node, ir.Stack) and in_memory(node.offset):
            return ir.Load(place(node.offset), node.bits)
        return None
    for block in function.blocks.values():
        statements = []
        for statement in block.statements:
            if isinstance(statement, ir.Effect) and statement.name == "stack_write" \
                    and in_memory(statement.args[0].value - ((1 << 32) if statement.args[0].value & 0x80000000 else 0)):
                continue    # (it is written there itself)
            if isinstance(statement, ir.SetStack) and in_memory(statement.offset):
                stored = ir.Store(place(statement.offset), ir.rebuild(statement.value, change), statement.bits)
                if hasattr(statement, "origin"):
                    stored.origin = statement.origin
                statement = stored
            else:
                ir.map_statement(statement, change)
            statements.append(statement)
        block.statements = statements
        ir.map_statement(block.end, change)


def resets_sp_from_frame(function, label, frames, originals):
    """True when the code from block 'label' on sets SP from a frame register (UNLK) before anything reads SP or
    calls: the compiler's epilogue after calls whose arguments it never popped (0F7804's movem (-$18,A6), unlk)"""
    seen = set()
    while label not in seen and label in function.blocks:
        seen.add(label)
        block = function.blocks[label]
        for statement in originals.get(label, block.statements):
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                return offset_of(statement.value, 0, None, frames) is not None and not any(
                    isinstance(node, ir.Reg) and node.index == cpu.current.sp for node in ir.walk(statement.value))
            found = []

            def look(node):
                if isinstance(node, ir.Reg) and node.index == cpu.current.sp:
                    found.append(node)
                return None
            ir.map_statement(statement, look)
            if isinstance(statement, ir.Call) or found:
                return False
        if not isinstance(block.end, ir.Goto):
            return False
        label = block.end.target
    return False


def sets_sp_first(block):
    """True when the block sets SP to a constant before anything in it reads SP (RESTARTS)."""
    for statement in block.statements:
        if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
            return isinstance(statement.value, ir.Const)
        if any(mentions_sp(expression) for expression in ir.statement_expressions(statement)):
            return False
    return False


def link_caller_exits(functions):
    """A function that drops its own return address and returns (exits_caller: "add.w #4, SP; rsr", 001544)
    goes back past its caller, to the caller's caller; so does one that ends by jumping to such a function.
    In C it sets LEFT_CALLER on that way out, and a call of it is followed by a return when it is set (the
    caller clears it before the call): {entry: function}, rewritten in place.
    One that drops more of them ("addq.w #8, SP; rts") goes that many levels up: LEFT_CALLER is the count, a
    caller that finds it set takes one off before it returns, and goes past its own caller while some are left
    (where every way goes back one level at most, the C is as it was: LEFT_CALLER set to 1, and cleared)."""
    def levels_of(end):
        value = getattr(end, "leaves_caller", False)
        return 0 if value is False else 1 if value is True else int(value)

    def targets(call):
        return [call.target] if call.target is not None else list(call.choices)

    # how many levels up each function may go back past its caller
    levels = {entry: max((levels_of(block.end) for block in function.blocks.values()), default=0)
              for entry, function in functions.items()}
    changed = True
    while changed:
        changed = False
        for entry, function in functions.items():
            reach = levels[entry]
            for block in function.blocks.values():
                if isinstance(block.end, ir.TailCall):
                    reach = max(reach, levels.get(ir.function_of(block.end.target), 0))
                for statement in block.statements:
                    if isinstance(statement, ir.Call):
                        # (a call marked as a tail, its function's return the callee's own: no level taken off)
                        taken = 0 if getattr(statement, "tail", False) else 1
                        reach = max([reach] + [levels.get(ir.function_of(t), 0) - taken for t in targets(statement)])
            if reach != levels[entry]:
                levels[entry] = reach
                changed = True
    exiting = {entry for entry, reach in levels.items() if reach > 0}
    for function in functions.values():
        for block in function.blocks.values():
            count = levels_of(block.end)
            if count:
                leave = ir.SetReg(LEFT_CALLER, ir.const(count))
                leave.origin = getattr(block.end, "origin", None)
                block.statements.append(leave)

    for function in functions.values():
        pending = list(function.blocks)
        while pending:
            label = pending.pop()
            block = function.blocks[label]
            # (a call marked as a tail passes the levels left on as they are: the Z80's call made by hand through a
            # table, whose handler returns for the function that pushed its return address, z80/analysis.py
            # pushed_calls; Golden Axe's 0C8D, called from 0B57, drops two levels)
            found = next((index for index, statement in enumerate(block.statements) if isinstance(statement, ir.Call)
                          and not getattr(statement, "tail", False)
                          and any(ir.function_of(target) in exiting for target in targets(statement))), None)
            if found is None:
                continue
            call = block.statements[found]
            origin = getattr(call, "origin", None)
            rest = type(block)(("after", label, found), block.statements[found + 1:], block.end)
            back = type(block)(("left", label, found), [], ir.Return())
            back.end.origin = origin
            if max(levels.get(ir.function_of(t), 0) for t in targets(call)) > 1:
                # (the levels left for the callers above: one taken off here)
                take = ir.SetReg(LEFT_CALLER, ir.op("sub", (ir.Reg(LEFT_CALLER), ir.const(1)), 32))
                take.origin = origin
                back.statements.append(take)
            clear = ir.SetReg(LEFT_CALLER, ir.const(0))
            clear.origin = origin
            block.statements = block.statements[:found] + [clear, call]
            if rest.statements and isinstance(rest.statements[0], ir.Effect) \
                    and rest.statements[0].name in ("stack_back", "stack_back_to"):
                block.statements.append(rest.statements.pop(0))    # (on both ways)
            block.end = ir.Branch(ir.op("ne", (ir.Reg(LEFT_CALLER), ir.const(0)), 1), back.label, rest.label)
            block.end.origin = origin
            function.blocks[rest.label] = rest
            function.blocks[back.label] = back
            pending.append(rest.label)
    return exiting


def caller_exits_always_said(functions, exiting):
    """A function that may return past its caller (link_caller_exits) sets LEFT_CALLER on that way out; on its others
    it clears it, so that whether it did is a result it always hands back, not a value it passes on from its caller."""
    for entry in exiting:
        function = functions.get(entry)
        if function is None:
            continue
        for label, block in function.blocks.items():
            end = block.end
            if isinstance(label, tuple) and label[0] == "left" and any(
                    isinstance(statement, ir.SetReg) and statement.index == LEFT_CALLER for statement in block.statements):
                continue    # (the levels left for the callers above, passed on: link_caller_exits)
            if isinstance(end, ir.Return) and not getattr(end, "leaves_caller", False) \
                    or isinstance(end, ir.TailCall) and ir.function_of(end.target) not in exiting:
                clear = ir.SetReg(LEFT_CALLER, ir.const(0))
                clear.origin = getattr(end, "origin", None)
                block.statements.append(clear)


def caller_exits_consumed(functions, exiting):
    """A call that returned past its caller (link_caller_exits' "left" blocks) returns the function it was made from
    at once, to its own caller, which goes on as after any return: there LEFT_CALLER is cleared, so that a caller
    further up never takes it for a return past itself."""
    for entry, function in functions.items():
        if entry in exiting:
            continue
        for label, block in function.blocks.items():
            if isinstance(label, tuple) and label[0] == "left":
                clear = ir.SetReg(LEFT_CALLER, ir.const(0))
                clear.origin = getattr(block.end, "origin", None)
                block.statements.insert(0, clear)


def to_memory(function):
    """A function whose stack addresses serve as values (function.memory_frame, analyse()) keeps its frame in the
    console's memory once its slots have served the data flow (its arguments, the registers it saves): it starts by
    lowering MEMORY_SP past the deepest place its stack reaches, each slot is the memory at MEMORY_SP plus the slot's
    distance from that place (the arguments' copies above the return address, as the 68000 has them), a stack address
    is that sum, and MEMORY_SP goes back up before every return. A callee's own frame goes below it."""
    sp = ir.Reg(MEMORY_SP, 32)
    places = []

    def look(node):
        if isinstance(node, ir.Stack):
            places.append((node.offset, node.bits // 8))
        elif isinstance(node, ir.Op) and node.name == "stack_address":
            offset = node.args[0].value
            places.append((offset - (1 << 32) if offset & 0x80000000 else offset, 1))
        return None
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            if isinstance(statement, ir.SetStack):
                places.append((statement.offset, statement.bits // 8))
            ir.map_statement(statement, look)
    low = min([function.deepest] + [offset for offset, _ in places])
    high = max([cpu.current.return_address_bytes] + [offset + size for offset, size in places])
    size = (high - low + 3) & ~3

    def place(offset):
        return ir.op("add", (sp, ir.const((offset - low) & 0xFFFFFFFF)), 32)
    count = 0
    for block in function.blocks.values():
        statements = []
        for statement in block.statements + [block.end]:
            loads = []

            def change(node):
                nonlocal count
                if isinstance(node, ir.Stack):
                    count += 1
                    temp = ir.Temp(f"t{getattr(statement, 'origin', None) or 0:06X}_frame_{count}", node.bits)
                    read = ir.SetTemp(temp, ir.Load(place(node.offset), node.bits))
                    read.origin = getattr(statement, "origin", None)
                    loads.append(read)
                    return temp
                if isinstance(node, ir.Op) and node.name == "stack_address":
                    offset = node.args[0].value
                    return place(offset - (1 << 32) if offset & 0x80000000 else offset)
                return None
            if isinstance(statement, ir.SetStack):
                stored = ir.Store(place(statement.offset), ir.rebuild(statement.value, change), statement.bits)
                if hasattr(statement, "origin"):
                    stored.origin = statement.origin
                statement = stored
            else:
                ir.map_statement(statement, change)
            statements += loads
            if statement is not block.end:
                statements.append(statement)
        if isinstance(block.end, (ir.Return, ir.TailCall)):
            back = ir.SetReg(MEMORY_SP, ir.op("add", (sp, ir.const(size)), 32))
            back.origin = getattr(block.end, "origin", None)
            statements.append(back)
        block.statements = statements
    first = function.blocks[function.entry]
    down = ir.SetReg(MEMORY_SP, ir.op("sub", (sp, ir.const(size)), 32))
    down.origin = getattr(first.statements[0] if first.statements else first.end, "origin", None)
    if any(function.entry in block.successors() for block in function.blocks.values()):
        body = ("frame", function.entry)
        function.blocks[body] = type(first)(body, first.statements, first.end, list(first.addresses))
        for label, block in function.blocks.items():
            if label != function.entry and label != body:
                redirect(block.end, function.entry, body)
        first.statements = [down]
        first.end = ir.Goto(body)
    else:
        first.statements.insert(0, down)
    function.memory_frame = False
    function.memory_stack = True


def whole(function):
    """A function whose SP slots() cannot follow (bytes pushed in a loop and popped in another, a buffer of a size it
    computes, ways that meet with calls' arguments not yet popped) keeps its whole stack in memory from its start, as the
    68000 does: SP is MEMORY_SP, and every push, pop and (n,SP) access reads or writes the console's memory there. What
    its slots would have given the data flow is found where SP is known (followed from the start where every way that
    reaches a place agrees, and counted back from each way out, where SP stands where it did at the start):
      - the arguments it reads (function.stack_arguments, (offset, bytes) from SP at the start): decompiler/stackargs.py
        lowers MEMORY_SP past them as the function starts and stores their registers there, sets its callees' from
        what it pushed, and puts MEMORY_SP back before every way out;
      - a register it saves as it starts and puts back from the same place on every way out (movem, LINK's A6) keeps
        that place as a slot, which preserved.py drops as in any other function.
    Requires STACK_ARGUMENTS (the arguments' registers). A StackError where the code sets SP to something else than SP
    plus a value or a frame (FRAME_REGISTERS), or where SP is known and differs from what the ways out need."""
    if not STACK_ARGUMENTS:
        raise StackError(f"{function.name}: SP that slots cannot follow, and no stack arguments")
    states = positions(function)
    saved = saved_places(function, states)
    arguments = set()
    for label, block in function.blocks.items():
        for statement, (sp, frames, temps) in zip(block.statements + [block.end], states.get(label, ())):
            for address, size in accesses(statement):
                offset = offset_of(address, sp, temps, frames)
                if offset is None or offset + size <= 0:
                    continue
                if offset < cpu.current.return_address_bytes:
                    raise StackError(f"{function.name}: reads its return address")
                arguments.add((offset, size))

    def register(node):
        if isinstance(node, ir.Reg) and node.index == cpu.current.sp:
            return ir.Reg(MEMORY_SP, node.bits)
        return None
    for label, block in function.blocks.items():
        known = states.get(label) or [(None, {}, {})] * (len(block.statements) + 1)
        statements = []
        for statement, (sp, frames, temps) in zip(block.statements + [block.end], known):
            def slot(node):
                if isinstance(node, ir.Load):
                    offset = offset_of(node.address, sp, temps, frames)
                    if offset is not None and all(byte in saved for byte in range(offset, offset + node.bits // 8)):
                        return ir.Stack(offset, node.bits)
                return None
            if isinstance(statement, ir.Store):
                offset = offset_of(statement.address, sp, temps, frames)
                if offset is not None and all(byte in saved for byte in range(offset, offset + statement.bits // 8)):
                    stored = ir.SetStack(offset, ir.rebuild(ir.rebuild(statement.value, slot), register),
                                         statement.bits)
                    if hasattr(statement, "origin"):
                        stored.origin = statement.origin
                    statements.append(stored)
                    continue
            if isinstance(statement, ir.Call):
                statement.memory_sp = sp    # (where SP stands at the call, if known: an argument a slot holds)
            ir.map_statement(statement, slot)
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                moved = ir.SetReg(MEMORY_SP, statement.value)
                if hasattr(statement, "origin"):
                    moved.origin = statement.origin
                statement = moved
            ir.map_statement(statement, register)
            if statement is not block.end:
                statements.append(statement)
        block.statements = statements
        if isinstance(block.end, ir.TailCall):
            block.end.sp = 0    # (where SP stands as it jumps: the callee's arguments are the function's own places)
    function.exits_caller = False
    function.memory_frame = False
    function.memory_stack = True
    function.memory_whole = True
    function.stack_arguments = sorted(arguments)
    function.saved_places = saved
    return {label: found[0][0] for label, found in states.items()}


def accesses(statement):
    """(address, bytes) of every memory access in 'statement'"""
    found = [(statement.address, statement.bits // 8)] if isinstance(statement, ir.Store) else []
    for expression in ir.statement_expressions(statement):
        found += [(node.address, node.bits // 8) for node in ir.walk(expression) if isinstance(node, ir.Load)]
    return found


def stack_derived(expression, derived, frames):
    """Whether 'expression' is SP, a frame register or a temporary that holds one, plus or minus something"""
    return any(isinstance(node, ir.Reg) and (node.index == cpu.current.sp or node.index in frames)
               or isinstance(node, ir.Temp) and node.name in derived for node in ir.walk(expression))


def walk(function, block, sp, frames):
    """[(SP's offset or None, the frame registers' offsets, the temporaries' that hold a stack address)] before each
    statement of 'block' and at its end, from SP and the frames at its start: SP set from SP plus a value the code
    computes is None from there, set from anything but SP or a frame a StackError"""
    frames = dict(frames)
    temps = {}
    derived = set()
    found = []
    for statement in block.statements:
        found.append((sp, dict(frames), dict(temps)))
        if isinstance(statement, ir.SetTemp):
            name = statement.temp.name
            offset = offset_of(statement.value, sp, temps, frames)
            if offset is None:
                temps.pop(name, None)
            else:
                temps[name] = offset
            if stack_derived(statement.value, derived, frames):
                derived.add(name)
            else:
                derived.discard(name)
        elif isinstance(statement, ir.SetReg) and statement.index in FRAME_REGISTERS:
            offset = offset_of(statement.value, sp, temps, frames)
            if offset is None:
                frames.pop(statement.index, None)
            else:
                frames[statement.index] = offset
        elif isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
            if not stack_derived(statement.value, derived, frames):
                if ends_callers_frame(function, block, statement):
                    raise EndsCallersFrame(f"{function.name}: SP set to {statement.value}, a frame it did not make")
                raise StackError(f"{function.name}: SP set to {statement.value}")
            sp = offset_of(statement.value, sp, temps, frames)
    found.append((sp, frames, temps))
    return found


def counted_back(block):
    """SP's offset before each statement of a block that leaves the function (a return, a jump to another function) and at
    its end, counted back from the end, where SP stands where it did at the start, to the last statement that sets SP
    from something else than SP plus a constant; None before that"""
    sp, temps, run = 0, {}, 0
    found = []
    for statement in block.statements:
        found.append((run, sp))
        if isinstance(statement, ir.SetTemp):
            offset = offset_of(statement.value, sp, temps)
            if offset is None:
                temps.pop(statement.temp.name, None)
            else:
                temps[statement.temp.name] = offset
        elif isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
            new = offset_of(statement.value, sp, temps)
            if new is None:
                run, sp, temps = run + 1, 0, {}    # (a new run, relative to what SP was set to)
            else:
                sp = new
    found.append((run, sp))
    return [offset - sp if where == run else None for where, offset in found]


def positions(function):
    """{label: [(SP's offset or None, the frame registers' offsets, the temporaries' offsets)] before each statement and at
    the end}: where every way that reaches a block agrees, followed from the start; else, in a block that leaves the
    function, counted back from its end"""
    start = {function.entry: (0, {})}
    pending = [function.entry]
    while pending:
        label = pending.pop()
        sp, frames, _ = walk(function, function.blocks[label], *start[label])[-1]
        for successor in function.blocks[label].successors():
            if successor not in function.blocks:
                continue
            old = start.get(successor)
            new = (sp, dict(frames)) if old is None else (
                old[0] if old[0] == sp else None, {index: offset for index, offset in old[1].items()
                                                   if frames.get(index) == offset})
            if new != old:
                start[successor] = new
                pending.append(successor)
    found = {}
    for label, (sp, frames) in start.items():
        block = function.blocks[label]
        forward = walk(function, block, sp, frames)
        leaves = isinstance(block.end, (ir.Return, ir.TailCall))
        if leaves and forward[-1][0] is not None and forward[-1][0] != 0 \
                and not getattr(block.end, "unreached", False):
            raise StackError(f"{function.name}: returns with SP {forward[-1][0]:+d} from where it started")
        back = counted_back(block) if leaves else [None] * len(forward)
        temps = {}
        states = []
        for index, (ahead, frames, _) in enumerate(forward):
            sp = ahead if ahead is not None else back[index]
            if ahead is not None and back[index] is not None and ahead != back[index]:
                raise StackError(f"{function.name}: SP {ahead} and {back[index]} at {label}")
            states.append((sp, frames, dict(temps)))
            if index < len(block.statements) and isinstance(block.statements[index], ir.SetTemp):
                statement = block.statements[index]
                offset = offset_of(statement.value, sp, temps, frames)
                if offset is None:
                    temps.pop(statement.temp.name, None)
                else:
                    temps[statement.temp.name] = offset
        found[label] = states
    return found


def saved_places(function, states):
    """The bytes of the stack (offsets from SP at the start) where the function saves a register as it starts, from
    which every way out puts it back, and which nothing else reads or writes where SP is known"""
    predecessors = {}
    for label, block in function.blocks.items():
        for successor in block.successors():
            predecessors.setdefault(successor, []).append(label)
    prologue = [function.entry]
    while isinstance(function.blocks[prologue[-1]].end, ir.Goto):
        following = function.blocks[prologue[-1]].end.target
        if following in prologue or following not in states or predecessors.get(following) != [prologue[-1]]:
            break
        prologue.append(following)

    def place(address, size, sp, frames, temps):
        offset = offset_of(address, sp, temps, frames)
        return None if offset is None or offset >= 0 else frozenset(range(offset, offset + size))

    saves = {}           # {register: bytes}
    written = set()
    values = {}          # what the prologue's temporaries hold
    done = False
    for label in prologue:
        if done or label not in states:
            break
        for statement, (sp, frames, temps) in zip(function.blocks[label].statements, states[label]):
            if isinstance(statement, ir.Call):
                done = True
                break
            if isinstance(statement, ir.SetTemp):
                values[statement.temp.name] = ir.rebuild(statement.value, lambda node: values.get(node.name)
                                                         if isinstance(node, ir.Temp) else None)
            elif isinstance(statement, ir.Store):
                value = ir.rebuild(statement.value, lambda node: values.get(node.name)
                                   if isinstance(node, ir.Temp) else None)
                registers = {node.index for node in ir.walk(value) if isinstance(node, ir.Reg)}
                bytes_ = place(statement.address, statement.bits // 8, sp, frames, temps)
                if bytes_ and len(registers) == 1 and not any(isinstance(node, (ir.Load, ir.Temp))
                                                              for node in ir.walk(value)):
                    register = registers.pop()
                    if register not in written and register != cpu.current.sp:
                        saves[register] = saves.get(register, frozenset()) | bytes_
            elif isinstance(statement, ir.SetReg):
                written.add(statement.index)
    exits = [label for label, block in function.blocks.items()
             if isinstance(block.end, (ir.Return, ir.TailCall)) and label in states]
    restored = []
    for label in exits:
        found = {}
        loads = {}       # {temporary: bytes of the stack it read}
        for statement, (sp, frames, temps) in zip(function.blocks[label].statements, states[label]):
            read = set()
            for expression in ir.statement_expressions(statement):
                for node in ir.walk(expression):
                    if isinstance(node, ir.Load):
                        bytes_ = place(node.address, node.bits // 8, sp, frames, temps)
                        read.add(bytes_)
                    elif isinstance(node, ir.Temp) and node.name in loads:
                        read.add(loads[node.name])
            if isinstance(statement, ir.SetTemp):
                if len(read) == 1:
                    loads[statement.temp.name] = next(iter(read))
            elif isinstance(statement, ir.SetReg):
                if len(read) == 1 and None not in read:
                    found[statement.index] = next(iter(read))
                else:
                    found.pop(statement.index, None)
        restored.append(found)
    places = {register: bytes_ for register, bytes_ in saves.items()
              if exits and all(found.get(register) == bytes_ for found in restored)}
    # (and nothing else where SP is known reads or writes them)
    claimed = set().union(*places.values()) if places else set()
    for label, block in function.blocks.items():
        for statement, (sp, frames, temps) in zip(block.statements + [block.end], states.get(label, ())):
            for address, size in accesses(statement):
                bytes_ = place(address, size, sp, frames, temps)
                if bytes_ and bytes_ & claimed and not any(bytes_ <= kept for kept in places.values()):
                    for register in [register for register, kept in places.items() if kept & bytes_]:
                        del places[register]
                    claimed = set().union(*places.values()) if places else set()
    return set().union(*places.values()) if places else set()


def addresses_left(function):
    """Whether a stack address still serves as a value after slots() (its 'stack_address' marker)."""
    return any(isinstance(node, ir.Op) and node.name == "stack_address"
               for block in function.blocks.values() for statement in block.statements + [block.end]
               for expression in ir.statement_expressions(statement) for node in ir.walk(expression))


def leftovers(function):
    """Statements that still read or set SP after analyse()."""
    found = []
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            if isinstance(statement, ir.SetReg) and statement.index == cpu.current.sp:
                found.append(statement)
            elif any(mentions_sp(expression) for expression in ir.statement_expressions(statement)):
                found.append(statement)
    return found
