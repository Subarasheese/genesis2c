"""
Name:        asm68k.py
Description: a small 68000 assembler for the regression tests' programs (tests/genesis/cases)

Motorola syntax, one statement a line: "label:", an instruction with its size (.b .w .l, .s for a short branch),
"dc.b/dc.w/dc.l" (numbers, labels, "strings"), "even", "align N", "org ADDRESS" (fills with $FF) and "NAME equ VALUE".
A label that starts with "." belongs to the last label without one. ';' starts a comment.

Operands: Dn An SP (An) (An)+ -(An) d(An) d(An,Xn[.w|.l]) ADDR.w ADDR[.l] #VALUE label(pc) label(pc,Xn[.w|.l]), the
register lists of MOVEM (d0-d3/a0/a6), SR, CCR. Values are numbers ($hex, %binary, decimal), labels, '*' (the
statement's own address) and + - * / & | << >> ( ).

Without a size an absolute address is a long, and a branch takes a word's displacement: every statement's size is
known before any label's value, so one pass sizes the program and a second writes it. Each instruction written is
decoded again with tools/core/m68000/disassembler.py, and one it does not read back as the same length is an error.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "core"))
from m68000 import disassembler as dis  # noqa: E402

SIZES = {"b": 0, "w": 1, "l": 2}
CONDITIONS = {"t": 0, "f": 1, "hi": 2, "ls": 3, "cc": 4, "hs": 4, "cs": 5, "lo": 5, "ne": 6, "eq": 7, "vc": 8,
              "vs": 9, "pl": 10, "mi": 11, "ge": 12, "lt": 13, "gt": 14, "le": 15}


class AsmError(Exception):
    pass


class Operand:
    def __init__(self, mode, reg=0, value=None, index=None, index_long=False, size=None):
        self.mode = mode            # dreg areg ind postinc predec disp index absw absl pcdisp pcindex imm sr ccr list
        self.reg = reg
        self.value = value          # an expression (text) or a mask (list)
        self.index = index          # (is_address, number) of an index register
        self.index_long = index_long
        self.size = size


def register(text):
    text = text.lower()
    if text == "sp":
        return ("a", 7)
    if re.fullmatch(r"[da][0-7]", text):
        return (text[0], int(text[1]))
    return None


def parse_list(text):
    """A MOVEM register list: a mask, bit 0 D0 to bit 15 A7"""
    mask = 0
    for part in text.split("/"):
        bounds = part.split("-")
        first, last = register(bounds[0]), register(bounds[-1])
        if first is None or last is None:
            return None
        low = first[1] + (8 if first[0] == "a" else 0)
        high = last[1] + (8 if last[0] == "a" else 0)
        for number in range(low, high + 1):
            mask |= 1 << number
    return mask


def parse_operand(text):
    text = text.strip()
    lower = text.lower()
    if lower == "sr":
        return Operand("sr")
    if lower == "ccr":
        return Operand("ccr")
    found = register(lower)
    if found:
        return Operand("dreg" if found[0] == "d" else "areg", found[1])
    if text.startswith("#"):
        return Operand("imm", value=text[1:])
    match = re.fullmatch(r"\(\s*(\w+)\s*\)(\+?)", text)
    if match and register(match.group(1)) and register(match.group(1))[0] == "a":
        return Operand("postinc" if match.group(2) else "ind", register(match.group(1))[1])
    match = re.fullmatch(r"-\(\s*(\w+)\s*\)", text)
    if match and register(match.group(1)) and register(match.group(1))[0] == "a":
        return Operand("predec", register(match.group(1))[1])
    match = re.fullmatch(r"(.*)\(\s*(\w+)\s*(?:,\s*(\w+)(\.[wl])?)?\s*\)", text)
    if match and (register(match.group(2)) or match.group(2).lower() == "pc"):
        displacement = match.group(1).strip() or "0"
        base = match.group(2).lower()
        index = register(match.group(3)) if match.group(3) else None
        if match.group(3) and index is None:
            raise AsmError(f"not an index register: {text}")
        long_index = (match.group(4) or ".w").lower() == ".l"
        if base == "pc":
            return Operand("pcindex" if index else "pcdisp", value=displacement,
                           index=(index[0] == "a", index[1]) if index else None, index_long=long_index)
        if register(base)[0] != "a":
            raise AsmError(f"not an address register: {text}")
        if index:
            return Operand("index", register(base)[1], displacement, (index[0] == "a", index[1]), long_index)
        return Operand("disp", register(base)[1], displacement)
    if "/" in text or re.fullmatch(r"[dDaA][0-7]-[dDaA][0-7]", text):
        mask = parse_list(text)
        if mask is not None:
            return Operand("list", value=mask)
    match = re.fullmatch(r"(.*)\.([wl])", text, re.IGNORECASE)
    if match:
        return Operand("absw" if match.group(2).lower() == "w" else "absl", value=match.group(1))
    return Operand("absl", value=text)


def split_operands(text):
    parts, depth, current = [], 0, ""
    quoted = False
    for char in text:
        if char == '"':
            quoted = not quoted
        if not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
        if char == "," and depth == 0 and not quoted:
            parts.append(current)
            current = ""
        else:
            current += char
    if current.strip():
        parts.append(current)
    return [part.strip() for part in parts]


class Assembler:
    def __init__(self, text, name="program"):
        self.name = name
        self.lines = text.splitlines()
        self.labels = {}
        self.equates = {}

    # ---- values ----

    def value(self, text, here, pass_number):
        expression = text.strip()
        if not expression:
            raise AsmError("an empty value")

        def name(match):
            word = match.group(0)
            key = self.scoped(word)
            if key in self.equates:
                return f"({self.equates[key]})"
            if key in self.labels:
                return str(self.labels[key])
            if pass_number == 1:
                return "0"
            raise AsmError(f"unknown label: {word}")
        expression = re.sub(r"\$([0-9A-Fa-f]+)", lambda m: str(int(m.group(1), 16)), expression)
        expression = re.sub(r"%([01]+)", lambda m: str(int(m.group(1), 2)), expression)
        expression = re.sub(r"(?<![\w.])\*", str(here), expression)
        expression = re.sub(r"\.?[A-Za-z_][\w.]*", name, expression)
        if not re.fullmatch(r"[\d\s+\-*/()x&|<>]+", expression):
            raise AsmError(f"not a value: {text}")
        return int(eval(expression.replace("/", "//"), {"__builtins__": {}}))

    def scoped(self, word):
        return self.scope + word if word.startswith(".") else word

    # ---- effective addresses ----

    def ea_words(self, operand, size, here, pass_number, extension_at):
        """(mode, register, extension words) of an effective address; 'extension_at' is where its extension
        words start (a PC-relative displacement is counted from there)"""
        v = (lambda text: self.value(text, here, pass_number))
        if operand.mode == "dreg":
            return 0, operand.reg, []
        if operand.mode == "areg":
            return 1, operand.reg, []
        if operand.mode == "ind":
            return 2, operand.reg, []
        if operand.mode == "postinc":
            return 3, operand.reg, []
        if operand.mode == "predec":
            return 4, operand.reg, []
        if operand.mode == "disp":
            return 5, operand.reg, [v(operand.value) & 0xFFFF]
        if operand.mode == "index":
            return 6, operand.reg, [self.brief(operand, v(operand.value), pass_number)]
        if operand.mode == "absw":
            return 7, 0, [v(operand.value) & 0xFFFF]
        if operand.mode == "absl":
            value = v(operand.value) & 0xFFFFFFFF
            return 7, 1, [value >> 16, value & 0xFFFF]
        if operand.mode == "pcdisp":
            displacement = v(operand.value) - extension_at
            if pass_number == 2 and not -0x8000 <= displacement < 0x8000:
                raise AsmError("a PC-relative displacement out of range")
            return 7, 2, [displacement & 0xFFFF]
        if operand.mode == "pcindex":
            return 7, 3, [self.brief(operand, v(operand.value) - extension_at, pass_number)]
        if operand.mode == "imm":
            value = v(operand.value)
            if size == 2:
                value &= 0xFFFFFFFF
                return 7, 4, [value >> 16, value & 0xFFFF]
            return 7, 4, [value & (0xFF if size == 0 else 0xFFFF)]
        raise AsmError(f"not an effective address here: {operand.mode}")

    @staticmethod
    def brief(operand, displacement, pass_number):
        if pass_number == 2 and not -0x80 <= displacement < 0x80:
            raise AsmError("an index's displacement out of range")
        is_address, number = operand.index
        return (is_address << 15) | (number << 12) | (operand.index_long << 11) | (displacement & 0xFF)

    def ea(self, operand, size, here, pass_number, extension_at):
        mode, reg, words = self.ea_words(operand, size, here, pass_number, extension_at)
        return (mode << 3) | reg, words

    # ---- instructions ----

    def instruction(self, mnemonic, size_text, operands, here, pass_number):
        """The words of one instruction"""
        size = SIZES.get(size_text, 1) if size_text != "s" else 1
        ops = [parse_operand(text) for text in operands]
        m = mnemonic

        def ea(operand, at, ea_size=None):
            return self.ea(operand, size if ea_size is None else ea_size, here, pass_number, at)

        def v(text):
            return self.value(text, here, pass_number)

        def two(opcode_of, source, destination):
            """an instruction of two effective addresses whose extension words follow in order"""
            source_ea, source_words = ea(source, here + 2)
            destination_ea, destination_words = ea(destination, here + 2 + 2 * len(source_words))
            return [opcode_of(source_ea, destination_ea)] + source_words + destination_words

        if m in ("nop", "rts", "rte", "rtr", "reset"):
            return [{"nop": 0x4E71, "rts": 0x4E75, "rte": 0x4E73, "rtr": 0x4E77, "reset": 0x4E70}[m]]
        if m == "stop":
            return [0x4E72, v(ops[0].value) & 0xFFFF]
        if m == "trap":
            return [0x4E40 | (v(ops[0].value) & 15)]
        if m == "illegal":
            return [0x4AFC]
        if m in ("move", "movea") and ops[1].mode == "sr":
            code, words = ea(ops[0], here + 2, 1)
            return [0x46C0 | code] + words
        if m == "move" and ops[1].mode == "ccr":
            code, words = ea(ops[0], here + 2, 1)
            return [0x44C0 | code] + words
        if m == "move" and ops[0].mode == "sr":
            code, words = ea(ops[1], here + 2, 1)
            return [0x40C0 | code] + words
        if m in ("move", "movea"):
            bits = {0: 1, 1: 3, 2: 2}[size]

            def move(source, destination):
                return (bits << 12) | ((destination & 7) << 9) | ((destination >> 3) << 6) | source
            return two(move, ops[0], ops[1])
        if m == "moveq":
            return [0x7000 | (ops[1].reg << 9) | (v(ops[0].value) & 0xFF)]
        if m == "lea":
            code, words = ea(ops[0], here + 2)
            return [0x41C0 | (ops[1].reg << 9) | code] + words
        if m == "pea":
            code, words = ea(ops[0], here + 2)
            return [0x4840 | code] + words
        if m in ("jsr", "jmp"):
            code, words = ea(ops[0], here + 2)
            return [(0x4E80 if m == "jsr" else 0x4EC0) | code] + words
        if m == "link":
            return [0x4E50 | ops[0].reg, v(ops[1].value) & 0xFFFF]
        if m == "unlk":
            return [0x4E58 | ops[0].reg]
        if m == "swap":
            return [0x4840 | ops[0].reg]
        if m == "ext":
            return [(0x48C0 if size == 2 else 0x4880) | ops[0].reg]
        if m == "exg":
            a, b = ops
            if a.mode == "dreg" and b.mode == "dreg":
                return [0xC140 | (a.reg << 9) | b.reg]
            if a.mode == "areg" and b.mode == "areg":
                return [0xC148 | (a.reg << 9) | b.reg]
            if a.mode == "areg":
                a, b = b, a
            return [0xC188 | (a.reg << 9) | b.reg]
        if m == "movem":
            for operand in ops:
                if operand.mode in ("dreg", "areg"):    # (a list of one register)
                    operand.value = 1 << (operand.reg + (8 if operand.mode == "areg" else 0))
                    operand.mode = "list"
            to_memory = ops[0].mode == "list"
            mask_operand, place = (ops[0], ops[1]) if to_memory else (ops[1], ops[0])
            mask = mask_operand.value
            if to_memory and place.mode == "predec":
                mask = int(f"{mask:016b}"[::-1], 2)
            code, words = ea(place, here + 4)
            return [0x4880 | ((not to_memory) << 10) | ((size == 2) << 6) | code, mask] + words
        if m in ("bra", "bsr") or (m.startswith("b") and m[1:] in CONDITIONS and m not in ("bt", "bf")):
            condition = {"bra": 0, "bsr": 1}.get(m, CONDITIONS.get(m[1:]))
            target = v(ops[0].value)
            if size_text == "s":
                displacement = target - (here + 2)
                if pass_number == 2 and (not -0x80 <= displacement < 0x80 or displacement == 0):
                    raise AsmError(f"a short branch out of range: {displacement}")
                return [0x6000 | (condition << 8) | (displacement & 0xFF)]
            displacement = target - (here + 2)
            if pass_number == 2 and not -0x8000 <= displacement < 0x8000:
                raise AsmError("a branch out of range")
            return [0x6000 | (condition << 8), displacement & 0xFFFF]
        if m.startswith("db") and (m[2:] in CONDITIONS or m == "dbra"):
            condition = 1 if m == "dbra" else CONDITIONS[m[2:]]
            displacement = v(ops[1].value) - (here + 2)
            return [0x50C8 | (condition << 8) | ops[0].reg, displacement & 0xFFFF]
        if m.startswith("s") and m[1:] in CONDITIONS and len(ops) == 1:
            code, words = ea(ops[0], here + 2)
            return [0x50C0 | (CONDITIONS[m[1:]] << 8) | code] + words
        if m in ("addq", "subq"):
            data = v(ops[0].value) & 7
            code, words = ea(ops[1], here + 2)
            return [0x5000 | (data << 9) | ((m == "subq") << 8) | (size << 6) | code] + words
        if m in ("ori", "andi", "subi", "addi", "eori", "cmpi") or (m in ("or", "and", "eor") and ops[0].mode == "imm"
                                                                   and ops[1].mode in ("sr", "ccr")):
            base = {"ori": 0x0000, "or": 0x0000, "andi": 0x0200, "and": 0x0200, "subi": 0x0400, "addi": 0x0600,
                    "eori": 0x0A00, "eor": 0x0A00, "cmpi": 0x0C00}[m]
            if ops[1].mode == "sr":
                return [base | 0x7C, v(ops[0].value) & 0xFFFF]
            if ops[1].mode == "ccr":
                return [base | 0x3C, v(ops[0].value) & 0xFF]
            value = v(ops[0].value)
            immediate = [value >> 16 & 0xFFFF, value & 0xFFFF] if size == 2 else [value & (0xFF if size == 0 else 0xFFFF)]
            code, words = ea(ops[1], here + 2 + 2 * len(immediate))
            return [base | (size << 6) | code] + immediate + words
        if m in ("btst", "bchg", "bclr", "bset"):
            kind = {"btst": 0, "bchg": 1, "bclr": 2, "bset": 3}[m]
            if ops[0].mode == "imm":
                code, words = ea(ops[1], here + 4)
                return [0x0800 | (kind << 6) | code, v(ops[0].value) & 0xFF] + words
            code, words = ea(ops[1], here + 2)
            return [0x0100 | (ops[0].reg << 9) | (kind << 6) | code] + words
        if m in ("adda", "suba", "cmpa") or (m in ("add", "sub", "cmp") and ops[1].mode == "areg"):
            base = {"add": 0xD000, "adda": 0xD000, "sub": 0x9000, "suba": 0x9000, "cmp": 0xB000, "cmpa": 0xB000}[m]
            code, words = ea(ops[0], here + 2)
            return [base | (ops[1].reg << 9) | ((7 if size == 2 else 3) << 6) | code] + words
        if m in ("add", "sub", "and", "or", "cmp", "eor"):
            base = {"add": 0xD000, "sub": 0x9000, "and": 0xC000, "or": 0x8000, "cmp": 0xB000, "eor": 0xB000}[m]
            if ops[0].mode == "imm" and m != "cmp" and ops[1].mode != "dreg":
                return self.instruction(m + "i", size_text, operands, here, pass_number)
            if ops[0].mode == "imm" and m == "cmp":
                return self.instruction("cmpi", size_text, operands, here, pass_number)
            if m == "eor" or ops[1].mode != "dreg":
                code, words = ea(ops[1], here + 2)
                return [base | (ops[0].reg << 9) | ((4 + size) << 6) | code] + words
            code, words = ea(ops[0], here + 2)
            return [base | (ops[1].reg << 9) | (size << 6) | code] + words
        if m in ("mulu", "muls", "divu", "divs"):
            base = 0xC000 if m.startswith("mul") else 0x8000
            code, words = ea(ops[0], here + 2, 1)
            return [base | (ops[1].reg << 9) | ((7 if m.endswith("s") else 3) << 6) | code] + words
        if m in ("tst", "clr", "neg", "not", "negx"):
            base = {"tst": 0x4A00, "clr": 0x4200, "neg": 0x4400, "not": 0x4600, "negx": 0x4000}[m]
            code, words = ea(ops[0], here + 2)
            return [base | (size << 6) | code] + words
        if m in ("asl", "asr", "lsl", "lsr", "rol", "ror", "roxl", "roxr"):
            kind = {"as": 0, "ls": 1, "rox": 2, "ro": 3}[m[:-1]]
            left = m.endswith("l")
            if len(ops) == 1:
                code, words = ea(ops[0], here + 2)
                return [0xE0C0 | (kind << 9) | (left << 8) | code] + words
            if ops[0].mode == "imm":
                count = v(ops[0].value) & 7
                return [0xE000 | (count << 9) | (left << 8) | (size << 6) | (kind << 3) | ops[1].reg]
            return [0xE020 | (ops[0].reg << 9) | (left << 8) | (size << 6) | (kind << 3) | ops[1].reg]
        raise AsmError(f"an instruction this assembler does not know: {mnemonic}")

    # ---- the program ----

    def statements(self):
        for number, line in enumerate(self.lines, 1):
            text = line.split(";", 1)[0].rstrip()
            if not text.strip():
                continue
            label = None
            match = re.match(r"^(\.?[A-Za-z_][\w.]*):(.*)$", text.strip())
            if match:
                label, text = match.group(1), match.group(2)
            elif not line[:1].isspace():
                # a label without its colon, at the start of the line
                match = re.match(r"^(\.?[A-Za-z_][\w.]*)\s*(.*)$", text)
                if match and match.group(2).split()[:1] not in (["equ"], ["="]):
                    label, text = match.group(1), match.group(2)
            text = text.strip()
            yield number, label, text

    def assemble(self, base=0):
        for pass_number in (1, 2):
            self.scope = ""
            here = base
            out = bytearray()
            for number, label, text in self.statements():
                try:
                    match = re.match(r"^([A-Za-z_][\w.]*)\s+(?:equ|=)\s+(.*)$", (label + " " + text) if label and
                                     text.split()[:1] in (["equ"], ["="]) else text)
                    if label and text.split()[:1] in (["equ"], ["="]):
                        self.equates[label] = str(self.value(text.split(None, 1)[1], here, pass_number))
                        continue
                    if label:
                        if not label.startswith("."):
                            self.scope = label
                        key = self.scoped(label)
                        if pass_number == 1 and key in self.labels:
                            raise AsmError(f"a label twice: {label}")
                        self.labels[key] = here
                    if not text:
                        continue
                    if match:
                        self.equates[match.group(1)] = str(self.value(match.group(2), here, pass_number))
                        continue
                    words = self.statement(text, here, pass_number)
                    if isinstance(words, tuple):    # org/align: bytes of fill
                        out += words[0]
                        here += len(words[0])
                        continue
                    if isinstance(words, (bytes, bytearray)):
                        out += words
                        here += len(words)
                        continue
                    encoded = b"".join(word.to_bytes(2, "big") for word in words)
                    if pass_number == 2:
                        self.verify(text, here, encoded, out, base)
                    out += encoded
                    here += len(encoded)
                except AsmError as problem:
                    raise AsmError(f"{self.name}:{number}: {problem}: {self.lines[number - 1].strip()}") from None
        return bytes(out)

    def statement(self, text, here, pass_number):
        parts = text.split(None, 1)
        head, rest = parts[0].lower(), (parts[1] if len(parts) > 1 else "")
        if head in ("org",):
            target = self.value(rest, here, pass_number)
            if target < here:
                raise AsmError("org goes back")
            return (b"\xFF" * (target - here),)
        if head == "even":
            return (b"\x00" * (here & 1),)
        if head == "align":
            step = self.value(rest, here, pass_number)
            return (b"\x00" * ((-here) % step),)
        if head.startswith("dc."):
            size = head[3:]
            out = bytearray()
            for item in split_operands(rest):
                if item.startswith('"'):
                    out += item.strip('"').encode("ascii")
                    continue
                value = self.value(item, here + len(out), pass_number)
                out += (value & {"b": 0xFF, "w": 0xFFFF, "l": 0xFFFFFFFF}[size]).to_bytes(
                    {"b": 1, "w": 2, "l": 4}[size], "big")
            return out
        if head.startswith("ds."):
            count = self.value(rest, here, pass_number) * {"b": 1, "w": 2, "l": 4}[head[3:]]
            return (b"\x00" * count,)
        mnemonic, _, size = head.partition(".")
        if here & 1:
            raise AsmError("an instruction at an odd address")
        return self.instruction(mnemonic, size, split_operands(rest), here, pass_number)

    def verify(self, text, here, encoded, out, base):
        """The instruction read back by the project's disassembler is as long as what was written"""
        image = bytes(out) + encoded + b"\x00" * 8
        start = here - base

        class Memory:
            def r8(self, address):
                offset = address - base
                return image[offset] if 0 <= offset < len(image) else 0

            def r16(self, address):
                return (self.r8(address) << 8) | self.r8(address + 1)

            def r32(self, address):
                return (self.r16(address) << 16) | self.r16(address + 2)
        decoded = dis.decode(Memory(), here)
        if decoded.flow == dis.FLOW_INVALID or decoded.length != len(encoded):
            raise AsmError(f"written as {encoded.hex()}, read back as '{decoded.text}' ({decoded.length} bytes)")
        del start


def assemble(text, name="program", base=0):
    assembler = Assembler(text, name)
    return assembler.assemble(base), assembler.labels


if __name__ == "__main__":
    source = Path(sys.argv[1])
    data, labels = assemble(source.read_text(), source.name)
    Path(sys.argv[2]).write_bytes(data)
