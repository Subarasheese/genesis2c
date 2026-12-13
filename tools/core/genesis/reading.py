"""
Name:        reading.py
Description: the game's C as one reads it, and the timing beside it: the C the frame check runs, split into the
             readable source and a sidecar of its timing, which the builds merge back

The checked C keeps the reference's time: md_block(address) where the board catches up and an interrupt may be
taken, cycles(n) for the instructions' time (the Z80's C: z80_block, z80_cycles). A third of its lines are those.
The readable source is the checked C with the lines of those calls taken out (the writer puts each call on a line of
its own), and then what their absence leaves, which this module takes out by rules that keep what the C does
without them:

  - a branch left empty: "else { }" goes; "if (c) { }" goes when c reads nothing but variables (no call, no
    access through the bus); "if (c) { } else { body }" is "if (!c) { body }", the comparison turned round
  - a variable that only the timing read: its assignments, whose values read nothing but variables, go, and it
    leaves the declarations
  - a temporary read once, on the next line, is the variable or field it copies (when the types agree); the 68000's
    (An)+ reads and the pushes of a compiler's calls are written on the variables themselves; v = v + k is v += k

What it takes out or changes goes to a sidecar beside each file, NAME.timing (split_directory): for each function,
the hash of its readable text and the edits that make the checked C of it again. merge_directory puts them back
for every build (check_c.py, check_z80.py, the ports' port.cmake, through tools/port/merge_timing.py): the program
built is the checked C, byte for byte, and split_directory refuses to write a sidecar that does not give it back.
A function edited since its sidecar was made stops the merge with its name: its time is no longer the original's.

    python3 tools/core/genesis/reading.py split DIR        (in place: each NAME.c readable, NAME.timing beside it)
    python3 tools/core/genesis/reading.py merge DIR OUT    (OUT: the C to build, DIR's other files copied)
"""
import re

# what a value may hold and still be dropped with its variable: no call (a name followed by "("), but the macros of
# the work RAM's variables and structures, which read memory and nothing else
CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
PURE_CALLS = re.compile(r"^(SHORT_ADDRESS|stack_address|RAM(8|16|32)|DATA(8|16|32)|AT(8|16|32)|TABLE(8|16|32)|unk_[0-9A-F]+|OBJECT_[0-9A-F]+(_ADDRESS)?"
                        r"|RECORD_[0-9A-F]+(_ADDRESS)?|[a-z_]+_[0-9A-F]{4,6}|sizeof)$")
DECLARATION = re.compile(r"^(\t)((?:u?int(?:8|16|32)_t))\s+(.*);$")
TIMING = re.compile(r"^\t*(md_block|cycles|interrupt_registers|z80_block|z80_cycles"
                    r"|stack_(?:enter|call|call_to|back|back_to|at|base|write|frame\w*))\(.*\);$")
COMPARISONS = {"==": "!=", "!=": "==", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}


def pure(text):
    """True when C text 'text' calls nothing but the memory macros, and assigns nothing"""
    if re.search(r"(\+\+|--|[^=!<>]=[^=])", text):
        return False
    return all(PURE_CALLS.match(name) for name in CALL.findall(text))


def top_level(text):
    """The positions in 'text' outside parentheses"""
    depth = 0
    for position, character in enumerate(text):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif depth == 0:
            yield position


def negated(condition):
    """C for !condition: one comparison at the top turned round, else !(condition)"""
    condition = condition.strip()
    outside = set(top_level(condition))
    if "&&" not in condition and "||" not in condition and "?" not in condition:
        found = [(position, operator) for position in sorted(outside)
                 for operator in (">=", "<=", "==", "!=") if condition.startswith(operator, position)]
        if not found:
            found = [(position, condition[position]) for position in sorted(outside) if condition[position] in "<>"
                     and condition[position + 1:position + 2] not in "<>=" and condition[position - 1] not in "<>-"]
        if len(found) == 1:
            position, operator = found[0]
            return f"{condition[:position].rstrip()} {COMPARISONS[operator]} {condition[position + len(operator):].lstrip()}"
    if condition.startswith("!(") and condition.endswith(")") and set(top_level(condition[1:])) <= {len(condition) - 2}:
        return condition[2:-1]      # (!(c) turned round: c)
    return f"!({condition})"


