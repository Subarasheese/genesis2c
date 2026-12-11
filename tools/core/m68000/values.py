"""
Name:        values.py
Description: where a 68000 jump through a register or memory goes, from the code before it: a symbolic run of the
             lifted instructions (m68000/lift.py) that leaves the target as an expression

The 68000's form of w65816/values.py, with its affine values (Lin: a constant plus symbols times coefficients). A
window is the straight-line code that leads to the jump (m68000/discover.py finds it); it runs on symbols: what the
registers hold where it starts are the symbols ('D', n) and ('A', n), what memory holds that the window did not
write is the ROM's byte at a constant ROM address, ('ram', address) for a constant address elsewhere, and
('tb', address key) for a byte read through an address the window does not know (a table's byte). At a function's
entry the stack holds the return address: the words ('ret', 'hi') and ('ret', 'lo') at A7 and A7 + 2.

A sign extension of a value that is one symbol is the symbol ('sx', bits, inner): Dispatch.entry works its value out
once the inner one is known (a table of 16-bit offsets, "move.w T(pc,d0.w),d1; jmp T(pc,d1.w)"). A sign-extended
index (d8,An,Xn.w) is taken to be the index itself: an index into a table is not negative.

What a jump's target says (classify):
    constant                    one target
    table bytes at base + k*i   a jump table: entry n is the target with i = n
    base + k*i                  a jump into code laid out in steps (a table of BRA.W): the entries are base + k*n
anything else (a pointer the game wrote in RAM elsewhere) is left to discover.py's writers.
"""
from dataclasses import dataclass, field
from itertools import count
from math import gcd

from v60 import ir

from w65816.values import Lin, sym  # noqa: F401  (the affine values are the 65816's)

from . import interpreter, lift

MAX_WINDOW = 48


class _Constants(interpreter.Machine):
    """The interpreter's operators on constants alone"""

    def __init__(self):     # noqa: D107  (no machine: constants only)
        pass


CONSTANTS = _Constants()


def signed(value, bits):
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


@dataclass
class Dispatch:
    """A resolved jump: 'targets' (constant ones) or a table read through entry(n)."""
    targets: list = field(default_factory=list)
    table: object = None        # Lin of the target, with table bytes ('tb', key)
    bytes_: dict = None         # table byte symbol -> its address Lin
    index: tuple = None         # ((symbol, coefficient), ...): entry n where they sum to stride * n
    stride: int = 0
    steps: int = 0              # a jump into code in steps: entry n at table.const + steps * n
    count: int = None           # the entries an index bounded by a mask can reach
    relative: bool = False      # the target adds the index too (an offset from the entry itself)

    def entry(self, n, read8):
        """(target, the addresses of the bytes read) of entry n."""
        if self.steps:
            return (self.table.const + self.steps * n) & 0xFFFFFF, []
        known = {}
        addresses = []
        for symbol, address in self.bytes_.items():
            a = substitute(address, self.index, n, self.stride)
            if a is None:
                return None, None
            addresses.append(a)
            value = read8(a)
            if value is None:
                return None, None
            known[symbol] = value
        target = evaluate(self.table, known)
        if target is not None and self.relative:
            target += self.stride * n
        return (None if target is None else target & 0xFFFFFF), addresses


def substitute(value, index, n, stride, known=None):
    """The constant 'value' is with the index at entry n and the symbols 'known' gives; None when it holds others."""
    total = value.const
    index_terms = dict(index) if index is not None else {}
    if index_terms:
        total += stride * n
    for s, c in value.terms.items():
        if s in index_terms:
            continue
        v = symbol_value(s, known)
        if v is None:
            return None
        total += c * v
    return total & 0xFFFFFF


def inner_of(s):
    """The value inside a compound symbol: ('sx', bits, value key) or ('and', mask, value key)"""
    return Lin(s[2][0], dict(s[2][1]))


