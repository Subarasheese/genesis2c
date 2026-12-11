"""
Name:        domains.py
Description: which part of the game each function belongs to, for the folders of the C: input, graphics, sound,
             system or game (the SNES's tools/core/snes/domains.py, with the Mega Drive's hardware)

The console says it by its hardware, the same for any game, so the functions are sorted by what they touch:
  - graphics: the VDP's ports (C00000-C0000F: data, control, the H/V counter), and the work RAM a DMA the code sets up
    copies to VRAM, CRAM or VSRAM (the buffers it draws into: Sonic's sprite table, its palettes);
  - sound: the Z80's side (A00000-A0FFFF: its RAM and the YM2612), its bus request and reset (A11100, A11200), the
    PSG (C00011-C00017);
  - input: the I/O ports of the pads and the expansion port (A10003-A1001F);
  - system: the rest of the board's registers (the version register, TMSS, the cartridge's mapper), and the code the
    68000 enters by itself (the reset and the interrupts' handlers);
  - game: work RAM, the game's own state.
A store through a pointer the code works out (an object's field, "$12(A0)") is work RAM, the game's.
A function that touches the VDP, the sound or the pads goes where most of those accesses are, however much work RAM
it writes besides (a pad reader stores what it read; a routine that sends the VDP a DMA takes the Z80's bus around
it); else one that touches the other registers is system; else one whose work RAM stores go mostly to the buffers a
DMA sends to the VDP is graphics; else game. The code the 68000 enters by itself is always system. A function that
touches nothing (it only computes, or only calls) goes where all the functions it calls are, else where all its
callers are, else to game. The names of the functions play no part: a game without any is sorted the same.
"""
from collections import Counter

from v60 import ir

DOMAINS = ("input", "graphics", "sound", "system", "game")
WORK_RAM = 0xFF0000
STACK_POINTER = 15      # (A7: a store through it is the stack, no state of the game's)


def register(address):
    """The board's register (or the Z80's side) a 24-bit address reaches, or None"""
    address &= 0xFFFFFF
    return address if 0xA00000 <= address < 0xE00000 else None


def work_ram(address):
    """The place in work RAM (FF0000-FFFFFF, mirrored from E00000) a 24-bit address reaches, or None"""
    address &= 0xFFFFFF
    return WORK_RAM | (address & 0xFFFF) if address >= 0xE00000 else None


def register_domain(address):
    if 0xC00000 <= address < 0xC00020:
        return "sound" if 0xC00010 <= address < 0xC00018 else "graphics"
    if 0xA00000 <= address < 0xA10000 or 0xA11100 <= address < 0xA11300:
        return "sound"
    if 0xA10002 <= address < 0xA10020:
        return "input"
    return "system"


OPERATIONS = {"add": lambda a, b: a + b, "sub": lambda a, b: a - b, "and": lambda a, b: a & b,
              "or": lambda a, b: a | b, "xor": lambda a, b: a ^ b, "shl": lambda a, b: a << b,
              "shr": lambda a, b: a >> b}


def folded(node, known):
    """The value of an expression where it is a constant ('known': the registers and temporaries the block set to
    one before), else None"""
    if isinstance(node, ir.Const):
        return node.value
    if isinstance(node, ir.Reg):
        return known.get(("r", node.index))
    if isinstance(node, ir.Temp):
        return known.get(("t", node.name))
    if not isinstance(node, ir.Op):
        return None
    args = [folded(arg, known) for arg in node.args]
    if any(arg is None for arg in args):
        return None
    mask = (1 << node.bits) - 1
    if node.name in ("zext", "trunc"):
        return args[0] & mask
    if node.name == "sext":
        width = node.args[0].bits
        value = args[0] & ((1 << width) - 1)
        return (value - (1 << width) if value >> (width - 1) else value) & mask
    if node.name in OPERATIONS and len(args) == 2:
        return OPERATIONS[node.name](*args) & mask
    return None


def base(address, known):
    """The constant an address is, or starts from (plus an index), or None"""
    value = folded(address, known)
    if value is not None:
        return value
    if isinstance(address, ir.Op) and address.name == "add":
        for arg in address.args:
            value = folded(arg, known)
            if value is not None and (value & 0xFFFFFF) >= 0xA00000:
                return value    # (a base in the board's registers or the work RAM, plus an index; a small number
                                # is a displacement from a pointer: "$24(A0)", an object's field)
    return None


def pointer_bases(function):
    """{register: the address it holds}: the registers the function sets to one constant only, and otherwise only
    steps by constants ("lea $FFF800, A2" then "move.l D0, (A2)+" in a loop: the sprite table's place)"""
    constants, steps, others = {}, set(), set()
    for block in function.blocks.values():
        temps = {}
        for statement in block.statements:
            if isinstance(statement, ir.SetTemp):
                temps[statement.temp.name] = statement.value
            if not isinstance(statement, ir.SetReg):
                continue
            value = statement.value
            if isinstance(value, ir.Temp):
                value = temps.get(value.name, value)
            if isinstance(value, ir.Const):
                constants.setdefault(statement.index, set()).add(value.value & 0xFFFFFF)
            elif isinstance(value, ir.Op) and value.name in ("add", "sub") and \
                    any(isinstance(arg, ir.Reg) and arg.index == statement.index for arg in value.args) and \
                    any(isinstance(arg, ir.Const) for arg in value.args):
                steps.add(statement.index)
            else:
                others.add(statement.index)
    return {index: next(iter(values)) for index, values in constants.items()
            if len(values) == 1 and index not in others and next(iter(values)) >= 0xA00000}


