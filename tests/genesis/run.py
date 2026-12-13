"""
Name:        run.py
Description: the regression tests of the Mega Drive tools: small programs of their own, each with a quirk a game has
             shown, run through the whole of the tools and checked frame by frame against the reference

Each case (tests/genesis/cases/NAME.s) is assembled after skeleton.s (asm68k.py) into a cartridge, and then, as for
a game (README.md, "Running it"):

  1. the reference runs it (genref --lazy), saying where its jumps through registers went and what code it ran from
     the RAM;
  2. translate_68000.py and decompile_genesis.py write its translated instructions and its readable C;
  3. what the decompiler said (its log) and the C it wrote are matched against the case's expectations;
  4. check_c.py runs the C against the reference: every frame's hashes must be equal.

A case says what it needs in its first comment lines:

  ; quirk: what it reproduces (shown when it fails; lines of their own run on)
  ; frames: how many frames the check runs (240 by default)
  ; input: FRAME BUTTONS[, FRAME BUTTONS...] (pad 1, as genref --input reads it; nothing pressed by default)
  ; jumps: run          the decompiler and the translation take the reference run's jumps and RAM code, as a game
                        whose ROM alone is not enough does (--jumps)
  ; expect-log: REGEX   a line of the decompiler's log must match (as many as wanted)
  ; forbid-log: REGEX   no line of it may
  ; expect-c: REGEX     the readable C (src/, every .c) must match somewhere
  ; forbid-c: REGEX     it must not
  ; vector N = VALUE    the vector table's entry N (the skeleton's VECTOR_N)

Usage: python3 tests/genesis/run.py [NAME...] [--keep-going] [--frames N] [--list]
The genesis tools must be built (cmake --build build/genesis). Everything is written under build/tests; the check's
CMake build is shared by the cases (build/tests/check), so the board and the 68000 core are built once.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GENESIS = ROOT / "tools" / "core" / "genesis"
OUT = ROOT / "build" / "tests"
sys.path.insert(0, str(HERE))
import asm68k  # noqa: E402

DEFAULT_VECTORS = {0: "STACK_TOP", 1: "reset", 28: "no_interrupt", 30: "vblank",
                   **{number: "no_interrupt" for number in (24, 25, 26, 27, 29, 31)}}


class Case:
    def __init__(self, path):
        self.path = path
        self.name = path.stem
        self.text = path.read_text(encoding="utf-8")
        self.quirk = ""
        self.frames = 240
        self.input = "0 -"
        self.jumps = False
        self.expect_log, self.forbid_log, self.expect_c, self.forbid_c = [], [], [], []
        self.vectors = dict(DEFAULT_VECTORS)
        for line in self.text.splitlines():
            match = re.match(r"^\s*;\s*([\w-]+)\s*:\s*(.*?)\s*$", line)
            vector = re.match(r"^\s*;\s*vector\s+(\d+)\s*=\s*(.*?)\s*$", line)
            if vector:
                self.vectors[int(vector.group(1))] = vector.group(2)
            if not match:
                continue
            key, value = match.group(1).lower(), match.group(2)
            if key == "quirk":
                self.quirk = f"{self.quirk} {value}".strip()
            elif key == "frames":
                self.frames = int(value)
            elif key == "input":
                self.input = "\n".join(item.strip() for item in value.split(","))
            elif key == "jumps":
                self.jumps = value == "run"
            elif key == "expect-log":
                self.expect_log.append(value)
            elif key == "forbid-log":
                self.forbid_log.append(value)
            elif key == "expect-c":
                self.expect_c.append(value)
            elif key == "forbid-c":
                self.forbid_c.append(value)

    def source(self):
        vectors = "\n".join(f"VECTOR_{number} equ {self.vectors.get(number, 'stuck')}" for number in range(64))
        return vectors + "\n" + (HERE / "skeleton.s").read_text(encoding="utf-8") + "\n" + self.text


def run(command, log=None, env=None):
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, cwd=ROOT,
                          env={**os.environ, **(env or {})})
    if log is not None:
        Path(log).write_text(done.stdout + done.stderr, encoding="utf-8")
    return done


def check_case(case, frames=None):
    """None when the case passes, else what went wrong"""
    out = OUT / case.name
    out.mkdir(parents=True, exist_ok=True)
    frames = frames or case.frames
    try:
        image, _ = asm68k.assemble(case.source(), case.name)
    except asm68k.AsmError as problem:
        return f"does not assemble: {problem}"
    image += b"\xFF" * ((-len(image)) % 0x10000)
    rom = out / "rom.md"
    rom.write_bytes(image)
    (out / "input.txt").write_text(case.input + "\n", encoding="ascii")

    # 1. the reference: its jumps and RAM code
    done = run([ROOT / "build" / "bin" / "genref", rom, frames, "--input", out / "input.txt", "--lazy",
                "--hashes", out / "hashes.txt", "--jumps", out / "jumps.txt", "--ram-code", out / "ram_code.txt"],
               out / "reference.log")
    if done.returncode:
        return f"the reference does not run it: {done.stderr.strip()[-300:]}"
    stuck = (out / "reference.log").read_text()
    if "stack: lowest A7" not in stuck:
        return "the reference ran no frame"

    # 2. the translation and the readable C
    jumps = ["--jumps", out / "jumps.txt"] if case.jumps else []
    ram_code = ["--ram-code", out / "ram_code.txt"] if case.jumps else []
    done = run([sys.executable, GENESIS / "translate_68000.py", rom, out / "translated", *jumps, *ram_code],
               out / "translate.log")
    if done.returncode:
        return f"translate_68000.py fails: {(done.stdout + done.stderr).strip()[-600:]}"
    done = run([sys.executable, GENESIS / "decompile_genesis.py", rom, "--out", out / "src",
                "--leaders", out / "leaders.txt", *jumps], out / "decompile.log")
    said = (out / "decompile.log").read_text(encoding="utf-8")
    if done.returncode:
        return f"decompile_genesis.py fails:\n{said.strip()[-1500:]}"

    # 3. what the decompiler said and wrote
    lines = said.splitlines()
    for pattern in case.expect_log:
        if not any(re.search(pattern, line) for line in lines):
            return f"the decompiler's log has no line matching /{pattern}/ (build/tests/{case.name}/decompile.log)"
    for pattern in case.forbid_log:
        found = next((line for line in lines if re.search(pattern, line)), None)
        if found:
            return f"the decompiler's log matches /{pattern}/: {found.strip()}"
    c_text = "\n".join(path.read_text(encoding="utf-8") for path in sorted((out / "src").rglob("*.c")))
    for pattern in case.expect_c:
        if not re.search(pattern, c_text, re.MULTILINE):
            return f"the readable C has nothing matching /{pattern}/ (build/tests/{case.name}/src)"
    for pattern in case.forbid_c:
        found = re.search(pattern, c_text, re.MULTILINE)
        if found:
            line = c_text[:found.start()].count("\n")
            return f"the readable C matches /{pattern}/: {c_text.splitlines()[line].strip()}"

    # 4. the frame check
    done = run([sys.executable, GENESIS / "check_c.py", rom, "--c", out / "src", "--translated", out / "translated",
                "--input", out / "input.txt", "--leaders", out / "leaders.txt", "--frames", frames,
                "--out", OUT / "check"], out / "check.log")
    said = (out / "check.log").read_text(encoding="utf-8")
    if "first frame that differs: None" not in said:
        tail = [line for line in said.splitlines() if not re.match(r"^\[\d+/\d+\]", line)]
        return "the C differs from the reference:\n" + "\n".join(tail[-14:])
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="the cases to run (file names without .s); all by default")
    parser.add_argument("--keep-going", action="store_true", help="run every case, whatever fails")
    parser.add_argument("--frames", type=int, help="frames to check, in place of each case's own")
    parser.add_argument("--list", action="store_true", help="list the cases and their quirks")
    arguments = parser.parse_args()
    cases = [Case(path) for path in sorted((HERE / "cases").glob("*.s"))]
    if arguments.names:
        known = {case.name for case in cases}
        missing = [name for name in arguments.names if name not in known]
        if missing:
            parser.error(f"no such case: {', '.join(missing)}")
        cases = [case for case in cases if case.name in arguments.names]
    if arguments.list:
        for case in cases:
            print(f"{case.name:28} {case.quirk}")
        return 0
    if not (ROOT / "build" / "bin" / "genref").exists():
        print("build the tools first: cmake -S tools/core/genesis -B build/genesis -G Ninja && "
              "cmake --build build/genesis")
        return 2
    failed, passed = [], 0
    for case in cases:
        started = time.monotonic()
        problem = check_case(case, arguments.frames)
        seconds = time.monotonic() - started
        if problem is None:
            print(f"pass  {case.name:28} {seconds:5.1f}s", flush=True)
            passed += 1
            continue
        failed.append(case.name)
        print(f"FAIL  {case.name:28} {seconds:5.1f}s  ({case.quirk})", flush=True)
        print("      " + problem.replace("\n", "\n      "), flush=True)
        if not arguments.keep_going:
            break
    print(f"{passed} passed, {len(failed)} failed" + (f": {' '.join(failed)}" if failed else "")
          + ("" if passed + len(failed) == len(cases) else f", {len(cases) - passed - len(failed)} not run"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