def compound(kind, parameter, inner):
    """inner sign-extended from 'parameter' bits ('sx'), or masked with 'parameter' ('and'): a constant, or the
    symbol that stands for it until its symbols are known. A sign extension of what holds no table byte is an
    index, taken to be not negative: inner itself."""
    if kind == "and":
        if not parameter:
            return Lin(0)
        # a part of a merged value whose bits the mask does not keep drops out (the merge is of disjoint bits)
        kept = Lin(inner.const)
        for t, c in inner.terms.items():
            if c & -c == c and (bits_of(t) * c) & parameter == 0:
                continue
            kept = kept + Lin(0, {t: c})
        inner = kept
    if inner.is_const:
        return Lin(signed(inner.const, parameter) if kind == "sx" else inner.const & parameter)
    if kind == "sx" and not any(t[0] == "tb" for t in inner.terms):
        return inner
    if kind == "and" and (parameter + 1) & parameter == 0:
        # the low bits: the value itself when no term can carry past them (no constant added, each term inside)
        if not inner.const and all(c & -c == c and (bits_of(t) * c) & ~parameter == 0 for t, c in inner.terms.items()):
            return inner
    return Lin(0, {(kind, parameter, inner.key()): 1})


def bits_of(s):
    """The bits a symbol's value can have set"""
    if s[0] in ("tb", "ram"):
        return 0xFF
    if s[0] == "and":
        return s[1]
    return 0xFFFFFFFF


