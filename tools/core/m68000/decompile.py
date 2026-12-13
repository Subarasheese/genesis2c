# license:BSD-3-Clause
# copyright-holders:the SNES_TO_C contributors
"""
Name:        decompile.py
Description: decompiles a 68000 program into readable C, one C function per original function
Version:     0.1.0
Created:     29-10-2026
Modified:    24-11-2026

Usage: python tools/decompile.py [rom folder or .zip] [--check] [--checks] [--trace] [--out DIR] [--symbols FILE]
                                 [--variables FILE]
       (the core's decompile.py runs this when the game's profile says DECOMPILER = "m68000.decompile")
  --check     build every function's IR and report what does not lift, without writing anything
  --checks    a jump through a table with an index the table does not have stops the program (invalid_jump)
  --trace     every function and block reports itself when it runs (game_trace, runtime/src/game_program.c: the
              last ones are shown when the program stops)
  --out       where to write the C (src/ by default)
  --symbols   the names to use instead of symbols.txt
  --variables also list every function's local variables and the instructions that write them

The program goes through the decompiler the V60 and Z80 programs go through (decompiler/), with the 68000's
profile (decompiler/cpu.py): m68000/function.py splits it into functions from the static analysis (symbols.txt,
no traces) and lifts them, the passes work out what each function takes and hands back, and m68000/emit.py writes
them. It writes src/: game.h (prototypes, file by file, and the addresses of the code the program keeps as
values), ram.h (the variables, the tables, the board's registers), the functions' files (symbols.txt's file lines
lay them out; game_NN.c without them) and table.c (the code the board runs by address: the vectors' handlers,
the reset; the registry of the tables the game loads by name). Beside the build, in build/decompile/: index.txt
(where each function is, its callers and callees).

The functions the board puts its own in place of (runtime/replaced.txt, a name a line: the boot's ROM test, which
sums chips the game does not have) are written as BOARD_ORIGINAL(name), and declared both ways in game.h; a port's
console build's (console/replaced.txt, where a port has one) as CONSOLE_ORIGINAL(name), the same way.
"""
import copy
import dataclasses
import re
import sys
import time
from collections import Counter
from pathlib import Path

import game_profile  # noqa: E402  (the game's: its root, its ROM set, its settings)
import disassemble  # noqa: E402
from decompile import call_results, fewer_controls, fewer_write_backs, grouped_prototypes  # noqa: E402
from decompile import replaced_functions, source_files, twin, write_sources, write_variables  # noqa: E402
from decompile import write_backs  # noqa: E402
from decompile import name_params_by_use  # noqa: E402
from decompiler import carried  # noqa: E402
from decompiler import cleanup  # noqa: E402
from decompiler import conditions  # noqa: E402
from decompiler import cpu  # noqa: E402
from decompiler import dataflow  # noqa: E402
from decompiler import emit as decompiler_emit  # noqa: E402
from decompiler import expressions  # noqa: E402
from decompiler import knownbits  # noqa: E402
from decompiler import pointers  # noqa: E402
from decompiler import preserved  # noqa: E402
from decompiler import signatures  # noqa: E402
from decompiler import stack  # noqa: E402
from decompiler import stackargs  # noqa: E402
from decompiler import structure  # noqa: E402
from decompiler import variables  # noqa: E402
from decompiler.gotos import GotoError  # noqa: E402
from v60 import ir  # noqa: E402

from . import analysis  # noqa: E402
from . import emit  # noqa: E402
from . import function as functions  # noqa: E402
from . import lift  # noqa: E402

ROOT = game_profile.ROOT
SYMBOLS = ROOT / "symbols.txt"
REPORTS = ROOT / "build" / "decompile"
CREATED = getattr(game_profile, "DECOMPILED", "29-10-2026")    # when src/ was first written
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
REGISTERS = {name: index for index, name in cpu.M68000.register_names.items()}    # param and local lines
INTERRUPT_VECTORS = range(25, 32)    # the autovectors: the board's interrupts
# names the runtime the decompiled code includes already uses (game/support.h, m68000/ops.h)
TAKEN = {"frame_wait", "take_interrupts", "write_status", "return_from_exception", "stop", "reset_devices",
         "game_code", "game_code_count", "game_entry", "game_tables", "game_table_count", "invalid_jump", "invalid_call", "main",
         "mem_read8", "mem_read16", "mem_read32", "mem_write8", "mem_write16", "mem_write32", "ram", "data_at"}


def configure():
    """The 68000's profile, and the program's own: no registers it keeps for the whole program, no handler slots;
    a read of a device that does something when read (the profile's EFFECT_READ_AREAS) stays even where its value
    goes unused"""
    cpu.use(cpu.M68000)
    areas = list(getattr(game_profile, "EFFECT_READ_AREAS", ()))
    cleanup.EFFECT_READS = lambda address: any(start <= (address & 0xFFFFFF) < end for start, end in areas)
    signatures.CONTEXT = ()
    signatures.SCRATCH_CONTEXT = {}
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        # (the registers as the assembly has them, state every routine shares: what crosses from one function to
        # another, a value a routine leaves in D1 for a caller three calls up, is the global variable d1; what a
        # function only uses itself stays its local. No register is a parameter or a result through a pointer)
        signatures.CONTEXT = tuple(range(15))
        signatures.SCRATCH_CONTEXT = {number: 0 for number in range(15)}
        # (each interrupt's handler runs through a wrapper that puts them back: table.c)
        dataflow.INTERRUPTS_PUT_BACK = True
        # (what a routine leaves in one is live only where some code reads it, not where routines only hand it on to
        # each other round the main loop: the least outputs, the context's too)
        dataflow.LEAST_OUTPUTS = True
        dataflow.LEAST_CONTEXT = True
    signatures.CONSTANT = {}
    signatures.INITIAL = {}
    dataflow.HANDLER_SLOTS = ()
    dataflow.WORKLIST = True
    # (the profile's PASSES_BY_PART, off by default: what a function reads to hand back a register, part by part)
    dataflow.PASSES_BY_PART = getattr(game_profile, "PASSES_BY_PART", False)
    # LINK A6's frames (the compiler's) followed as the stack's slots (the profile's LINK_FRAMES; off, a LINK stops the function)
    stack.FRAME_REGISTERS = frozenset({14}) if getattr(game_profile, "LINK_FRAMES", False) else frozenset()
    # the arguments the compiler's functions pass on the stack are registers of the data flow (the profile's STACK_ARGUMENTS,
    # off by default: decompiler/stackargs.py)
    stack.STACK_ARGUMENTS = getattr(game_profile, "STACK_ARGUMENTS", False)
    # a function that hands on an address in its own stack (a buffer a callee fills, one it walks with an address
    # register) keeps its stack in the console's memory, at the global stack_pointer (the profile's MEMORY_STACK, off
    # by default: the C writer refuses such a function; decompiler/stack.py ADDRESSES_IN_MEMORY)
    stack.ADDRESSES_IN_MEMORY = MEMORY_STACK
    if MEMORY_STACK:
        profile = cpu.current
        cpu.use(dataclasses.replace(profile, registers=profile.registers + (stack.MEMORY_SP,),
                                    register_bits={**profile.register_bits, stack.MEMORY_SP: 32},
                                    register_names={**profile.register_names, stack.MEMORY_SP: "stack_pointer"},
                                    variable_names={**profile.variable_names, stack.MEMORY_SP: "stack_pointer"}))
        signatures.CONTEXT = (stack.MEMORY_SP,)
    # (and UNCHANGED_PARTS: "bset #7, D7" writes D7's low byte only)
    dataflow.UNCHANGED_PARTS = getattr(game_profile, "UNCHANGED_PARTS", False)
    # (and NARROW_OUTPUTS: what a function hands back is what its callers read once everything is known)
    dataflow.NARROW_OUTPUTS = getattr(game_profile, "NARROW_OUTPUTS", False)
    # (and CHOSEN_IN_ORDER: a web symbols.txt names twice takes the name of its definition first in the program)
    variables.CHOSEN_IN_ORDER = getattr(game_profile, "CHOSEN_IN_ORDER", False)
    # (and JOIN_KEPT_PARTS: a part written into a register whose rest is read afterwards is the same variable)
    variables.JOIN_KEPT_PARTS = getattr(game_profile, "JOIN_KEPT_PARTS", False)
    expressions.PARTIAL_WRITES_STAY = variables.JOIN_KEPT_PARTS    # (and stays a statement: x = (x & ~0xFFu) | y)
    expressions.QUOTIENT_HELPERS = False      # (the 68000's divu: remainder and quotient in one register)
    knownbits.SIGN_EXTENSIONS = True
    decompiler_emit.WIDENED_INDEXES = True