def tidy_branches(lines):
    """Empty branches out of 'lines' (one function's C, tab-indented, braces on their own lines)"""
    changed = True
    while changed:
        changed = False
        index = 0
        while index < len(lines):
            line = lines[index]
            stripped = line.strip()
            empty = index + 2 < len(lines) and lines[index + 1].strip() == "{" and lines[index + 2].strip() == "}"
            if stripped == "else" and empty:
                del lines[index:index + 3]
                changed = True
                continue
            match = re.match(r"^(\t*)if \((.*)\)$", line)
            if match and empty:
                indent, condition = match.groups()
                follows_else = index + 3 < len(lines) and lines[index + 3] == f"{indent}else"
                if not follows_else:
                    if pure(condition):
                        del lines[index:index + 3]
                        changed = True
                        continue
                elif index + 4 < len(lines) and lines[index + 4] == f"{indent}{{":
                    # "if (c) { } else { body }": "if (!c) { body }" (the else's own "if", "else if", stays as it is)
                    lines[index:index + 4] = [f"{indent}if ({negated(condition)})"]
                    changed = True
                    continue
            index += 1
    return lines


WORD = re.compile(r"[A-Za-z_0-9]+")


def lines_with(lines):
    """{word: the numbers of the lines it is in}"""
    found = {}
    for number, line in enumerate(lines):
        for word in set(WORD.findall(line)):
            found.setdefault(word, []).append(number)
    return found


def tidy_variables(lines):
    """The variables only the timing read, out of 'lines' (one function's C)"""
    changed = True
    while changed:
        changed = False
        declared = {}
        for number, line in enumerate(lines):
            match = DECLARATION.match(line)
            if match and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]* = 0", item.strip()) for item in match.group(3).split(",")):
                for item in match.group(3).split(","):
                    declared[item.split("=")[0].strip()] = number
        where = lines_with(lines)
        for name, at in declared.items():
            word = re.compile(rf"\b{re.escape(name)}\b")
            uses = [number for number in where.get(name, ()) if number != at]
            assignment = re.compile(rf"^\t*{re.escape(name)} = (.*);$")
            if uses and not all((found := assignment.match(lines[number])) and pure(found.group(1))
                                   and not word.search(found.group(1)) for number in uses):
                continue
            for number in reversed(uses):
                del lines[number]
            declaration = DECLARATION.match(lines[at])
            items = [item.strip() for item in declaration.group(3).split(",")
                     if item.split("=")[0].strip() != name]
            if items:
                lines[at] = f"\t{declaration.group(2)} {', '.join(items)};"
            else:
                del lines[at]
                if at < len(lines) and at > 0 and not lines[at].strip() and lines[at - 1].strip() == "{":
                    del lines[at]    # (the blank line after the declarations, none left)
            changed = True
            break
    return lines


def untimed(text):
    """One function's C without the lines of the timing's calls (the writer puts each on a line of its own)"""
    return "\n".join(line for line in text.split("\n") if not TIMING.match(line))


def types_of(ram_h):
    """{name: C type} of the work RAM's variables, and {(structure macro, field): C type} of the structures' fields,
    from the checked C's ram.h"""
    types = {}
    text = ram_h.read_text(encoding="ascii") if ram_h.exists() else ""
    for name, bits in re.findall(r"^#define (\w+) RAM(8|16|32)\(\w+\)$", text, re.M):
        types[name] = f"uint{bits}_t"
    for structure, body in re.findall(r"^struct (\w+)\n\{\n(.*?)^\};", text, re.M | re.S):
        kind, _, address = structure.partition("_")
        macro = f"{kind.upper()}_{address}"     # (struct object_D000: OBJECT_D000(a0)->field)
        for kind, field in re.findall(r"^\t((?:u?int(?:8|16|32)_t))\s+(\w+);$", body, re.M):
            types[(macro, field)] = kind
    return types


LVALUE = re.compile(r"^(?:(\w+)\([^()]*(?:\([^()]*\))?[^()]*\)->(\w+)|(\w+))$")


def type_of(value, types, local):
    """The C type of 'value', a variable or a structure's field (OBJECT_D000(a0)->unk_12), or None"""
    match = LVALUE.match(value)
    if match is None:
        return None
    macro, field, name = match.groups()
    if name is not None:
        return local.get(name) or types.get(name)
    return types.get((macro, field))