def fit(value, bits):
    """'value' modulo 2^bits, where an 'and' symbol whose mask keeps no bit below 'bits' (the upper part of a
    register a byte or word was written into) drops out, and one that keeps some keeps only those"""
    m = (1 << bits) - 1
    result = Lin(value.const & m)
    for s, c in value.terms.items():
        c &= m
        if not c:
            continue
        if s[0] == "and" and c & -c == c:           # times a power of two: the mask's bits that stay
            kept = s[1] & (m // c)
            if kept != s[1]:
                result = result + compound("and", kept, inner_of(s)).scale(c)
                continue
        result = result + Lin(0, {s: c})
    return result.masked(bits)


def leaves(value):
    """The plain symbols of a Lin, inside its compound ones too"""
    found = set()
    for s in value.terms:
        if s[0] in ("sx", "and"):
            found |= leaves(inner_of(s))
        else:
            found.add(s)
    return found


def replace(value, replacements):
    """'value' with the symbols 'replacements' gives a Lin for replaced, inside compound symbols too"""
    result = Lin(value.const)
    for s, c in value.terms.items():
        if s in replacements:
            part = replacements[s]
        elif s[0] in ("sx", "and"):
            part = compound(s[0], s[1], replace(inner_of(s), replacements))
        else:
            part = Lin(0, {s: 1})
        result = result + part.scale(c)
    return result


def symbol_value(s, known):
    if known is not None and s in known:
        return known[s]
    if s[0] in ("sx", "and") and known is not None:
        v = evaluate(inner_of(s), known)
        if v is None:
            return None
        return signed(v, s[1]) if s[0] == "sx" else v & s[1]
    return None


def evaluate(value, known):
    total = value.const
    for s, c in value.terms.items():
        v = symbol_value(s, known)
        if v is None:
            return None
        total += c * v
    return total & 0xFFFFFFFF


def index_of(s, c):
    """(stride, count) of an index term: an 'and' with a mask of contiguous ones steps by its lowest bit, or by
    the power of two its value is a multiple of if larger, and has mask // that + 1 values; anything else steps by
    its coefficient, unbounded."""
    if s[0] == "and":
        mask = s[1]
        inner = inner_of(s)
        grain = gcd(inner.const, *inner.terms.values())
        unit = max(mask & -mask, grain & -grain)
        if ((mask // (mask & -mask)) + 1) & (mask // (mask & -mask)) == 0:
            return c * unit, mask // unit + 1
    return c, None


def index_stride(index):
    """(stride, count) of an index of one or more terms: several step by the gcd of their strides, unbounded"""
    if len(index) == 1:
        return index_of(*index[0])
    return gcd(*(index_of(s, c)[0] for s, c in index)), None


class Evaluator:
    def __init__(self, read_rom):
        self.read_rom = read_rom          # address -> the ROM's byte, or None where there is no ROM
        self.fresh = count()

    def new(self, hint="u"):
        return sym(hint, next(self.fresh))

    def run(self, window, decode, at_entry):
        """The target Lin of the window's last instruction (a jump, call or return), or None. 'decode' gives the
        instruction at an address."""
        regs = [sym("D", n) for n in range(8)] + [sym("A", n) for n in range(8)] + [self.new(), self.new()]
        flags = {name: self.new("f") for name in lift.FLAGS}
        self.memory = {}                    # byte address key -> 8-bit Lin
        self.wide = {}                      # address key -> (bits, Lin) of a word or long store
        self.addresses = {}                 # address key -> address Lin, of what the window wrote
        if at_entry:
            self.write(regs[lift.SP], sym("ret", "hi"), 16)
            self.write(regs[lift.SP] + Lin(2), sym("ret", "lo"), 16)
            self.addresses.clear()
        target = None
        for position, address in enumerate(window):
            instruction = decode(address)
            lifter = lift.lift(instruction)
            temps = {}
            for statement in lifter.statements:
                if isinstance(statement, ir.SetTemp):
                    temps[statement.temp.name] = fit(self.value(statement.value, regs, flags, temps),
                                                     statement.temp.bits)
                elif isinstance(statement, ir.SetReg):
                    regs[statement.index] = self.value(statement.value, regs, flags, temps).masked(32)
                elif isinstance(statement, ir.SetFlag):
                    flags[statement.name] = self.value(statement.value, regs, flags, temps).masked(1)
                elif isinstance(statement, ir.Store):
                    a = self.value(statement.address, regs, flags, temps).masked(24)
                    self.write(a, self.value(statement.value, regs, flags, temps).masked(statement.bits),
                               statement.bits)
            if position == len(window) - 1:
                control = lifter.control
                if control.address is not None:
                    target = self.value(control.address, regs, flags, temps).masked(24)
                elif control.target is not None:
                    target = Lin(control.target & 0xFFFFFF)
        self.regs = regs
        return target

    def write(self, address, value, bits):
        """A store: its bytes, and the whole value where it starts (a later read of the same width and place gets
        it back whole, symbols and all)"""
        key = address.key()
        self.addresses[key] = address
        size = bits // 8
        for back in range(-3, size):
            self.wide.pop((address + Lin(back)).masked(24).key(), None)
        if size > 1:
            self.wide[key] = (bits, value)
        for i in range(size):
            shift = 8 * (size - 1 - i)
            part = Lin(value.const >> shift, {s: c >> shift for s, c in value.terms.items()}).masked(8)
            if any(c & ((1 << shift) - 1) for c in value.terms.values()):
                part = self.new()         # a symbol's byte the Lin cannot say
            self.memory[(address + Lin(i)).masked(24).key()] = part

    def byte(self, address):
        known = self.memory.get(address.key())
        if known is not None:
            return known
        if address.is_const:
            rom = self.read_rom(address.const)
            if rom is not None:
                return Lin(rom)
            return sym("ram", address.const & 0xFFFFFF)
        return Lin(0, {("tb", address.key()): 1})

    def load(self, address, bits):
        if bits > 8:
            whole = self.wide.get(address.key())
            if whole is not None and whole[0] == bits:
                return whole[1]
        value = Lin(0)
        for i in range(bits // 8):
            value = value.scale(0x100) + self.byte((address + Lin(i)).masked(24))
        return value.masked(bits)

    def value(self, node, regs, flags, temps):
        if isinstance(node, ir.Const):
            return Lin(node.value)
        if isinstance(node, ir.Reg):
            value = regs[node.index]
            return fit(value, node.bits) if node.bits < 32 else value
        if isinstance(node, ir.Flag):
            return flags[node.name]
        if isinstance(node, ir.Temp):
            return temps[node.name]
        if isinstance(node, ir.Load):
            return self.load(self.value(node.address, regs, flags, temps).masked(24), node.bits)
        name, args, bits = node.name, node.args, node.bits
        if name == "select":
            condition = self.value(args[0], regs, flags, temps)
            if condition.is_const:
                return self.value(args[1] if condition.const else args[2], regs, flags, temps)
            return self.new()
        values = [self.value(a, regs, flags, temps) for a in args]
        if all(v.is_const for v in values):
            constant = ir.Op(name, tuple(ir.Const(v.const, a.bits) for v, a in zip(values, args)), bits)
            return Lin(CONSTANTS.evaluate(constant, {}))
        if name == "add":
            return (values[0] + values[1]).masked(bits)
        if name == "sub":
            return (values[0] + values[1].scale(-1)).masked(bits)
        if name == "or":
            if values[0].is_const and values[0].const == 0:
                return values[1]
            if values[1].is_const and values[1].const == 0:
                return values[0]
            return (values[0] + values[1]).masked(bits)        # combining parts into a word: disjoint bits
        if name == "zext":
            return compound("and", (1 << args[0].bits) - 1, values[0])
        if name == "trunc":
            return fit(values[0], bits)
        if name == "sext":
            return compound("sx", args[1].value, values[0])
        if name == "shl" and values[1].is_const:
            return values[0].scale(1 << values[1].const).masked(bits)
        if name == "shr" and values[1].is_const:
            shift = 1 << values[1].const
            if any(c % shift for c in values[0].terms.values()):
                return self.new()
            return Lin(values[0].const // shift, {s: c // shift for s, c in values[0].terms.items()}).masked(bits)
        if name in ("helper:lsl", "helper:asl") and values[1].is_const and values[1].const < bits:
            return fit(values[0], args[0].bits).scale(1 << values[1].const).masked(bits)
        if name == "mul" and (values[0].is_const or values[1].is_const):
            factor, value = (values[0], values[1]) if values[0].is_const else (values[1], values[0])
            return value.scale(factor.const).masked(bits)
        if name == "and":
            value, mask = (values[0], values[1]) if values[1].is_const else (values[1], values[0])
            if mask.is_const:
                return fit(compound("and", mask.const, value), bits)
            return self.new()
        return self.new()


def classify(target):
    """The Dispatch a target Lin describes, or None."""
    if target is None:
        return None
    if target.is_const:
        return Dispatch(targets=[target.const])
    table_bytes = {}
    plain = {}
    for s, c in target.terms.items():
        if s[0] == "tb":
            table_bytes[s] = inner_of((None, None, s[1]))
        elif s[0] == "sx":
            for t in inner_of(s).terms:
                if t[0] != "tb":
                    return None
                table_bytes[t] = inner_of((None, None, t[1]))
        elif s[0] in ("D", "A", "u", "and"):
            plain[s] = c
        else:
            return None
    if not table_bytes:
        # code in steps: base + k*i
        if len(plain) == 1:
            step, count_ = index_of(*next(iter(plain.items())))
            if step in (2, 4, 6, 8):
                return Dispatch(table=target, steps=step, count=count_)
        return None
    index = None
    for symbol, address in list(table_bytes.items()):
        # a sign-extended index (a byte or word read through a pointer) is taken as not negative: itself
        plain_address = Lin(address.const)
        for s, c in address.terms.items():
            inner = inner_of(s) if s[0] == "sx" else None
            if inner is not None and not inner.const and len(inner.terms) == 1 \
                    and next(iter(inner.terms)) not in table_bytes:
                plain_address = plain_address + inner.scale(c)
            else:
                plain_address = plain_address + Lin(0, {s: c})
        address = table_bytes[symbol] = plain_address
        terms = {s: c for s, c in address.terms.items()}
        if any(s in table_bytes or s[0] == "ret" for s in terms):
            return None                 # a pointer read through a pointer
        terms = tuple(sorted(terms.items(), key=repr)) or None
        if index is None:
            index = terms
        elif terms != index:
            return None                 # tables indexed differently
    relative = False
    if plain:
        # the index in the target too: offsets from the entry itself ("adda.w d0,a0; adda.w (a0),a0")
        if index is None or plain != dict(index):
            return None
        relative = True
    stride, count_ = 0, None
    if index is not None:
        stride, count_ = index_stride(index)
        if not 0 < stride <= 16:
            return None
        offsets = sorted(a.const for a in table_bytes.values())
        if offsets == list(range(offsets[0], offsets[0] + len(offsets))) and stride < len(offsets):
            # an index already scaled (coefficient 1): the entry's size, a power of two
            size = 1 << (len(offsets) - 1).bit_length()
            if count_ is not None:
                count_ = (count_ * stride + size - 1) // size
            stride = size
    if relative:
        target = Lin(target.const, {s: c for s, c in target.terms.items() if s not in plain})
    return Dispatch(table=target, bytes_=table_bytes, index=index, stride=stride, count=count_, relative=relative)