# the profile's CARRIED_REGISTERS, off by default: what the registers carry from one function to a later one that no
# call links to it (decompiler/carried.py) is in global variables, part by part, the rest in locals and parameters
# (with the registers all globals, GLOBAL_REGISTERS, nothing is left for it to do)
CARRIED = getattr(game_profile, "CARRIED_REGISTERS", False) and not getattr(game_profile, "GLOBAL_REGISTERS", False)
# a driver's second view of the program, written after it (None: none): READING_VIEW(out_dir, files, texts), with
# {entry: its function's C} (the Mega Drive's: the C without its timing, genesis/reading.py)
READING_VIEW = None
# a driver's own tree of the C files (None: game_NN.c, or symbols.txt's file lines): SOURCE_TREE(built, entries,
# the functions the processor enters by itself) -> [(path without .c, description, entries)]
SOURCE_TREE = None
MEMORY_STACK = getattr(game_profile, "MEMORY_STACK", False)
# the virtual registers that hold the carried parts: VIRTUAL_BASE + the register (past the V60's numbers the
# decompiler knows: R20 and R23 are OutRunners' context registers, R26-R33 its string moves and stack)
VIRTUAL_BASE = 40
# and those of what a function hands from routine to routine ("register a5 NAME FUNCTION": the object loop), one after
# another from here, past the virtual registers of what the frame carries
SEEDED_BASE = 56


def load_program(source):
    image = game_profile.rom.build_program(game_profile.rom.load_set(source))
    return functions.Program(image, analysis.load_symbols(SYMBOLS))


def build_functions(program):
    builder = functions.Builder(program)
    built = {}
    failures = []
    for entry in sorted(program.entries):
        if entry in functions.SHARED_TAILS or entry in functions.FRAME_BUILDERS:
            continue    # (each function that reaches it has it as its own blocks; each call of a frame builder is its
            # instructions in the caller)
        try:
            built[entry] = builder.build(entry)
        except lift.Unsupported as problem:
            failures.append((entry, str(problem)))
    return built, failures


def interrupt_handlers(program):
    found = {program.handlers[vector - 1] for vector in INTERRUPT_VECTORS}
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        # (an interrupt whose vector is the reset's starts the console again: it never comes back to the code it
        # interrupted, and reads nothing of it)
        found.discard(program.handlers[0])
    return sorted(found)


def popped_registers(program, handler):
    """The numbers of the registers a handler's code pops (movem.l (A7)+, move.l (A7)+): those it saved"""
    found = set()
    for instruction in program.bodies.get(handler, {}).values():
        operands = instruction.operands
        if len(operands) != 2 or operands[0].mode != "postinc" or operands[0].reg != "A7":
            continue
        if operands[1].mode == "reglist":
            names = operands[1].registers
        elif operands[1].mode in ("areg", "dreg"):
            names = [operands[1].reg]
        else:
            continue
        found |= {int(name[1]) + (8 if name[0] == "A" else 0) for name in names}
    return found


def runtime_handlers(program):
    """The handlers the runtime calls by address, with no parameters (table.c's game_code): all the vectors'. (A
    console's driver may say fewer: those of the reset and the interrupts, the exceptions' handlers being called by
    the C of the instructions that take them.)"""
    return program.handlers


def open_entries(program, built):
    """The functions nothing reaches: no call, tail call or switch leads to them, and no vector"""
    reached = set(program.handlers)
    for function in built.values():
        for block in function.blocks.values():
            for statement in block.statements + [block.end]:
                if isinstance(statement, ir.Call):
                    reached |= {statement.target} if statement.target is not None else set(statement.choices)
                elif isinstance(statement, ir.TailCall):
                    reached.add(statement.target)
    return {entry for entry in built if entry not in reached}


def declared_results(program, open_entries):
    entries = {name: entry for entry, name in program.names.items()}
    found = {}
    for function_name, register in disassemble.load_names(SYMBOLS, REGISTERS).results:
        entry = entries.get(function_name)
        if entry is None:
            raise SystemExit(f"{SYMBOLS.name}: a result of {function_name}, which is no function")
        if entry not in open_entries:
            raise SystemExit(f"{SYMBOLS.name}: a result of {function_name}, whose callers say what it hands back")
        found.setdefault(entry, set()).add(register)
    return found


def analyse(program, built):
    """Stack slots, preserved registers and the data flow summaries, in place"""
    for entry in left_out(program, built):
        del built[entry]
    if stack.FRAME_REGISTERS:
        stack.FRAME_READERS = frame_readers(built, stack.FRAME_REGISTERS) | stack.FRAME_LEAVERS
    stack.CORE_TARGETS = frozenset(entry for entry, function in built.items() if getattr(function, "on_core", False))
    for function in built.values():
        stack.analyse(function)
    if stack.STACK_ARGUMENTS:
        stackargs.apply(built)
    exiting = stack.link_caller_exits(built)
    # (whether a call returned past its caller is a result the callee always hands back, and the caller that returns
    # for it clears it: a caller further up never takes it for a return past itself, Sonic 2's 013DE8 in the object
    # loop)
    stack.caller_exits_always_said(built, exiting)
    stack.caller_exits_consumed(built, exiting)
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        # (what an interrupt may read of the code it interrupts: the registers its handlers' own code reads memory
        # through, dataflow.py)
        dataflow.INTERRUPT_REGISTERS = frozenset(index for handler in interrupt_handlers(program) if handler in built
                                                 for index in address_registers(built[handler]))
    flow = dataflow.Program(built, program.analysis, interrupt_handlers(program), signatures.CONTEXT)
    signatures.OPEN = open_entries(program, built)
    flow.declared = declared_results(program, signatures.OPEN)
    flow.never_return = {program.handlers[0]}
    # (the reset starts with the registers as the board has them at power on, 0 as the reference has them, and the
    # stack pointer the vector gives: what it reads of them before it sets them is no parameter, whatever runs on
    # into it, Sonic 3's 000200)
    flow.zeroed[program.handlers[0]] = {(variable[0], variable[1]) for variable in dataflow.TRACKED
                                        if not (variable[0] == "r" and variable[1] == lift.SP)}
    flow.solve()
    # (with the registers globals the board runs each handler through a wrapper that saves and puts back all of them,
    # table.c: the handler's own movem saves and puts back go, as for a register a function keeps as a local)
    wrapped = set(program.handlers[1:]) if getattr(game_profile, "GLOBAL_REGISTERS", False) else set()
    while sum(len(preserved.analyse(function, flow.call_writes,
                                    context=() if function.entry in wrapped else signatures.CONTEXT))
              for function in built.values()):
        flow.solve()
    # a function that hands on an address in its stack keeps its frame in memory, once its slots have served its
    # arguments and the registers it saves (the profile's MEMORY_STACK: decompiler/stack.py to_memory)
    framed = [function for function in built.values() if getattr(function, "memory_frame", False)]
    for function in framed:
        stack.to_memory(function)
    if framed:
        flow.reset()
        flow.solve()
    changed = sum(conditions.recover(function, flow) for function in built.values())
    if changed:
        flow.reset()
        flow.solve()
    flow.shrink_outputs()
    flow.conditions_recovered = changed
    return flow


def by_value(found):
    """{function: the registers it takes by value} (as emit.py's by_value): its callers work out what they pass it
    as the original does"""
    arguments = {}
    for entry, signature in found.items():
        registers = {value[1] for value in signature.params - signature.results if value[0] == "r"}
        returned = next(iter(signature.results)) if len(signature.results) == 1 else None
        if returned is not None and returned[0] == "r" and returned in signature.params:
            registers.add(returned[1])
        arguments[entry] = registers
    return arguments