def inline_temporaries(lines, types):
    """'t = value;' then the only use of t on the next line: the value there, when it is a variable or a field
    of the same type (nothing runs between the two, so the read is the same)"""
    changed = True
    while changed:
        changed = False
        local, at = {}, {}
        for number, line in enumerate(lines):
            match = DECLARATION.match(line)
            if match and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]* = 0", item.strip()) for item in match.group(3).split(",")):
                for item in match.group(3).split(","):
                    local[item.split("=")[0].strip()] = match.group(2)
                    at[item.split("=")[0].strip()] = number
        where = lines_with(lines)
        for name in [name for name in local if re.fullmatch(r"t\d+(_\d+)?", name)]:
            word = re.compile(rf"\b{re.escape(name)}\b")
            uses = [number for number in where.get(name, ()) if number != at[name]]
            if len(uses) != 2 or uses[1] != uses[0] + 1:
                continue
            found = re.match(rf"^\t*{re.escape(name)} = (.*);$", lines[uses[0]])
            if found is None or not pure(found.group(1)) or len(word.findall(lines[uses[1]])) != 1:
                continue
            value = found.group(1)
            if type_of(value, types, local) != local[name] or re.match(rf"^\t*{re.escape(name)} =", lines[uses[1]]):
                continue
            lines[uses[1]] = word.sub(lambda _: value, lines[uses[1]])
            del lines[uses[0]]
            changed = True
            break
    return lines


def locals_of(lines):
    """{name: (C type, the line of its declaration)} of the variables a function declares with 0"""
    found = {}
    for number, line in enumerate(lines):
        match = DECLARATION.match(line)
        if match and all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]* = 0", item.strip()) for item in match.group(3).split(",")):
            for item in match.group(3).split(","):
                found[item.split("=")[0].strip()] = (match.group(2), number)
    return found


STATEMENT = re.compile(r"^\t*(?!if\b|while\b|do\b|for\b|switch\b|return\b|case\b|else\b|\})[^{}]*;$")


def fold_temporaries(lines):
    """Two ways the 68000's code reads through its own copy of a variable, written as the variable:

        t = v; v += k; x = DATA16(t);         x = DATA16(v); v += k;      (a read through (An)+)
        t = value; v = t; ... t ...           v = value; ... v ...        (a copy kept for the next line)

    when t, of v's type, is read on that one line only, and that line, a plain statement, does not change v"""
    changed = True
    while changed:
        changed = False
        declared = locals_of(lines)
        where = lines_with(lines)
        for name in [name for name in declared if re.fullmatch(r"t\d+(_\d+)?", name)]:
            word = re.compile(rf"\b{re.escape(name)}\b")
            uses = [number for number in where.get(name, ()) if number != declared[name][1]]
            if len(uses) not in (2, 3) or uses != list(range(uses[0], uses[0] + len(uses))) and len(uses) == 3:
                continue
            first = re.match(rf"^(\t*){re.escape(name)} = (.*);$", lines[uses[0]])
            if first is None:
                continue
            indent, value = first.groups()
            if len(uses) == 2 and uses[1] == uses[0] + 2 and value in declared and declared[value][0] == declared[name][0]:
                step = lines[uses[0] + 1]
                use = lines[uses[1]]
                variable = re.compile(rf"\b{re.escape(value)}\b")
                if re.fullmatch(rf"\t*{re.escape(value)}(\+\+|--| [+-]= \w+);", step) and STATEMENT.match(use) \
                        and not variable.search(use) and len(word.findall(use)) == 1:
                    lines[uses[0]:uses[1] + 1] = [word.sub(lambda _: value, use), step]
                    changed = True
                    break
            if len(uses) == 3 and uses[2] == uses[0] + 2:
                copy = re.fullmatch(rf"(\t*)(\w+) = {re.escape(name)};", lines[uses[0] + 1])
                use = lines[uses[2]]
                if copy is None or copy.group(2) not in declared or declared[copy.group(2)][0] != declared[name][0]:
                    continue
                target = copy.group(2)
                if len(word.findall(use)) != 1 or re.match(rf"^\t*{re.escape(target)} [-+*/&|^]?=", use) \
                        or re.search(rf"\b{re.escape(target)}\s*(\+\+|--)", use):
                    continue
                lines[uses[0]:uses[2] + 1] = [f"{indent}{target} = {value};", word.sub(lambda _: target, use)]
                changed = True
                break
    return lines


