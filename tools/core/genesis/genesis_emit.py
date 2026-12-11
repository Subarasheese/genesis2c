"""
Name:        genesis_emit.py
Description: the 68000's C writer (m68000/emit.py) with the Mega Drive's effects: the lazy model's timing
             (timed_builder.py) and the calls of the translated instructions (genesis_program.core_stub), as calls of
             the game's runtime (genesis/runtime/game/support.h)

    md_block(0x000B10u);        the lazy model's block start: the board catches up, an interrupt may be taken
    cycles(n);                  the 68000's time
    core_call(address, ...);    a function the C does not have, run on the translated instructions
    core_argument(offset, value, bytes);  before it: what the caller pushed, for its stack in memory
    stack_enter(); stack_call(offset, return address); stack_write(offset, value, bytes); ...
                                a game compiled from C: the 68000's stack, kept in memory (decompiler/stack.py REAL_STACK)
"""
from decompiler import cprint, stack
from v60 import ir
from m68000 import emit

Base = emit.Writer
BasePrinter = emit.Printer
CYCLE_HELPERS = {"cycles_mulu": "mulu_cycles", "cycles_muls": "muls_cycles", "cycles_divu": "divu_cycles",
                 "cycles_divs": "divs_cycles", "cycles_chk": "chk_cycles"}


class Printer(BasePrinter):
    def helper(self, name, args, bits):
        if name in CYCLE_HELPERS:
            values = ", ".join(self.exact(arg).text for arg in args)
            return cprint.Value(f"{CYCLE_HELPERS[name]}({values})", cprint.PRIMARY, True, "u32")
        if name == "status_system":
            return cprint.Value("status_system()", cprint.PRIMARY, True, "u32")
        if name == "core_register":
            return cprint.Value(f"core_registers[{args[0].value}]", cprint.PRIMARY, True, "u32")
        if name == "core_flag":
            return cprint.Value(f"core_flags[{args[0].value}]", cprint.PRIMARY, True, "u32")
        return super().helper(name, args, bits)


class Writer(Base):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.printer = Printer(self)

    def call_expression(self, target, return_address, entry=None):
        text = super().call_expression(target, return_address, entry)
        if self.emitter.resolve(target, entry)[0] in stack.COROUTINES:
            # (on a stack of its own, where an interrupt's handler may leave it and a later call goes on with it)
            return f"run_coroutine({text.partition('(')[0]})"
        return text

    def stack_value(self, name, number, arg):
        """An argument of the stack's effects: an offset from where SP stood as the function started, or a value"""
        value = arg.value if isinstance(arg, ir.Const) else None
        if value is None or name == "stack_write" and number == 1:
            return str(self.exact(arg))
        if name in ("stack_call", "stack_call_to") and number == 1 or name == "stack_base" and number == 0:
            return f"0x{value:06X}u"
        return str(value - (1 << 32) if value & 0x80000000 else value)

    def effect(self, statement):
        name, args = statement.name, statement.args
        if name == "md_block":
            return [f"md_block(0x{args[0].value:06X}u);"]
        if name == "cycles":
            return [f"cycles({self.exact(args[0])});"]
        if name == "invalid_jump":
            return [f"invalid_jump({self.exact(args[0])});"]
        if name == "set_stack":
            return [f"set_stack(0x{args[0].value:06X}u);"]
        if name == "invalid_call":
            return [f"invalid_call({self.exact(args[0])});"]
        if name in stack.REAL_STACK_EFFECTS:
            return [f"{name}({', '.join(self.stack_value(name, number, arg) for number, arg in enumerate(args))});"]
        if name == "resume_interrupted":
            return [f"resume_interrupted({self.exact(args[0])}, {self.exact(args[1])});"]
        if name == "core_argument":
            return [f"core_argument({args[0].value}u, {self.exact(args[1])}, {args[2].value}u);"]
        if name == "core_call":
            values = ", ".join(str(self.exact(arg)) for arg in args[1:])
            return [f"core_call(0x{args[0].value:06X}u, {values});"]
        return super().effect(statement)


def install():
    emit.Writer = Writer
    emit.Printer = Printer
