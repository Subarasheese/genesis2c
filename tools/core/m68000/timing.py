"""
Name:        timing.py
Description: the cycles each 68000 instruction takes, as MAME's 68000 core takes them

The Mega Drive's 68000 has no wait states on its cartridge and work RAM, so an instruction's time hangs on the
instruction alone, and on its data only in a few known ways. timing(instruction) gives a Timing: the cycles when
nothing data-dependent adds any ('cycles') and what may change them ('kind', with its figures):

    None              always 'cycles'
    'branch'          Bcc: 'cycles' not taken, 'taken' taken
    'dbcc'            DBcc: 'cycles' when the condition is true, 'taken' when the counter goes on (branch taken),
                      'expired' when it runs out (falls through)
    'scc'             Scc to a data register: 'cycles' false, 'taken' true
    'shift'           a shift or rotate by a data register: 'cycles' + 2 x (the register mod 64)
    'mulu', 'muls'    'cycles' + 2 x the ones of the source (MULU), or of its bits' changes with a 0 below (MULS)
    'divu', 'divs'    'cycles' (the effective address's) + divu_cycles or divs_cycles of the dividend and divisor;
                      'zero' when the divisor is 0 (the exception)
    'bit'             BCHG, BCLR, BSET with a data register's bit number on a data register: 'cycles' for a bit
                      below 16, 'taken' above
    'chk'             CHK: 'cycles' in bounds; out of them (the exception) 'high' + chk_extra(register, bound)
    'trapv'           TRAPV: 'cycles' without V, 'taken' with it (the exception)

The figures are the 68000's (Motorola's tables, the "Yacht" table of the effective addresses' times), checked against
MAME's core instruction by instruction: tools/core/genesis/compare_timing_68000.py runs every opcode from random
states on the core (oracle_m68k_step) and compares. Exceptions an instruction takes in its decode (illegal, line A,
line F, privilege) take EXCEPTION_CYCLES; an interrupt INTERRUPT_CYCLES before its handler's first instruction.
"""
from dataclasses import dataclass

EXCEPTION_CYCLES = 34           # TRAP, illegal, privilege violation, line A/F: to the handler's first instruction
INTERRUPT_CYCLES = 44           # an interrupt (autovectored): from the interrupted instruction to the handler's


@dataclass
class Timing:
    cycles: int
    kind: str | None = None
    taken: int = 0
    expired: int = 0
    zero: int = 0
    low: int = 0
    high: int = 0


# the time an effective address takes to compute and read ("Yacht": byte and word, then long)
EA_TIME = {
    "dreg": (0, 0), "areg": (0, 0), "indirect": (4, 8), "postinc": (4, 8), "predec": (6, 10), "disp": (8, 12),
    "index": (10, 14), "abs_short": (8, 12), "abs_long": (12, 16), "pc_disp": (8, 12), "pc_index": (10, 14),
    "immediate": (4, 8),
}
# a MOVE's destination: the time to compute and write it
MOVE_DEST = {
    "dreg": (0, 0), "areg": (0, 0), "indirect": (4, 8), "postinc": (4, 8), "predec": (4, 8), "disp": (8, 12),
    "index": (10, 14), "abs_short": (8, 12), "abs_long": (12, 16),
}
# JMP, JSR, LEA, PEA by their control address
CONTROL = {
    #              jmp jsr lea pea
    "indirect":   (8, 16, 4, 12),
    "disp":       (10, 18, 8, 16),
    "index":      (14, 22, 12, 20),
    "abs_short":  (10, 18, 8, 16),
    "abs_long":   (12, 20, 12, 20),
    "pc_disp":    (10, 18, 8, 16),
    "pc_index":   (14, 22, 12, 20),
}
# MOVEM by its address: memory to registers, registers to memory (+4 per word, +8 per long)
MOVEM = {
    "indirect": (12, 8), "postinc": (12, None), "predec": (None, 8), "disp": (16, 12), "index": (18, 14),
    "abs_short": (16, 12), "abs_long": (20, 16), "pc_disp": (16, None), "pc_index": (18, None),
}


def ea(operand, size):
    return EA_TIME[operand.mode][1 if size == "l" else 0]


def is_register(operand):
    return operand.mode in ("dreg", "areg")