PUSHED = re.compile(r"^(arg|arg_\w+|argument\w*|stack\w*|saved_\w+)$")
CALL_LINE = re.compile(r"^(\t*(?:\w+ = )?\w+\()(.*)(\);)$")
ASSIGNMENT = re.compile(r"^(\t*)(\w+) = (.*);$")
NAME = re.compile(r"\b[A-Za-z_]\w*\b")
WIDTHS = {"uint8_t": 8, "int8_t": 8, "uint16_t": 16, "int16_t": 16, "uint32_t": 32, "int32_t": 32}
# what a pushed value may be to stand in the call itself: names, numbers, casts, the macros of addresses
ADDRESS_CALLS = re.compile(r"\b(SHORT_ADDRESS|stack_address)\s*\(")
FIXED = re.compile(r"^(rom_\w+|\w+_ADDRESS|SHORT_ADDRESS|stack_address|u?int(8|16|32)_t)$")    # (no call changes them)


def split_arguments(text):
    """A call's arguments, split where they are: at the commas outside parentheses"""
    if not text.strip():
        return []
    cuts = [position for position in top_level(text) if text[position] == ","]
    return [text[first:last].strip() for first, last in zip([0] + [cut + 1 for cut in cuts], cuts + [len(text)])]


def plain_value(value):
    """True for a value read the same wherever it stands: names, numbers, casts, an address"""
    rest = ADDRESS_CALLS.sub("(", value)
    return pure(value) and not re.search(r"[A-Za-z0-9_]\s*\(|->|\[|\?|&&|\|\|", rest)


def pushed_values(lines):
    """A compiler's calls push their arguments, and the C has each push as a variable: what it holds is written in
    the call ("stack_14 = 0u; arg_8 = stack_14; f(arg_8);" is "f(0u);"), and the variables nothing reads then go"""
    declared = {name: kind for name, (kind, _) in locals_of(lines).items()}
    pushed = {name for name in declared if PUSHED.match(name)}
    if not pushed:
        return lines
    known = {}

    def forget(name):
        known.pop(name, None)
        for other in [other for other, value in known.items() if name in NAME.findall(value)]:
            del known[other]

    for number, line in enumerate(lines):
        if not STATEMENT.match(line) or DECLARATION.match(line):
            known.clear()
            continue
        found = CALL_LINE.match(line)
        if found and not ASSIGNMENT.match(line) or found and re.match(r"^\t*\w+ = func_\w+\(", line):
            arguments = split_arguments(found.group(2))
            changed = []
            for argument in arguments:
                if argument in known and argument in pushed:
                    value = known[argument]
                    number_value = re.fullmatch(r"(0x[0-9A-F]+|\d+)u", value)
                    bits = WIDTHS[declared[argument]]
                    if number_value and int(number_value.group(1), 0) < 1 << bits or bits == 32 \
                            or declared.get(value) == declared[argument]:
                        argument = value
                    else:
                        argument = f"({declared[argument]}){value}" if re.fullmatch(r"\w+", value) \
                            else f"({declared[argument]})({value})"
                changed.append(argument)
            if changed != arguments:
                line = lines[number] = found.group(1) + ", ".join(changed) + found.group(3)
        assigned = ASSIGNMENT.match(line)
        if assigned and assigned.group(3) in known and assigned.group(3) in pushed \
                and (WIDTHS[declared[assigned.group(3)]] == 32 or declared.get(known[assigned.group(3)])
                     == declared[assigned.group(3)]):
            line = lines[number] = f"{assigned.group(1)}{assigned.group(2)} = {known[assigned.group(3)]};"
            assigned = ASSIGNMENT.match(line)
        if not assigned or not pure(assigned.group(3)):
            # (a call, or a write through the bus: what is no variable of the function's own may change)
            for name in [name for name, value in known.items()
                         if any(other not in declared and not FIXED.match(other)
                                for other in NAME.findall(re.sub(r"0x[0-9A-F]+u|\d+u", "", value)))]:
                del known[name]
            for name in re.findall(r"&(\w+)", line):
                forget(name)
        target = re.match(r"^\t*(\w+)(?: [-+*/&|^%]?=| <<=| >>=|\+\+|--)", line) or re.match(r"^\t*(?:\+\+|--)(\w+)", line)
        for name in {target.group(1)} if target else set():
            forget(name)
        for name in re.findall(r"(\w+)(?:\+\+|--)", line) + re.findall(r"(?:\+\+|--)(\w+)", line):
            forget(name)
        if assigned and assigned.group(2) in pushed and plain_value(assigned.group(3)) \
                and assigned.group(2) not in NAME.findall(assigned.group(3)):
            known[assigned.group(2)] = assigned.group(3)
    return unread_pushes(lines, pushed)