def accesses(function):
    """[(kind 'load' or 'store', the address's constant base, bits, the stored constant or None)], in the order of
    each block's statements, with what each block sets to constants followed through it"""
    found = []
    pointers = pointer_bases(function)
    for block in function.blocks.values():
        known = {}
        for statement in block.statements + ([block.end] if block.end is not None else []):
            if isinstance(statement, ir.Store):
                where = base(statement.address, known)
                if where is None:
                    held = [pointers[node.index] for node in ir.walk(statement.address)
                            if isinstance(node, ir.Reg) and node.index in pointers]
                    where = held[0] if len(held) == 1 else None
                if where is not None:
                    found.append(("store", where & 0xFFFFFF, statement.bits, folded(statement.value, known)))
                elif not any(isinstance(node, ir.Stack) or isinstance(node, ir.Reg) and node.index == STACK_POINTER
                             for node in ir.walk(statement.address)):
                    found.append(("store", None, statement.bits, None))    # (through a pointer: an object's field)
            for expression in ir.statement_expressions(statement):
                for node in ir.walk(expression):
                    if isinstance(node, ir.Load):
                        where = base(node.address, known)
                        if where is not None:
                            found.append(("load", where & 0xFFFFFF, node.bits, None))
            if isinstance(statement, ir.SetReg):
                known[("r", statement.index)] = folded(statement.value, known)
            elif isinstance(statement, ir.SetTemp):
                known[("t", statement.temp.name)] = folded(statement.value, known)
            elif isinstance(statement, (ir.Call, ir.Effect)):
                known = {}
    return found


def dma_buffers(functions):
    """[(first, last)]: the work RAM a DMA copies to the VDP, where a function sets one up with constants (the VDP's
    registers 13-17 written through the control port: the length in words, the source in words)"""
    found = []
    for function in functions.values():
        registers = {}
        for kind, where, bits, value in accesses(function):
            if kind != "store" or value is None or where not in (0xC00004, 0xC00006):
                continue
            words = [value >> 16 & 0xFFFF, value & 0xFFFF] if bits == 32 else [value & 0xFFFF]
            for word in words:
                if word & 0xE000 == 0x8000:        # (a register write: 100r rrrr vvvv vvvv)
                    registers[word >> 8 & 0x1F] = word & 0xFF
            if all(number in registers for number in (0x13, 0x14, 0x15, 0x16, 0x17)) \
                    and not registers[0x17] & 0x80:
                source = (registers[0x17] << 16 | registers[0x16] << 8 | registers[0x15]) << 1
                length = (registers[0x14] << 8 | registers[0x13] or 0x10000) << 1
                place = work_ram(source)
                if place is not None:
                    found.append((place, place + length - 1))
                for number in (0x13, 0x14, 0x15, 0x16, 0x17):
                    del registers[number]
    return found


def call_links(functions):
    """({entry: its callers}, {entry: what it calls}) among 'functions'"""
    callers = {entry: set() for entry in functions}
    callees = {entry: set() for entry in functions}
    for entry, function in functions.items():
        for block in function.blocks.values():
            for statement in block.statements + ([block.end] if block.end is not None else []):
                targets = []
                if isinstance(statement, ir.Call) and getattr(statement, "slot", None) is None:
                    targets = [statement.target] if statement.target is not None \
                        else list(getattr(statement, "choices", None) or ())
                elif isinstance(statement, ir.TailCall):
                    targets = [statement.target]
                for target in targets:
                    target = ir.function_of(target) if target not in callers else target
                    if target in callers and target != entry:
                        callers[target].add(entry)
                        callees[entry].add(target)
    return callers, callees


def classify(functions, roots, reasons=None):
    """{entry: domain} for every function of 'functions' (entry -> decompiler Function); 'roots' the functions the
    68000 enters by itself; 'reasons', a dict, gets {entry: why} and {"buffers": the DMA's buffers}"""
    buffers = dma_buffers(functions)
    if reasons is not None:
        reasons["buffers"] = sorted(set(buffers))
    domains = {}
    for entry, function in functions.items():
        counts = Counter()
        for kind, where, bits, value in accesses(function):
            if where is None:
                counts["game"] += 1     # (a store through a pointer the block does not set: the game's state)
                continue
            if register(where) is not None:
                counts[register_domain(where)] += 1
                continue
            place = work_ram(where)
            if place is not None and kind == "store":
                drawn = any(first <= place <= last for first, last in buffers)
                counts["drawn" if drawn else "game"] += 1
        if reasons is not None:
            reasons[entry] = ", ".join(f"{name} {count}" for name, count in sorted(counts.items())) or "nothing"
        if entry in roots:
            domains[entry] = "system"
        elif counts:
            hardware = {domain: counts[domain] for domain in ("graphics", "sound", "input") if counts[domain]}
            if hardware:
                domains[entry] = max(hardware, key=lambda domain: (hardware[domain], -DOMAINS.index(domain)))
            elif counts["system"]:
                domains[entry] = "system"
            elif counts["drawn"] >= counts["game"]:
                domains[entry] = "graphics"
            else:
                domains[entry] = "game"
        else:
            domains[entry] = None
    callers, callees = call_links(functions)
    # (a function that touches nothing goes where all it calls is, else where its callers all are, once those are
    # known)
    for links in (callees, callers):
        changed = True
        while changed:
            changed = False
            for entry in functions:
                if domains[entry] is not None:
                    continue
                theirs = {domains[other] for other in links[entry]}
                if len(theirs) == 1 and None not in theirs:
                    domains[entry] = theirs.pop()
                    changed = True
                    if reasons is not None:
                        reasons[entry] = f"as all its {'callees' if links is callees else 'callers'}"
    return {entry: domain or "game" for entry, domain in domains.items()}