def carry(program, built, flow, found):
    """What the registers carry from one function to a later one in the virtual registers, global variables in C
    (decompiler/carried.py), and the data flow and signatures solved again with them: (flow, signatures, {register:
    its virtual register} of those that carry something)"""
    # (the profile's CARRIED_CUTS, off by default: a parameter a function reads for itself, or a result it works out,
    # stays its own, the carried value crossing by a copy)
    carried.CUT_OWN_PORTS = getattr(game_profile, "CARRIED_CUTS", False)
    # the functions that hand what a register holds from one routine to the next ("register a5 NAME FUNCTION")
    known = disassemble.load_names(SYMBOLS, REGISTERS)
    by_name = {name: entry for entry, name in program.names.items()}
    seeds = []
    for (function_name, index) in sorted(known.carried_seeds):
        if function_name not in by_name:
            raise SystemExit(f"{SYMBOLS.name}: a register line for '{function_name}', which is no function")
        seeds.append((by_name[function_name], index))
    # (only the registers a handler reads memory through when the run that found them said so: decompile_genesis.py
    # --carried-registers)
    registers = getattr(game_profile, "CARRIED_ONLY", None) or range(15)
    analysis = carried.Analysis(flow, built, found, by_value(found), registers, seeds=seeds)
    virtual = {(index, None): VIRTUAL_BASE + index for index in range(15)}
    for number, key in enumerate(sorted(key for key in analysis.carried_groups() if key[1] is not None)):
        virtual[key] = SEEDED_BASE + number
    if max(virtual.values()) >= 64:
        raise SystemExit("more carried registers than the decompiler numbers")
    # a function that puts a register back gives its callers what they had: the virtual register too, which is a
    # global the code it calls in between may change, so none of that may happen (it would be a saved copy in the C)
    carrying = analysis.carried_parts()
    for entry, function in built.items():
        for index in set(getattr(function, "preserved", ())) & set(carrying):
            if analysis.carries_through(function, index):
                raise SystemExit(f"{entry:06X} puts back {cpu.current.register_names.get(index)}, part of which the "
                                 "code it runs carries")
    moved = analysis.split(built, virtual)
    if not moved:
        return flow, found, {}
    used = {number: key for key, number in virtual.items() if number in moved}
    for function in built.values():
        kept = set(getattr(function, "preserved", ()))
        function.preserved = kept | {number for number, key in used.items() if key[0] in kept}
    profile = cpu.current
    # (a value a function keeps a while in a virtual register before the global's is a local named after the global,
    # screen_x_high_2: the virtual register's number, r41, is no name)
    globals_named = {}
    for number, (index, seed) in used.items():
        name = known.registers.get(index) if seed is None else known.carried_seeds.get((program.names[seed], index))
        if name is not None:
            globals_named[number] = name
    cpu.use(dataclasses.replace(profile, registers=profile.registers + tuple(sorted(used)),
                                register_bits={**profile.register_bits, **{number: 32 for number in used}},
                                variable_names={**profile.variable_names, **globals_named}))
    signatures.CONTEXT = tuple(sorted(used)) + ((stack.MEMORY_SP,) if MEMORY_STACK else ())
    # (no part of them is live where a function ends but what its callers read: decompiler/cleanup.py context_live)
    signatures.SCRATCH_CONTEXT = {number: 0 for number in used}
    recovered = flow.conditions_recovered
    flow = dataflow.Program(built, program.analysis, interrupt_handlers(program), signatures.CONTEXT)
    # (of the virtual registers, only the parts something carries: an interrupt reads those, and a copy of a local
    # into one reads no more of the register than those)
    flow.context = frozenset(("r", virtual[key], part) for key, parts in analysis.carried_groups().items()
                             if key in virtual and virtual[key] in used for part in parts)
    flow.declared = declared_results(program, signatures.OPEN)
    flow.solve()
    flow.shrink_outputs()
    flow.conditions_recovered = recovered
    return flow, signatures.compute(flow), {number: (key[0], None if key[1] is None else program.names[key[1]])
                                            for number, key in sorted(used.items())}


def frame_readers(built, registers):
    """The functions that read one of the frame 'registers' and never set it (stack.FRAME_READERS), and those that
    call one without setting it: they read their caller's frame through it"""
    reads, sets, calls = set(), set(), {}
    for entry, function in built.items():
        for block in function.blocks.values():
            for statement in block.statements + [block.end]:
                if isinstance(statement, ir.SetReg) and statement.index in registers:
                    sets.add(entry)
                if isinstance(statement, ir.Call):
                    targets = [statement.target] if statement.target is not None else list(statement.choices)
                    calls.setdefault(entry, set()).update(ir.function_of(target) for target in targets)
                elif isinstance(statement, ir.TailCall):
                    calls.setdefault(entry, set()).add(statement.target)
                for expression in ir.statement_expressions(statement):
                    if any(isinstance(node, ir.Reg) and node.index in registers for node in ir.walk(expression)):
                        reads.add(entry)
    found = reads - sets
    grown = True
    while grown:
        grown = False
        for entry, targets in calls.items():
            if entry not in found and entry not in sets and targets & found:
                found.add(entry)
                grown = True
    return frozenset(found)


def drop_dead_merges(function, after):
    """A byte or word written into a register keeps the register's other bits: "d0 = (d0 & ~0xFFFFu) | t4". Where
    nothing reads those bits before they are set again ('after': the parts live after each statement), the write
    is the value alone, "d0 = t4". How many it changed"""
    changed = 0
    for block in function.blocks.values():
        for statement in block.statements:
            if not isinstance(statement, ir.SetReg) or id(statement) not in after:
                continue
            value = statement.value
            if not (isinstance(value, ir.Op) and value.name == "or" and len(value.args) == 2):
                continue
            for kept, rest in (value.args, value.args[::-1]):
                if isinstance(kept, ir.Op) and kept.name == "and" and len(kept.args) == 2 \
                        and kept.args[0] == ir.Reg(statement.index) and isinstance(kept.args[1], ir.Const) \
                        and not dataflow.register_parts(statement.index, kept.args[1].value) & after[id(statement)]:
                    statement.value = rest if rest.bits == 32 else ir.zext(rest, 32)
                    changed += 1
                    break
    return changed


FLAG_BASE = 40      # (the flags' virtual registers, share_flags: the carried registers' numbers, which go unused then)


def share_flags(program, built, flow, found):
    """With the registers globals (the profile's GLOBAL_REGISTERS), the flags one function hands another as well: the
    condition codes are the 68000's state as its registers are, and a routine that leaves the extend bit for the next
    one's addx or roxl leaves it there. Each flag some function takes or hands back becomes a virtual register, in the
    context: a global where its value crosses from one function to another, a local where it does not; (flow,
    signatures) solved again with them"""
    crossing = sorted({value[1] for signature in found.values() for value in signature.params | signature.results
                       if value[0] == "f"})
    if not crossing:
        return flow, found
    number = {name: FLAG_BASE + i for i, name in enumerate(crossing)}

    def change(node):
        if isinstance(node, ir.Flag) and node.name in number:
            # (a flag's register only ever holds 0 or 1: read whole, "zero" rather than "zero & 1u")
            return ir.Reg(number[node.name], 1)
        return None
    for function in built.values():
        for block in function.blocks.values():
            statements = []
            for statement in block.statements:
                ir.map_statement(statement, change)
                if isinstance(statement, ir.SetFlag) and statement.name in number:
                    statement = ir.SetReg(number[statement.name], ir.zext(statement.value, 32))
                statements.append(statement)
            block.statements = statements
            ir.map_statement(block.end, change)
    profile = cpu.current
    named = {number[name]: profile.flag_names[name] for name in crossing}
    cpu.use(dataclasses.replace(profile, registers=profile.registers + tuple(sorted(named)),
                                register_bits={**profile.register_bits, **{n: 32 for n in named}},
                                register_names={**profile.register_names, **named},
                                variable_names={**profile.variable_names, **named}))
    signatures.CONTEXT = tuple(signatures.CONTEXT) + tuple(sorted(named))
    signatures.SCRATCH_CONTEXT = {**signatures.SCRATCH_CONTEXT, **{n: 0 for n in named}}
    recovered = flow.conditions_recovered
    never_return = flow.never_return
    flow = dataflow.Program(built, program.analysis, interrupt_handlers(program), signatures.CONTEXT)
    flow.declared = declared_results(program, signatures.OPEN)
    flow.never_return = never_return
    flow.quiet = frozenset(variable for n in named for variable in dataflow.register_parts(n, dataflow.FULL))
    flow.zeroed[program.handlers[0]] = {(variable[0], variable[1]) for variable in dataflow.TRACKED
                                        if not (variable[0] == "r" and variable[1] == lift.SP)}
    flow.solve()
    flow.shrink_outputs()
    flow.conditions_recovered = recovered
    return flow, signatures.compute(flow)


def left_out(program, built):
    """The code nothing runs (symbols.txt's unreached_) whose stack no function of its own can have, which no function
    calls or jumps to: Sonic Spinball's 0D54C8, the end of 0D527A past the jump that closes its loop, puts back the
    registers 0D527A saved and returns with SP 20 bytes above where it started. Left out of the C (only these: the
    other unreached code is written as before)."""
    found = []
    for entry in sorted(getattr(program, "unreached", ())):
        if entry not in built:
            continue
        try:
            stack.analyse(copy.deepcopy(built[entry]))
            continue
        except stack.StackError:
            pass
        for function in built.values():
            for block in function.blocks.values():
                for statement in block.statements + [block.end]:
                    targets = ([statement.target] if statement.target is not None else list(statement.choices)) \
                        if isinstance(statement, ir.Call) else [statement.target] if isinstance(statement, ir.TailCall) else []
                    if any(target is not None and target & 0xFFFFFF == entry for target in targets):
                        raise SystemExit(f"{entry:06X}: unreached code whose stack cannot be followed, and "
                                         f"{function.entry:06X} goes there")
        found.append(entry)
    return found