def timing(instruction):
    """The Timing of a decoded 68000 instruction (m68000/disassembler.py); None for an invalid one."""
    name, size, ops = instruction.mnemonic, instruction.size, instruction.operands
    long = size == "l"
    if name in ("move", "movea"):
        source, dest = ops
        if dest.mode == "sr" or dest.mode == "ccr":
            return Timing(12 + ea(source, "w"))
        if source.mode == "sr":
            return Timing(6 if dest.mode == "dreg" else 8 + ea(dest, "w"))
        if source.mode == "usp" or dest.mode == "usp":
            return Timing(4)
        return Timing(4 + ea(source, size) + MOVE_DEST[dest.mode][1 if long else 0])
    if name == "moveq":
        return Timing(4)
    if name in ("add", "sub", "and", "or", "cmp", "eor"):
        source, dest = ops
        if dest.mode == "dreg" and name != "eor":
            if long and name != "cmp":
                return Timing((8 if source.mode in ("dreg", "areg", "immediate") else 6) + ea(source, size))
            return Timing((6 if long else 4) + ea(source, size))
        # Dn to memory (EOR is always that way round; EOR Dn,Dn is the register case)
        if dest.mode == "dreg":
            return Timing(8 if long else 4)
        return Timing((12 if long else 8) + ea(dest, size))
    if name in ("adda", "suba", "cmpa"):
        source = ops[0]
        if name == "cmpa":
            return Timing(6 + ea(source, size))
        if long:
            return Timing((8 if source.mode in ("dreg", "areg", "immediate") else 6) + ea(source, size))
        return Timing(8 + ea(source, size))
    if name in ("addi", "subi", "andi", "ori", "eori", "cmpi"):
        dest = ops[1]
        if dest.mode in ("sr", "ccr"):
            return Timing(20)
        if dest.mode == "dreg":
            if name == "cmpi":
                return Timing(14 if long else 8)
            return Timing(16 if long else 8)
        if name == "cmpi":
            return Timing((12 if long else 8) + ea(dest, size))
        return Timing((20 if long else 12) + ea(dest, size))
    if name in ("addq", "subq"):
        dest = ops[1]
        if dest.mode == "dreg":
            return Timing(8 if long else 4)
        if dest.mode == "areg":
            return Timing(8)
        return Timing((12 if long else 8) + ea(dest, size))
    if name in ("clr", "neg", "negx", "not"):
        dest = ops[0]
        if dest.mode == "dreg":
            return Timing(6 if long else 4)
        return Timing((12 if long else 8) + ea(dest, size))
    if name == "tst":
        return Timing(4 + ea(ops[0], size))
    if name == "nbcd":
        return Timing(6 if ops[0].mode == "dreg" else 8 + ea(ops[0], "b"))
    if name == "tas":
        return Timing(4 if ops[0].mode == "dreg" else 10 + ea(ops[0], "b"))
    if name == "scc":
        if ops[0].mode == "dreg":
            if instruction.condition == "t":
                return Timing(6)
            if instruction.condition == "f":
                return Timing(4)
            return Timing(4, "scc", taken=6)
        return Timing(8 + ea(ops[0], "b"))
    if name in ("asl", "asr", "lsl", "lsr", "rol", "ror", "roxl", "roxr"):
        if len(ops) == 1:                       # memory, by one
            return Timing(8 + ea(ops[0], "w"))
        base = 8 if long else 6
        if ops[0].mode == "quick":
            return Timing(base + 2 * ops[0].value)
        return Timing(base, "shift")
    if name in ("btst", "bchg", "bclr", "bset"):
        bit, dest = ops
        if dest.mode == "dreg":
            if bit.mode == "dreg":
                if name == "btst":
                    return Timing(6)
                low = 8 if name == "bclr" else 6
                return Timing(low, "bit", taken=low + 2)
            # an immediate bit number: its value is known
            number = bit.value & 31
            if name == "btst":
                return Timing(10)
            low = 14 if name == "bclr" else 12
            return Timing(low - 2 if number < 16 else low)
        if bit.mode == "dreg":
            if dest.mode == "immediate":
                return Timing(10)               # (BTST Dn,#data)
            return Timing((4 if name == "btst" else 8) + ea(dest, "b"))
        return Timing((8 if name == "btst" else 12) + ea(dest, "b"))
    if name == "bcc":
        if size == "s" or instruction.length == 2:
            return Timing(8, "branch", taken=10)
        return Timing(12, "branch", taken=10)
    if name == "bra":
        return Timing(10)
    if name == "bsr":
        return Timing(18)
    if name == "dbcc":
        if instruction.condition == "t":
            return Timing(12)
        # (DBF's condition is never true: the counter decides)
        return Timing(12, "dbcc", taken=10, expired=14)
    if name in ("jmp", "jsr", "lea", "pea"):
        column = ("jmp", "jsr", "lea", "pea").index(name)
        return Timing(CONTROL[ops[0].mode if name in ("jmp", "jsr", "pea") else ops[0].mode][column])
    if name == "movem":
        if ops[0].mode == "reglist":
            registers, address = ops[0], ops[1]
            base = MOVEM[address.mode][1]
        else:
            address, registers = ops[0], ops[1]
            base = MOVEM[address.mode][0]
        count = len(registers.registers)
        return Timing(base + (8 if long else 4) * count)
    if name == "movep":
        return Timing(24 if long else 16)
    if name in ("addx", "subx"):
        if ops[0].mode == "dreg":
            return Timing(8 if long else 4)
        return Timing(30 if long else 18)
    if name in ("abcd", "sbcd"):
        return Timing(6 if ops[0].mode == "dreg" else 18)
    if name == "cmpm":
        return Timing(20 if long else 12)
    if name == "mulu":
        return Timing(38 + ea(ops[0], "w"), "mulu")
    if name == "muls":
        return Timing(38 + ea(ops[0], "w"), "muls")
    if name == "divu":
        return Timing(ea(ops[0], "w"), "divu", zero=38 + ea(ops[0], "w"))
    if name == "divs":
        return Timing(ea(ops[0], "w"), "divs", zero=38 + ea(ops[0], "w"))
    if name == "chk":
        return Timing(10 + ea(ops[0], "w"), "chk", high=38 + ea(ops[0], "w"))
    if name == "exg":
        return Timing(6)
    if name == "ext":
        return Timing(4)
    if name == "swap":
        return Timing(4)
    if name == "link":
        return Timing(16)
    if name == "unlk":
        return Timing(12)
    if name == "nop":
        return Timing(4)
    if name == "reset":
        return Timing(132)
    if name in ("rte", "rtr"):
        return Timing(20)
    if name == "rts":
        return Timing(16)
    if name == "stop":
        return Timing(4)
    if name == "trap":
        return Timing(EXCEPTION_CYCLES)
    if name == "trapv":
        return Timing(4, "trapv", taken=EXCEPTION_CYCLES)
    return None