def unread_pushes(lines, pushed):
    """The assignments of 'pushed' variables that nothing reads, out"""
    for name in sorted(pushed):
        word = re.compile(rf"\b{re.escape(name)}\b")
        if not any(word.search(line) for line in lines):
            continue
        sets = {}       # {line: True when its value is read before the next}
        exposed = False     # (read where no statement before it, in the same run of statements, sets it)
        last = None
        open_ended = set()
        for number, line in enumerate(lines):
            if DECLARATION.match(line) and word.search(line):
                continue
            plain = STATEMENT.match(line) is not None
            found = ASSIGNMENT.match(line)
            own = found is not None and found.group(2) == name and plain
            reads = bool(word.search(found.group(3) if own else line))
            if reads:
                if last is None or not plain:
                    exposed = True
                if last is not None:
                    sets[last] = True
            if not plain:
                if last is not None:
                    open_ended.add(last)
                last = None
                continue
            if own:
                last = number
                sets.setdefault(number, False)
        dead = {number for number, read in sets.items() if not read and not (exposed and number in open_ended)
                and pure(ASSIGNMENT.match(lines[number]).group(3))}
        if dead:
            lines = [line for number, line in enumerate(lines) if number not in dead]
    return lines


def compound(line):
    """'v = v + k;' as 'v += k;' (k one name or number), 'v += 1u;' as 'v++;'"""
    match = re.fullmatch(r"(\t*)(\w+) = (\w+) (\+|-|&|\||\^|<<|>>) (\w+);", line)
    if match is None or match.group(2) != match.group(3):
        return line
    indent, name, _, operator, operand = match.groups()
    if operand == "1u" and operator in "+-":
        return f"{indent}{name}{operator * 2};"
    return f"{indent}{name} {operator}= {operand};"


def unused_copies(lines):
    """'type v = *p_v;' (what a function reads of a value it hands back) where nothing reads v"""
    kept = []
    for number, line in enumerate(lines):
        match = re.fullmatch(r"\t(?:u?int(?:8|16|32)_t) (\w+) = \*p_\w+;", line)
        if match and not any(re.search(rf"\b{match.group(1)}\b", other) for index, other in enumerate(lines)
                             if index != number):
            continue
        kept.append(line)
    return kept


def tidy(text, types=None):
    """One function's C without what the timing's absence leaves ('types': types_of the checked C's ram.h)"""
    lines = text.split("\n")
    lines = tidy_branches(lines)
    lines = inline_temporaries(lines, types or {})
    lines = fold_temporaries(lines)
    lines = pushed_values(lines)
    lines = unused_copies(tidy_variables(lines))
    return "\n".join(compound(line) for line in tidy_branches(lines))


# ---- the readable source and its timing sidecar ----
#
# The sidecar (NAME.timing beside NAME.c) has, for each piece of the file (a function, or what is between two), the
# hash of its readable text and the edits that turn it back into the checked C: the timing's lines put back, and
# what the tidying changed (tools/port/merge_timing.py reads it).

SIDECAR_VERSION = 1


def functions_of(text):
    """'text', a file of the C, in pieces: each function (to the "}" that ends it at the line's start) and what is
    between them (as tools/port/merge_timing.py pieces_of)"""
    pieces, current = [], []
    for line in text.split("\n"):
        current.append(line)
        if line == "}":
            pieces.append("\n".join(current))
            current = []
    pieces.append("\n".join(current))
    return pieces


def piece_hash(text):
    import hashlib
    return hashlib.sha1(text.encode("ascii")).hexdigest()[:16]