def check(program):
    built, failures = build_functions(program)
    for entry in left_out(program, built):
        print(f"left out:   {entry:06X} (unreached code whose stack is no function's)")
        del built[entry]
    for entry, function in built.items():
        try:
            stack.analyse(function)
        except stack.StackError as problem:
            failures.append((entry, str(problem)))
            continue
        left = stack.leftovers(function)
        if left:
            failures.append((entry, f"{len(left)} statements still use SP, the first: {left[0]}"))
    if stack.STACK_ARGUMENTS:
        failed = {entry for entry, _ in failures}
        model = stackargs.apply({entry: function for entry, function in built.items() if entry not in failed})
        failures.extend(sorted(model.problems.items()))
    ends = Counter(type(block.end).__name__ for function in built.values() for block in function.blocks.values())
    print(f"functions:  {len(built)}")
    print(f"blocks:     {sum(ends.values())}")
    print("block ends: " + ", ".join(f"{kind} {count}" for kind, count in ends.most_common()))
    print(f"problems:   {len(failures)}")
    for entry, problem in failures[:40]:
        print(f"  {entry:06X}  {problem}")
    return 1 if failures else 0


def file_header(name, description):
    """The header every file of the project starts with, for a file this program writes."""
    return ("/**\n"
            f" *    Name:        {name}\n"
            f" *    Description: {description}\n"
            " *    Version:     0.1.0\n"
            f" *    Created:     {CREATED}\n"
            f" *    Modified:    {time.strftime('%d-%m-%Y')}\n"
            " *\n"
            f" *    {game_profile.GAME}: the game's {game_profile.CPU} program decompiled into C by\n"
            " *    tools/decompile.py, with the names of symbols.txt.\n"
            " */\n")


def game_files(entries):
    return source_files(SYMBOLS, entries, lambda entry: entry, "game_{number:02}",
                        "the game's functions, part {number:02} (in the order of their 68000 addresses)")


def code_values(program):
    """Code addresses the program holds as values (lea, pea, movea.l #, move.l # of a function's address, and
    what the analysis saw stored in the objects' fields): NAME_ADDRESS in the C"""
    found = set()
    for instruction in program.analysis.instructions.values():
        if instruction.mnemonic not in ("lea", "pea", "movea", "move") or not instruction.operands:
            continue
        source = instruction.operands[0]
        if source.mode in ("abs_short", "abs_long", "pc_disp") and instruction.mnemonic in ("lea", "pea"):
            value = source.value & 0xFFFFFF
        elif source.mode == "immediate" and instruction.size == "l":
            value = source.value & 0xFFFFFF
        else:
            continue
        if value in program.entries and value >= analysis.CODE_START:
            found.add(value)
    for values in program.analysis.object_fields.values():
        found |= {value for kind, value in values if kind == analysis.CONSTANT and value in program.entries}
    return found


def referenced_addresses(program):
    """The program's addresses below 0x10000 its instructions name as data addresses (lea and pea of an absolute or
    PC-relative place, an absolute operand, a long immediate the code moves as an address): a number of the C with one
    of these values is an address, not a count (the profile's ADDRESS_REFERENCES). Code is left out (its addresses
    are NAME_ADDRESS), and so are the multiples of 0x100, as likely a count as an address"""
    code = program.analysis.owner
    found = set()
    for instruction in program.analysis.instructions.values():
        for position, operand in enumerate(instruction.operands):
            if operand.mode in ("abs_short", "abs_long", "pc_disp"):
                value = operand.value & 0xFFFFFF
            elif operand.mode == "immediate" and position == 0 and instruction.size == "l" \
                    and instruction.mnemonic in ("move", "movea"):
                value = operand.value & 0xFFFFFF
            else:
                continue
            if analysis.CODE_START <= value < 0x10000 and value & 0xFF and value not in code:
                found.add(value)
    return found


def write_index(out_dir, program, built, flow, names, texts, entries, files):
    callers = {entry: set() for entry in built}
    callees = {entry: set() for entry in built}
    for entry, function in built.items():
        for block in function.blocks.values():
            for statement in block.statements + [block.end]:
                targets = []
                if isinstance(statement, ir.Call):
                    targets = [statement.target] if statement.target is not None else list(statement.choices)
                elif isinstance(statement, ir.TailCall):
                    targets = [statement.target]
                for target in targets:
                    if target in built:
                        callees[entry].add(target)
                        callers[target].add(entry)
    executed = set()
    traces = sorted((ROOT / "build" / "scenarios").glob("*/executed.txt"))
    if traces:
        found, _ = disassemble.load_trace(traces, fold_mirrors=False)
        executed = {address & 0xFFFFFF for address in found}
    location = {}
    for path, _, members in files:
        for entry in members:
            location[entry] = f"{path}.c"
    lines = ["# function  name  instructions  ran-in-a-scenario  file",
             "#   calls: ...   called by: ..."]
    for entry in entries:
        body = program.bodies[entry]
        ran = sum(1 for address in body if address in executed)
        lines.append(f"{entry:06X}  {names[entry]}  {len(body)}  {ran}/{len(body)}  {location.get(entry, '')}")
        lines.append("    calls: " + " ".join(sorted(names[target] for target in callees[entry])))
        lines.append("    called by: " + " ".join(sorted(names[caller] for caller in callers[entry])))
    (out_dir / "index.txt").write_text("\n".join(lines) + "\n", encoding="ascii")


def table_registry(named, loaded):
    """The C of the registry of the tables the game loads (each table's pointer, name, address and the width
    of its elements, which the loader turns to the host's byte order)"""
    lines = [f"const void *{name}_data;" for _, name in loaded]
    lines += ["", "/* the tables the game loads from its assets: their names, addresses, pointers and the bytes of",
              "   their elements (the loader puts each element in the host's byte order) */",
              "const game_table game_tables[] =", "{"]
    for address, name in loaded:
        item = named.tables.get(address)
        size = item.bits // 8 if item is not None else 1
        if item is None and address in pointers.RECORD_TABLES and pointers.RECORDS_LOADED_WHOLE:
            size = pointers.STRUCTS[pointers.RECORD_TABLES[address][1]]    # (a record at a time)
        lines.append(f"\t{{ \"{name}\", 0x{address:06X}u, &{name}_data, {size} }},")
    lines += ["};", "", f"const size_t game_table_count = {len(loaded)};"]
    return lines


def address_registers(function):
    """The registers a function's own code reads or writes memory through (in the address of a load or a store,
    through the temporaries of its block)"""
    found = set()
    for block in function.blocks.values():
        temps = {}

        def through(value, depth=0):
            for node in ir.walk(value):
                if isinstance(node, ir.Reg):
                    found.add(node.index)
                elif isinstance(node, ir.Temp) and node.name in temps and depth < 8:
                    through(temps[node.name], depth + 1)
        for statement in block.statements:
            if isinstance(statement, ir.SetTemp):
                if isinstance(statement.value, ir.Load):
                    through(statement.value.address)
                temps[statement.temp.name] = statement.value
            elif isinstance(statement, ir.Store):
                through(statement.address)
    return found