def divu_cycles(dividend, divisor):
    """DIVU's cycles without its effective address (divisor not 0): Jorge Cwik's model of the 68000's divider."""
    dividend &= 0xFFFFFFFF
    divisor &= 0xFFFF
    if (dividend >> 16) >= divisor:
        return 10                               # overflow
    cycles = 38
    shifted = divisor << 16
    for _ in range(15):
        top = dividend & 0x80000000
        dividend = (dividend << 1) & 0xFFFFFFFF
        if top:
            dividend = (dividend - shifted) & 0xFFFFFFFF
        else:
            cycles += 2
            if dividend >= shifted:
                dividend -= shifted
                cycles -= 1
    return cycles * 2


def divs_cycles(dividend, divisor):
    """DIVS's cycles without its effective address (divisor not 0)."""
    dividend &= 0xFFFFFFFF
    divisor &= 0xFFFF
    signed_dividend = dividend - (1 << 32) if dividend & 0x80000000 else dividend
    signed_divisor = divisor - (1 << 16) if divisor & 0x8000 else divisor
    cycles = 6
    if signed_dividend < 0:
        cycles += 1
    if (abs(signed_dividend) >> 16) >= abs(signed_divisor):
        return (cycles + 2) * 2                 # overflow
    quotient = abs(signed_dividend) // abs(signed_divisor)
    cycles += 55
    if signed_divisor >= 0:
        cycles += -1 if signed_dividend >= 0 else 1
    for _ in range(15):
        if not quotient & 0x8000:
            cycles += 1
        quotient = (quotient << 1) & 0xFFFF
    return cycles * 2


def chk_extra(register, bound):
    """What a CHK out of bounds takes beyond 'high': 2 more for a register below 0 whose difference with the bound,
    as the ALU makes it (16 bits, no overflow taken into account), is 0 or negative."""
    register &= 0xFFFF
    difference = (register - bound) & 0xFFFF
    return 2 if register & 0x8000 and (difference == 0 or difference & 0x8000) else 0


def mulu_extra(source):
    return 2 * bin(source & 0xFFFF).count("1")


def muls_extra(source):
    bits = (source & 0xFFFF) << 1
    return 2 * bin((bits ^ (bits >> 1)) & 0xFFFF).count("1")