def piece_name(text):
    """The function a piece defines (its signature's name), or '-' for what is between functions"""
    found = re.search(r"^[A-Za-z_][\w \t\*]*?\b(\w+)\(.*\)$", text, re.M)
    return found.group(1) if found and text.rstrip().endswith("}") else "-"


def sidecar(timed_text, types):
    """(the clean text of a checked C file, its sidecar's text)"""
    import difflib
    clean_pieces, rows = [], [f"# timing sidecar {SIDECAR_VERSION}: tools/port/merge_timing.py merges it into the "
                                f"clean source to make the C that is built"]
    for piece in functions_of(timed_text):
        clean = tidy(untimed(piece), types) if piece_name(piece) != "-" else piece
        clean_pieces.append(clean)
        rows.append(f"piece {piece_name(clean)} {piece_hash(clean)}")
        clean_lines, timed_lines = clean.split("\n"), piece.split("\n")
        matcher = difflib.SequenceMatcher(None, clean_lines, timed_lines, autojunk=False)
        for kind, i1, i2, j1, j2 in matcher.get_opcodes():
            if kind == "equal":
                continue
            # (clean lines i1 to i2 become these: an insertion where i1 == i2)
            rows.append(f"at {i1} {i2 - i1} {j2 - j1}")
            rows += ["|" + line for line in timed_lines[j1:j2]]
    return "\n".join(clean_pieces), "\n".join(rows) + "\n"


SUFFIX = ".timing"


def merger():
    """tools/port/merge_timing.py, the merge every build runs (an exported port's repository has it too)"""
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "port" / "merge_timing.py"
    spec = importlib.util.spec_from_file_location("merge_timing", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def split_directory(source):
    """Each .c of 'source', the checked C a decompiler has just written, made readable in place, with its sidecar
    beside it (none for a file the split leaves as it is). Every sidecar is merged back at once and must give the
    checked file exactly. Returns how many lines went to the sidecars"""
    merge = merger()
    types = types_of(source / "ram.h")
    for stale in sorted(source.rglob("*" + SUFFIX)):
        stale.unlink()      # (the .c files are all the checked C again: the decompiler wrote every one)
    moved = 0
    for path in sorted(source.rglob("*.c")):
        if path.name == "table.c":
            continue
        timed = path.read_text(encoding="ascii")
        clean, rows = sidecar(timed, types)
        if clean == timed:
            continue
        if merge.merge(clean, rows, str(path)) != timed:
            raise SystemExit(f"{path}: the sidecar does not give the checked C back")
        path.write_text(clean, encoding="ascii")
        path.with_suffix(SUFFIX).write_text(rows, encoding="ascii")
        moved += timed.count("\n") - clean.count("\n")
    return moved


def has_sidecars(source):
    return any(source.rglob("*" + SUFFIX))


def merge_directory(source, out):
    """The C to build from 'source' into 'out': each .c merged with its sidecar, the other files copied; files 'out'
    has that 'source' has not go. A file whose text is the same is not written again (the build's times stay).
    Returns 'out'"""
    merge = merger()
    written = set()
    for path in sorted(source.rglob("*")):
        if path.is_dir() or path.suffix == SUFFIX:
            continue
        target = out / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        rows = path.with_suffix(SUFFIX)
        if path.suffix == ".c" and rows.exists():
            try:
                data = merge.merge(data.decode("ascii"), rows.read_text(encoding="ascii"), str(path)).encode("ascii")
            except merge.Mismatch as problem:
                raise SystemExit(f"merging the timing back: {problem}")
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        written.add(target)
    for path in sorted(out.rglob("*"), reverse=True):
        if path.is_file() and path not in written:
            path.unlink()
    return out


def buildable(source, out):
    """The folder a build compiles for the C in 'source': 'source' itself when it has no sidecars, else its merge
    into 'out'"""
    from pathlib import Path
    source = Path(source)
    return merge_directory(source, Path(out)) if has_sidecars(source) else source


if __name__ == "__main__":
    import sys
    from pathlib import Path
    if len(sys.argv) == 3 and sys.argv[1] == "split":
        print(f"{split_directory(Path(sys.argv[2]))} lines of timing moved to the sidecars")
    elif len(sys.argv) == 4 and sys.argv[1] == "merge":
        merge_directory(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit("Usage: python3 tools/core/genesis/reading.py split DIR | merge DIR OUT")