def write_c(program, out_dir, variables_path=None, trace=False):
    built, failures = build_functions(program)
    if failures:
        raise SystemExit(f"{len(failures)} functions do not lift, the first: {failures[0][0]:06X} {failures[0][1]}")
    flow = analyse(program, built)
    found = signatures.compute(flow)
    carrying = {}
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        flow, found = share_flags(program, built, flow, found)
    if CARRIED:
        flow, found, carrying = carry(program, built, flow, found)
    names = dict(program.names)
    for entry, function_name in names.items():
        if not IDENTIFIER.match(function_name) or function_name in TAKEN:
            raise SystemExit(f"{entry:06X}: '{function_name}' cannot be a C function name")
    if len(set(names.values())) != len(names):
        raise SystemExit("two functions share a name")

    before = sum(len(block.statements) for function in built.values() for block in function.blocks.values())
    known = disassemble.load_names(SYMBOLS, REGISTERS)
    # a register symbols.txt types where an instruction writes it stays a variable where its one use is an
    # access's address, so that the access reads as the structure's field
    expressions.KEEP_SITES = {(spot, int(value[1:])) for (_, spot, value) in known.local_structs
                              if spot != "entry" and value.startswith("r")}
    arguments = by_value(found)
    whole = set()
    live_after = {}
    live_at_start = {}
    # (the profile's CONSTANT_TABLE_BASES, off by default: a load through a register that holds a table's address on
    # every way to it reads that table, expressions.table_bases)
    code = program.analysis.owner

    def is_table(value):
        return analysis.CODE_START <= value < emit.PROGRAM_AREA[1] and value not in code
    table_bases = getattr(game_profile, "CONSTANT_TABLE_BASES", False)
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        flow.passed = flow.passed_live()
    for entry, function in built.items():
        expressions.drop_repacks(function, flow)
        after, start = cleanup.eliminate(flow, function, found[entry].results, signatures.CONTEXT, arguments)
        expressions.tidy(function, flow, after, whole)
        results_of_calls = call_results(function, found, flow)
        if expressions.propagate_constants(function, results_of_calls, signatures.CONTEXT) \
                | expressions.fold_kept_constants(function, results_of_calls, signatures.CONTEXT) \
                | (expressions.table_bases(function, results_of_calls, signatures.CONTEXT, is_table)
                   if table_bases else 0):
            after, start = cleanup.eliminate(flow, function, found[entry].results, signatures.CONTEXT, arguments)
            expressions.tidy(function, flow, after, whole)
        if expressions.inline_registers(function, flow, after, whole):
            expressions.simplify_function(function)
        if expressions.switch_values(function, flow):
            after, start = cleanup.eliminate(flow, function, found[entry].results, signatures.CONTEXT, arguments)
            expressions.tidy(function, flow, after, whole)
        if getattr(game_profile, "GLOBAL_REGISTERS", False) and drop_dead_merges(function, after):
            after, start = cleanup.eliminate(flow, function, found[entry].results, signatures.CONTEXT, arguments)
            expressions.tidy(function, flow, after, whole)
        live_after[entry] = after
        live_at_start[entry] = start
    results_of_calls = {entry: call_results(function, found, flow) for entry, function in built.items()}
    closed = set(signatures.OPEN) | set(program.handlers)
    # (a result's bits the function does not write are the caller's: only the written ones are known)
    parts = dict(dataflow.PARTS)
    written = {entry: {} for entry in built}
    for entry, summary in flow.summaries.items():
        for variable in summary.writes:
            if variable[0] == "r":
                written[entry][variable[1]] = written[entry].get(variable[1], 0) | parts[variable[2]]
    passed, handed = knownbits.across(built, found, signatures.CONTEXT, results_of_calls, closed, written=written)
    for entry, function in built.items():
        knownbits.simplify(function, found[entry], signatures.CONTEXT, results_of_calls[entry], passed.get(entry),
                           handed)
        expressions.simplify_function(function)

    check_clashes(known)
    emit.use_memory_map(known)
    # the names a "STRUCT@BASE" may give its base by: the program's data and its tables
    pointers.BASES = {symbol.name: address for address, symbol in program.symbols.items() if symbol.kind == "data"}
    pointers.BASES.update({name: address for address, (name, _) in known.tables.items()})
    entries_by_name = {name: entry for entry, name in names.items()}
    variable_addresses = {name: address for address, (name, _) in known.variables.items()}

    def hinted_kind(struct):
        # &NAME: a pointer to that variable; none: an address no structure's, whatever starts there (pointers.OFFSET)
        if struct == "none":
            return pointers.OFFSET
        return ("global", variable_addresses[struct[1:]]) if struct.startswith("&") else pointers.link_kind(struct)
    hints = {}
    for (function_name, register), struct in known.param_structs.items():
        if function_name in entries_by_name:
            hints.setdefault(entries_by_name[function_name], {})[register] = pointers.link_kind(struct)
    site_hints = {}
    for (function_name, spot, value), struct in known.local_structs.items():
        if not value.startswith("r"):
            continue
        if spot == "entry" and function_name in entries_by_name:
            hints.setdefault(entries_by_name[function_name], {})[int(value[1:])] = hinted_kind(struct)
        elif spot != "entry":
            site_hints[(spot, int(value[1:]))] = hinted_kind(struct)
    # (what a param or local line says a register points at, the global that carries it there points at too: the
    # object loop's A5 is the animations a walk's routine reads where an enemy turns)
    for number, (index, _) in carrying.items():
        for entry_hints in hints.values():
            if index in entry_hints:
                entry_hints.setdefault(number, entry_hints[index])
        for (spot, register), kind in list(site_hints.items()):
            if register == index:
                site_hints.setdefault((spot, number), kind)
    families, global_families, scoped_targets = object_families(known, names)
    pointers.CONTEXT_HANDED_BACK_READ = bool(getattr(game_profile, "GLOBAL_REGISTERS", False))
    typing = pointers.Program(built, flow, found, results_of_calls, signatures.CONTEXT, known.targets, hints,
                              site_hints, scoped_targets, families, global_families)
    fields, accesses = typing.run()
    joined_writes = join_long_writes(built, fields, accesses, live_after)
    through = [(hit[1], hit[2]) for found_fields in fields.values() for hit in found_fields.values()
               if hit[0] == "global"]
    data_names = {address: symbol.name for address, symbol in program.symbols.items() if symbol.kind == "data"}
    pieces = piece_names()
    data_names.update(pieces)
    emit.CODE_BYTES = set(program.analysis.owner)
    emit.PIECE_STARTS = sorted(pieces)
    from decompiler import memory
    named = emit.Memory(known, memory.accesses_of(built.values()) + through, data_names)

    always = {entry: set(summary.always) for entry, summary in flow.summaries.items()}
    emitter = emit.Emitter(built, found, names, signatures.CONTEXT, set(), named, always, program.mem.r32, trace)
    # what a register carries is the global symbols.txt's register line names for it (register d7 NAME), what one
    # function hands from routine to routine the one its line names with that function (register a5 NAME FUNCTION)
    emitter.register_names = {}
    for number, (index, seed) in carrying.items():
        name = known.registers.get(index) if seed is None else known.carried_seeds.get((seed, index))
        if name is not None:
            emitter.register_names[number] = name
    unused = sorted(name for index, name in known.registers.items() if (index, None) not in carrying.values())
    unused += sorted(name for (seed, index), name in known.carried_seeds.items() if (index, seed) not in carrying.values())
    if unused:
        raise SystemExit(f"{SYMBOLS.name} names what registers carry that carry nothing: " + ", ".join(unused))
    emitter.layouts = pointers.Layouts(accesses, known)
    emitter.reroll_statements = True
    emitter.writes = {entry: set(summary.writes) for entry, summary in flow.summaries.items()}
    emitter.param_pointers = {entry: set(kinds) for entry, kinds in hints.items()}
    emitter.flow = flow
    emitter.result_bits = dict(cleanup.RESULT_BITS)
    emitter.code_addresses = {address: names[address] + "_ADDRESS" for address in code_values(program)}
    # (the profile's ADDRESS_REFERENCES, off by default: a number below 0x10000 an instruction names as a data address
    # is that address, named by the data around it or reported as an address printed as a number)
    if getattr(game_profile, "ADDRESS_REFERENCES", False):
        emitter.referenced = referenced_addresses(program)
    emitter.data_labels = {address: name for address, name in data_names.items() if address not in named.tables}
    emitter.code_labels = {address: symbol.name for address, symbol in program.symbols.items() if symbol.kind == "code"}
    emitter.comments = dict(known.comments)
    emitter.constants = dict(known.constants)
    emitter.replaced = replaced_functions([(ROOT / "runtime" / "replaced.txt", "BOARD_ORIGINAL"),
                                           (ROOT / "console" / "replaced.txt", "CONSOLE_ORIGINAL")])
    unknown = sorted({function_name for function_name, _ in known.params if function_name not in entries_by_name}
                     | {function_name for function_name, _, _ in known.locals if function_name not in entries_by_name})
    if unknown:
        print(f"{SYMBOLS.name} names parameters or locals of functions that are not in the program: "
              + ", ".join(unknown[:5]))
    emitter.param_names = {(entries_by_name[function_name], register): name
                           for (function_name, register), name in known.params.items()
                           if function_name in entries_by_name}
    emitter.result_names = {(entries_by_name[function_name], register): name
                            for (function_name, register), name in known.results.items()
                            if function_name in entries_by_name}
    emitter.local_sites = {(spot, value): name for (function_name, spot, value), name in known.locals.items()
                           if spot != "entry"}
    emitter.local_names = {(entries_by_name[function_name], spot, value): name
                           for (function_name, spot, value), name in known.locals.items()
                           if spot == "entry" and function_name in entries_by_name}

    joined = {}
    for entry, function in built.items():
        notes = (live_after[entry], fields[entry])
        # (with the registers globals no function hands results back through pointers, but the ways out joined
        # into one can still say a function with fewer control variables or lines: tried for every function)
        if emitter.by_pointer(entry) or getattr(game_profile, "GLOBAL_REGISTERS", False):
            joined[entry] = []
            for tail_calls, meet in ((False, False), (True, False), (False, True), (True, True)):
                way = twin(function, notes)
                structure.join_exits(way, notes, tail_calls)
                way.meet_at_exit = meet
                structure.split_loop_entries(way, notes)
                joined[entry].append(way)
            structure.split_small_exits(function, notes)
        structure.split_loop_entries(function, notes)
    if getattr(game_profile, "LOOP_COUNTERS", False):
        # (the profile's LOOP_COUNTERS: the variable a dbcc counts down is the loop's count)
        decompiler_emit.COUNTER_SITES = frozenset(address for address, instruction in program.analysis.instructions.items()
                                                  if instruction.mnemonic == "dbcc")
    writers = {entry: emit.Writer(emitter, function, live_after[entry], fields[entry], live_at_start[entry])
               for entry, function in built.items()}
    if decompiler_emit.PARAMS_BY_USE:
        name_params_by_use(emitter, writers, lambda entry: emit.Writer(emitter, built[entry], live_after[entry],
                                                                        fields[entry], live_at_start[entry]))
    texts = {}
    problems = []
    for entry, writer in writers.items():
        try:
            texts[entry] = writer.write()
        except (decompiler_emit.EmitError, GotoError) as problem:
            problems.append((entry, str(problem)))
    emitter.shared_results = decompiler_emit.shared_results(texts.values())
    for entry in texts:
        if emitter.shared_results.get(emitter.names.get(entry)):
            texts[entry] = writers[entry].write()
    for entry in joined:
        for way in joined[entry] if entry in texts else ():
            other = emit.Writer(emitter, way, live_after[entry], fields[entry], live_at_start[entry])
            try:
                text = other.write()
            except (decompiler_emit.EmitError, GotoError):
                continue
            if fewer_write_backs(text, texts[entry]):
                writers[entry], texts[entry] = other, text
    split = fewer_controls(
        texts, writers,
        lambda entry, way: emit.Writer(emitter, way, live_after[entry], fields[entry], live_at_start[entry]),
        lambda entry: (live_after[entry], fields[entry]))
    emitter.shared_results = decompiler_emit.shared_results(texts.values())
    for entry in set(joined) | split:
        if entry in texts and emitter.shared_results.get(emitter.names.get(entry)):
            texts[entry] = writers[entry].write()
    if getattr(game_profile, "NAME_ROM_ADDRESSES", False):
        # (the program's addresses the C would print as numbers, "x = 0x500D2u", each a label of its own,
        # rom_0500D2: the same value, said to be a place in the ROM; the functions that use them written again)
        unnamed = {address: users for address, users in emitter.raw_addresses.items()
                   if analysis.CODE_START <= address < emit.PROGRAM_AREA[1] and address not in emitter.data_labels}
        if unnamed:
            emitter.data_labels.update({address: f"rom_{address:06X}" for address in unnamed})
            by_name = {function_name: entry for entry, function_name in names.items()}
            for entry in sorted({by_name[user] for users in unnamed.values() for user in users if user in by_name}):
                if entry in texts:
                    writers[entry].written = None    # (its statements printed again, with the names)
                    texts[entry] = writers[entry].write()
            emitter.raw_addresses = {}
        # (and the work RAM's places the code points at that no variable names: unk_FFC900_ADDRESS)
        if emitter.raw_ram:
            emitter.ram_labels = {address: f"unk_{address:06X}" for address in sorted(emitter.raw_ram)}
            for entry in texts:
                writers[entry].written = None
                texts[entry] = writers[entry].write()
    if problems:
        for entry, problem in problems[:30]:
            print(f"  {entry:06X}  {problem}")
        # (and those that only hand their frame to a callee that reads it, which return as any function does:
        # decompile_genesis.py keeps their callers in C)
        lending = [entry for entry, problem in problems if "hands its stack frame" in problem]
        raise SystemExit(f"{len(problems)} functions could not be written: "
                         + " ".join(f"{entry:06X}" for entry, _ in problems)
                         + ("; frames: " + " ".join(f"{entry:06X}" for entry in lending) if lending else ""))
    if variables_path is not None:
        write_variables(variables_path, writers, names, texts)
    texts = {entry: named.indexed_uses(text) for entry, text in texts.items()}
    check_notes(fields)

    out_dir.mkdir(parents=True, exist_ok=True)
    entries = sorted(built)
    if SOURCE_TREE is not None:
        # (the driver's tree: each function in a folder of what it does, genesis/domains.py)
        files = SOURCE_TREE(built, entries, [program.handlers[0]] + list(runtime_handlers(program)))
        kept_folders = ()
    else:
        files = game_files(entries)
        kept_folders = ("sound",)
        if any(Path(path).parts[0] == "sound" for path, _, _ in files):
            raise SystemExit(f"{SYMBOLS.name}: a file of the program in sound/, which is the sound program's")
    prototypes = grouped_prototypes(files, lambda entry: emitter.prototype(entry) + (
        ";\n" + emitter.definition(entry) if names[entry] in emitter.replaced else ""))
    addresses = [f"#define {name} 0x{address:06X}u"
                 for address, name in sorted({**emitter.case_addresses, **emitter.code_addresses}.items())]
    guard = game_profile.GUARD
    globals_names = [emitter.context_name(number) for number in signatures.CONTEXT if number != stack.MEMORY_SP]
    carried_text = ""
    if MEMORY_STACK:
        carried_text = ("/* the stack of the functions that hand on an address in it, in the console's memory "
                        "(decompiler/stack.py\n   MEMORY_SP) */\nextern uint32_t "
                        f"{emitter.context_name(stack.MEMORY_SP)};\n\n")
    global_registers = bool(getattr(game_profile, "GLOBAL_REGISTERS", False))
    if CARRIED or global_registers:
        # what the code carries in its registers from one routine to a later one, each with what symbols.txt says of
        # it (a comment line by its name)
        carried_text += ("/* the 68000's registers, as the game's routines share them: a value one routine leaves "
                         "in a register for\n   another to read (a function's own values are its locals) */\n"
                         if global_registers else
                         "/* what the code leaves in its registers for later code to read, kept as the game's state "
                         "(the parts of\n   them no routine sets before it reads: decompiler/carried.py) */\n")
        for name in globals_names:
            said = known.comments.get(name)
            if said:
                carried_text += "\n".join(decompiler_emit.comment_lines(said)) + "\n"
            carried_text += f"extern uint32_t {name};\n"
        carried_text += "\n"
    (out_dir / "game.h").write_text(
        file_header("game.h", "prototypes of the game's functions and the addresses of the code it holds as values")
        + f"#ifndef {guard}_GAME_H\n#define {guard}_GAME_H\n\n"
        + "#include \"game/support.h\"\n#include \"ram.h\"\n\n" + carried_text +
        "/* where the code the program holds as values is (handlers it stores and compares), as the game's own\n"
        "   addresses */\n" + "\n".join(addresses) + "\n\n"
        + "\n".join(prototypes) + "\n\n#endif\n", encoding="ascii")
    labels = [f"#define {name}_ADDRESS 0x{address:06X}u" for address, name in sorted(emitter.data_labels.items())]
    labels += [f"#define {name}_ADDRESS 0x{address:06X}u    /* a place in the work RAM the code points at */"
               for address, name in sorted(emitter.ram_labels.items())]
    numbers = [f"#define {name} 0x{value:X}u" for value, name in sorted({(value, name) for (_, value), name
                                                                          in emitter.constants.items()})]
    (out_dir / "ram.h").write_text(
        file_header("ram.h", "the game's variables, tables, board registers and structures")
        + f"#ifndef {guard}_RAM_H\n#define {guard}_RAM_H\n\n"
        + "\n".join(named.declarations()) + "\n\n/* data in the program symbols.txt and the assets label */\n"
        + "\n".join(labels) + "\n\n/* numbers the code uses, by name (symbols.txt constant lines) */\n"
        + "\n".join(numbers) + "\n\n/* the game's structures in work RAM */\n"
        + "\n".join(emitter.layouts.declarations()) + "\n\n#endif\n", encoding="ascii")
    write_sources(out_dir, files, texts, "game.h", header=file_header, keep=kept_folders)
    if READING_VIEW is not None:
        # (a second view of the same functions: READING_VIEW says how)
        READING_VIEW(out_dir, files, texts)

    reset = program.handlers[0]
    called = runtime_handlers(program)
    # (a handler that hands back a register it does not put back, and takes nothing: Gunstar Heroes' vertical
    # blank leaves A6 changed; the runtime calls it through a function that drops that, and the code it interrupts,
    # which keeps its registers in variables, does not see it: the frame check says whether any read it)
    wrappers = {handler: emitter.wrapper(handler) for handler in sorted(set(called)) if handler in names
                and handler != reset and emitter.wrapper(handler) is not None and not emitter.by_value(handler)}
    if getattr(game_profile, "GLOBAL_REGISTERS", False):
        # (the registers shared as globals: an interrupt's handler saves the registers as it starts and puts them
        # back before it returns (movem), so the code it interrupts finds them as it left them; its wrapper does)
        register_names = [emitter.context_name(number) for number in signatures.CONTEXT]
        for handler in sorted(set(called) - {reset}):
            if handler not in names:
                continue
            inner = names[handler]
            # (a handler that takes stack arguments reads its exception's frame, Sonic 3's 000584 the interrupted
            # code's place, which the C has nowhere: decompile_genesis.py runs it on the translated instructions)
            prototype = re.search(r"\b" + re.escape(inner) + r"\(([^)]*)\)", texts.get(handler, ""))
            taken = prototype.group(1).strip() if prototype else "void"
            if taken not in ("", "void"):
                raise SystemExit(f"the handler at {handler:06X} takes parameters (takes "
                                 f"{[part.split()[-1] for part in taken.split(',')]}, hands back [])")
            text = ""
            if handler in wrappers:
                text = wrappers[handler].replace(f"call_{handler:06X}(void)", f"call_{handler:06X}_inner(void)")
                inner = f"call_{handler:06X}_inner"
            # (but a register the handler changes and does not put back stays as it leaves it, as on the 68000:
            # Gunstar Heroes' vertical blank sets A6 to the scroll table its horizontal blank, code in the work RAM
            # on the translated instructions, reads; the flags RTE puts back)
            summary = emitter.flow.summaries.get(handler)
            function = built.get(handler)
            written = {variable[1] for variable in summary.writes if variable[0] == "r"} if summary is not None else set()
            left = {number for number in signatures.CONTEXT
                    if isinstance(number, int) and number < 15 and number in written
                    and number not in getattr(function, "preserved", ()) and number not in popped_registers(program, handler)}
            put_back = [(i, emitter.context_name(number)) for i, number in enumerate(signatures.CONTEXT)
                        if number not in left]
            left_names = ", ".join(emitter.context_name(number) for number in sorted(left))
            text += ("\n".join(decompiler_emit.comment_lines(
                f"How the board runs {names[handler]}: the registers saved before, and put back after, as the "
                "handler does" + (f" (not {left_names}, which it leaves changed)." if left else "."))) +
                     f"\nstatic void call_{handler:06X}(void)\n{{\n"
                     f"\tconst uint32_t saved[] = {{ {', '.join(register_names)} }};\n\n\t{inner}();\n\n"
                     + "".join(f"\t{name} = saved[{i}];\n" for i, name in put_back) + "}\n")
            wrappers[handler] = text
    rows = [f"\t{{ 0x{address:06X}u, {f'call_{address:06X}' if address in wrappers else names[address]} }},"
            for address in sorted(set(called)) if address in names]
    if emitter.wrapper(reset) is not None:
        raise SystemExit(f"the reset code takes parameters (takes "
                         f"{[emitter.param_name(reset, value) for value in emitter.by_value(reset)]}, hands back "
                         f"{[emitter.param_name(reset, value) for value in emitter.by_pointer(reset)]})")
    if not CARRIED and not getattr(game_profile, "GLOBAL_REGISTERS", False):
        # (a handler that reads a register before it sets it reads what the interrupted code left there, Rock n'
        # Roll Racing's A4, the base of its variables: no caller gives it, so the C would start it at 0. Again,
        # with what the registers carry in globals: decompile_genesis.py takes this as for a handler that takes
        # parameters)
        for handler in sorted(set(called) - {reset}):
            # (only a register its own code reads memory through: what it hands its callees, or reads a part of,
            # is most often a value nothing uses, Sonic 1's vertical blank)
            zeroed = {variable[1] for variable in emitter.flow.zeroed.get(handler, ())
                      if variable[0] == "r" and variable[1] != lift.SP}
            left = sorted(zeroed & address_registers(built[handler])) if handler in built else []
            if left:
                raise SystemExit(f"the handler at {handler:06X} takes parameters (reads registers {left} that the "
                                 "interrupted code left)")
    for handler in set(called) - set(wrappers):
        if emitter.wrapper(handler) is not None:
            raise SystemExit(f"the handler at {handler:06X} takes parameters (takes "
                             f"{[emitter.param_name(handler, value) for value in emitter.by_value(handler)]}, hands back "
                             f"{[emitter.param_name(handler, value) for value in emitter.by_pointer(handler)]})")
    loaded = named.loaded_tables()
    context_text = ""
    if MEMORY_STACK:
        # (where the 68000's SP starts: the reset vector's first long)
        context_text = (f"/* the stack in memory starts where the 68000's does (game.h) */\nuint32_t "
                        f"{emitter.context_name(stack.MEMORY_SP)} = 0x{program.mem.r32(0):X}u;\n\n")
    if CARRIED or getattr(game_profile, "GLOBAL_REGISTERS", False):
        # the globals of what the registers carry, and the list the runtime keeps a copy of while an interrupt's
        # handler runs (the handler saves the registers and puts them back before it returns: game/support.h)
        context_text += (f"/* what the code carries in its registers (game.h) */\nuint32_t "
                        + ", ".join(f"{name} = 0u" for name in globals_names) + ";\n\n" if globals_names else "")
        context_text += ("/* the same, for the runtime to put back what an interrupt's handler found there when it "
                         "returns, as the\n   handler does */\n"
                         + (f"uint32_t *const game_context[] = {{ {', '.join('&' + name for name in globals_names)} }};\n"
                            if globals_names else "uint32_t *const game_context[1] = { 0 };\n")
                         + f"const size_t game_context_count = {len(globals_names)};\n\n")
    # (the registers' globals by number, D0-D7 then A0-A6, 0 for one that is no global: an interrupt taken while the
    # translated instructions run gives its handler's C the core's registers, genesis/runtime/md_machine.cpp)
    register_globals = set(globals_names) if (CARRIED or getattr(game_profile, "GLOBAL_REGISTERS", False)) else set()
    register_names = [cpu.current.register_names.get(number, "") for number in range(15)]
    context_text += ("/* the registers' globals by number (D0-D7, A0-A6), for the runtime: an interrupt taken in the "
                     "translated instructions\n   hands its handler the registers the core has */\n"
                     "uint32_t *const game_registers[15] = { "
                     + ", ".join(f"&{name}" if name in register_globals else "0" for name in register_names) + " };\n\n")
    context_text += ("/* and its flags' (extend, negative, zero, overflow, carry) */\n"
                     "uint32_t *const game_flags[5] = { "
                     + ", ".join(f"&{name}" if name in register_globals else "0"
                                 for name in ("extend", "negative", "zero", "overflow", "carry")) + " };\n\n")
    (out_dir / "table.c").write_text(
        file_header("table.c", "the code the board runs by address (the vectors' handlers), the reset entry, and "
                    "the tables the game loads by name")
        + '#include "game.h"\n\n' + context_text + "".join(text + "\n" for text in wrappers.values()) +
        "/* the handlers of the vectors (the reset, the exceptions, the interrupts), by address */\n"
        "const game_code_entry game_code[] =\n{\n" + "\n".join(rows) + "\n};\n\n"
        f"const size_t game_code_count = {len(rows)};\n\n"
        f"/* the code at the reset vector */\nvoid game_entry(void)\n{{\n\t{names[reset]}();\n}}\n\n"
        + "\n".join(table_registry(named, loaded)) + "\n", encoding="ascii")

    reports = REPORTS if out_dir.resolve() == (ROOT / "src").resolve() else out_dir
    reports.mkdir(parents=True, exist_ok=True)
    write_index(reports, program, built, flow, names, texts, entries, files)
    # the program's addresses the C uses as numbers, which nothing names yet (the meter counts them)
    kept = {names.get(entry, ""): text for entry, text in texts.items()}
    raw = []
    for address, users in sorted(emitter.raw_addresses.items()):
        if not analysis.CODE_START <= address < emit.PROGRAM_AREA[1]:
            continue    # (the work RAM's and the board's are no data of the program)
        found_in = sorted(user for user in users if re.search(rf"\b0x0*{address:X}u", kept.get(user, "")))
        if found_in:
            raw.append(f"{address:06X}  {' '.join(found_in)}")
    (reports / "unnamed_addresses.txt").write_text(
        "# addresses of the program the C uses as values that symbols.txt and the assets do not name, and the\n"
        "# functions that use them\n" + "\n".join(raw) + "\n", encoding="ascii")
    print(f"unnamed:    {len(raw)} addresses of the program used as values")
    left = sum(len(block.statements) for function in built.values() for block in function.blocks.values())
    gotos = sum(text.count("goto ") for text in texts.values())
    print(f"functions:  {len(entries)} in {out_dir}")
    print(f"statements: {left} ({before - left} dead ones removed)")
    print(f"branches:   {flow.conditions_recovered} now compare values instead of flags")
    print(f"gotos:      {gotos}, in {sum(1 for text in texts.values() if 'goto ' in text)} functions")
    print(f"tables:     {len(loaded)} the game loads by name")
    print(f"longs:      {joined_writes} written to the work RAM a half at a time, as one")
    return 0


# the statements join_long_writes() took out: kept, so that no new statement takes the id the notes knew them by
JOINED = []


def split_address(address):
    """(base, constant) of an address: a constant, or something plus a constant, or something alone"""
    if isinstance(address, ir.Const):
        return None, address.value & 0xFFFFFF
    if isinstance(address, ir.Op) and address.name == "add" and isinstance(address.args[1], ir.Const):
        return address.args[0], address.args[1].value & 0xFFFFFFFF
    return address, 0


def long_value(low, high):
    """The 32-bit value whose low half 'low' and high half 'high' are, as the lift writes a long a half at a time
    (trunc(v, 16), then trunc(v >> 16, 16); fits where the bits above are known 0), or None"""
    if isinstance(low, ir.Const) and isinstance(high, ir.Const):
        return ir.Const((high.value & 0xFFFF) << 16 | (low.value & 0xFFFF), 32)
    if not (isinstance(low, ir.Op) and low.name in ("trunc", "fits") and low.args[0].bits == 32):
        return None
    whole = low.args[0]
    if isinstance(high, ir.Op) and high.name in ("trunc", "fits"):
        shifted = high.args[0]
        if isinstance(shifted, ir.Op) and shifted.name == "shr" and shifted.args[0] == whole                 and isinstance(shifted.args[1], ir.Const) and shifted.args[1].value == 16:
            return whole
    return None


def temp_uses(function, temp):
    """How many times the function's statements read the temporary 'temp'"""
    found = 0
    for block in function.blocks.values():
        for statement in block.statements + [block.end]:
            for expression in ir.statement_expressions(statement):
                found += sum(1 for node in ir.walk(expression) if node == temp)
    return found


def in_work_ram(hit, address):
    """True when a store goes to the work RAM: a variable there (by its address, or through a pointer to it) or a
    field of one of the work RAM's structures"""
    if hit is None:
        start, constant = split_address(address)
        return start is None and emit.WORK_RAM_AREA[0] <= constant < emit.WORK_RAM_AREA[1]
    if hit[0] == "global":
        start, constant = split_address(hit[1])
        return start is None and emit.WORK_RAM_AREA[0] <= constant < emit.WORK_RAM_AREA[1]
    return hit[0] in pointers.STRUCTS and hit[0] not in pointers.ROM_STRUCTS and hit[0] not in pointers.BOARD_STRUCTS


def check_notes(fields):
    """Stops if a note of the typing goes by the id of a node nobody keeps: the notes go by id (pointers.py), and the
    id of a node gone is a new node's, which then reads as a field it is not (Streets of Rage 2's word at $5E read as
    the bytes at $DE once, whether it did by where Python put the nodes). Whatever notes a node keeps it: the typing
    (pointers.KEPT), the joined longs (JOINED), the copies of the structuring (structure.NOTED)"""
    kept = {id(node) for node in pointers.KEPT} | {id(node) for node in JOINED} | {id(node) for node in structure.NOTED}
    loose = sorted({entry for entry, found in fields.items() for key in found if isinstance(key, int) and key not in kept})
    if loose:
        raise SystemExit(f"notes of the typing by the id of a node nobody keeps, in {len(loose)} functions: "
                         + " ".join(f"{entry:06X}" for entry in loose[:8]))


def join_long_writes(built, fields, accesses, live_after):
    """The longs the 68000 writes its low word first (the read-modify-write instructions, a MOVE through -(An)): the
    lift makes them two 16-bit stores, the low half at the address plus 2, then the high half at the address
    (m68000/lift.py), as MAME's core does on the bus. In the work RAM no device sees the order of the two, and the
    two halves are one value of the program's: one 32-bit store (x += speed, not its two halves one by one). The
    notes of the typing ('fields', 'accesses') and the live registers follow. How many were joined"""
    joined = 0
    for entry, function in built.items():
        found = fields.get(entry, {})
        after = live_after.get(entry, {})
        for block in function.blocks.values():
            statements = block.statements
            index = 0
            while index + 1 < len(statements):
                low, high = statements[index], statements[index + 1]
                if not (isinstance(low, ir.Store) and isinstance(high, ir.Store) and low.bits == high.bits == 16):
                    index += 1
                    continue
                low_start, low_offset = split_address(low.address)
                high_start, high_offset = split_address(high.address)
                value = long_value(low.value, high.value)
                low_hit, high_hit = found.get(id(low)), found.get(id(high))
                if value is None or low_start != high_start or (low_offset - high_offset) & 0xFFFFFFFF != 2                         or not in_work_ram(low_hit, low.address) or not in_work_ram(high_hit, high.address):
                    index += 1
                    continue
                store = ir.Store(high.address, value, 32)
                if hasattr(high, "origin"):
                    store.origin = high.origin
                statements[index:index + 2] = [store]
                JOINED.extend((low, high))
                bound = statements[index - 1] if index else None
                if isinstance(value, ir.Temp) and isinstance(bound, ir.SetTemp) and bound.temp == value                         and temp_uses(function, value) == 1:
                    # (the value the lift bound for the two halves, worked out right before them: in the store)
                    store.value = bound.value
                    JOINED.append(statements.pop(index - 1))
                    index -= 1
                # (the store is kept for good, as the typing keeps what it notes: the notes go by id, and the id of
                # a store a later pass drops would be a new node's, which would then read as this store's field)
                JOINED.append(store)
                if high_hit is not None:
                    found[id(store)] = high_hit[:-1] + (32,) if high_hit[0] == "global" else high_hit
                    if high_hit[0] != "global" and low_hit is not None:
                        for gone in ((low_hit[0], low_hit[1], 16), (high_hit[0], high_hit[1], 16)):
                            if gone in accesses:
                                accesses.remove(gone)
                        accesses.append((high_hit[0], high_hit[1], 32))
                if id(high) in after:
                    after[id(store)] = after[id(high)]
                joined += 1
                index += 1
    return joined


def check_clashes(known):
    """Stops when a field or structure of symbols.txt has the name of a variable, table or register, which are
    macros of ram.h: the preprocessor would take the field for it"""
    macros = {name for name, _ in list(known.variables.values()) + list(known.tables.values())
              + list(known.hardware.values()) + list(known.record_tables.values())}
    macros |= {name for (struct, _, _), (name, _) in known.overlays.items() if struct == "global"}
    macros |= {name for (struct, _), found in known.scoped.items() if struct == "global" for name, _ in found.values()}
    fields = {name for name, _ in known.fields.values()} | {name for (struct, _), found in known.scoped.items()
                                                             if struct != "global" for name, _ in found.values()}
    clashes = sorted((fields | set(known.structs) | {struct.upper() for struct in known.structs}) & macros)
    if clashes:
        raise SystemExit(f"{SYMBOLS.name}: fields or structures named like a variable, table or register: "
                         + ", ".join(clashes))


def object_families(known, names):
    """({entry: family}, {entry: family}, scoped targets): the object a function of a family runs on is that
    family's, the longest family (scoped object lines) whose name starts the function's; the same for the
    families' own names of the work RAM (scoped global lines). A family's own name for a variable that says
    nothing of what it points at reads as a number in the family's code, whatever the variable's own line says"""
    object_names = sorted({family for (struct, family) in known.scoped if struct == "object"}, key=len, reverse=True)
    global_names = sorted({family for (struct, family) in known.scoped if struct == "global"}, key=len, reverse=True)
    families, global_families = {}, {}
    for entry, name in names.items():
        family = next((family for family in object_names if name == family or name.startswith(family + "_")), None)
        if family is not None:
            families[entry] = family
        family = next((family for family in global_names if name == family or name.startswith(family + "_")), None)
        if family is not None:
            global_families[entry] = family
    scoped_targets = dict(known.scoped_targets)
    for (struct, family), found_names in known.scoped.items():
        if struct == "global":
            for address, (_, kind) in found_names.items():
                scoped_targets.setdefault(("global", family, address), (None, int(kind[1:])))
    return families, global_families, scoped_targets


def piece_names():
    """{address: name} of the pieces of the program's data the assets hold (assets/data/layout.txt, which
    tools/extract_assets.py writes): the names the tables the C reads take. The pieces of the profile's
    PIECE_GROUPS_UNNAMED families give no name (a byte of code the program reads as data, which the C reaches only
    through the pointer that leads there: a number that equals its address is a number)"""
    layout = ROOT / "assets" / "data" / "layout.txt"
    unnamed = set(getattr(game_profile, "PIECE_GROUPS_UNNAMED", ()))
    found = {}
    if not layout.exists():
        return found
    for line in layout.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) >= 2 and not line.startswith("#") and not (len(parts) >= 3 and parts[2] in unnamed):
            found[int(parts[1], 16)] = parts[0]
    return found


def main(arguments):
    global SYMBOLS
    arguments = list(arguments)
    decompiler_emit.CHECKED_JUMPS = "--checks" in arguments
    out_dir = ROOT / "src"
    variables_path = None
    for option in ("--out", "--symbols", "--variables"):
        if option in arguments:
            position = arguments.index(option)
            value = Path(arguments[position + 1])
            del arguments[position:position + 2]
            if option == "--out":
                out_dir = value
            elif option == "--symbols":
                SYMBOLS = value
            else:
                variables_path = value
    checking = "--check" in arguments
    tracing = "--trace" in arguments
    arguments = [argument for argument in arguments if argument not in ("--check", "--checks", "--trace")]
    configure()
    started = time.time()
    program = load_program(Path(arguments[0]) if arguments else ROOT / "rom")
    print(f"analysis:   {len(program.entries)} functions, {time.time() - started:.0f} s")
    if checking:
        return check(program)
    return write_c(program, out_dir, variables_path, tracing)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
