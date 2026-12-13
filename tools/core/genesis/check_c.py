"""
Name:        check_c.py
Description: the frame check of a Mega Drive game's readable C: built into genref, run on a recorded input, compared
             frame by frame with the lazy reference

The readable C (decompile_genesis.py --out) runs in place of the 68000 core (genref_readable --readable), with the
translated instructions (translate_68000.py) for the functions it does not have. Each frame's hashes (work RAM
without the stack's bytes, VRAM, CRAM, VSRAM, the picture, the sound, the Z80's RAM) must equal those of the lazy
reference with the same leaders (genref --lazy --leaders). Where a frame differs, both are run again over it and the
first block start that differs is shown, with the 68000's time at each.

Usage: python3 tools/core/genesis/check_c.py ROM --c DIR --translated DIR --input FILE --leaders FILE
       [--z80-c DIR --z80-timing FILE] [--frames 6000] [--blank LOW HIGH]... [--out DIR]
With --z80-c the Z80's program runs as C too (decompile_z80.py): the whole game as C, against the reference with
the Z80's timing model (genref --z80-timing), the Z80's stack left out as the 68000's is.
The stack's bytes are the work RAM's from where the 68000's stack goes down to (--blank, offsets of the work RAM,
hexadecimal): the C keeps its stack in its own variables.
"""
import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GENESIS = Path(__file__).resolve().parent
ROOT = GENESIS.parents[2]
COLUMNS = ["ram", "vram", "cram", "vsram", "picture", "sound", "z80"]


def build(c_dir, translated, out, z80_c=None):
    """genref_readable built with the C and the translated instructions (and the Z80's C), and genref: their paths.
    The readable C is built with its timing merged back in (reading.py): the checked C, byte for byte"""
    import reading
    build_dir = out / "cmake"
    c_dir = reading.buildable(c_dir, out / "merged_c")
    z80_c = reading.buildable(z80_c, out / "merged_z80_c") if z80_c else None
    z80 = [f"-DGENESIS_Z80={Path(z80_c).resolve()}"] if z80_c else ["-UGENESIS_Z80"]
    subprocess.run(["cmake", "-S", str(GENESIS), "-B", str(build_dir), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                    f"-DGENESIS_READABLE={Path(c_dir).resolve()}", f"-DGENESIS_TRANSLATED={Path(translated).resolve()}",
                    *z80], check=True, capture_output=True)
    subprocess.run(["cmake", "--build", str(build_dir), "--target", "genref_readable", "genref"], check=True)
    bin_dir = build_dir.parent / "bin"
    return bin_dir / "genref_readable", bin_dir / "genref"


def hashes(path):
    return [line.split() for line in Path(path).read_text(encoding="ascii").splitlines()]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("rom")
    parser.add_argument("--c", required=True, help="the game's readable C (decompile_genesis.py --out)")
    parser.add_argument("--translated", required=True, help="the translated instructions (translate_68000.py)")
    parser.add_argument("--input", required=True, help="the recorded input")
    parser.add_argument("--leaders", required=True, help="where blocks start (decompile_genesis.py --leaders)")
    parser.add_argument("--frames", type=int, default=6000)
    parser.add_argument("--out", default="build/check")
    parser.add_argument("--z80-c", help="the Z80's C too (decompile_z80.py --out): the whole game as C")
    parser.add_argument("--z80-timing", help="its timing model (decompile_z80.py --timing), which the reference keeps")
    parser.add_argument("--blank", nargs=2, action="append", metavar=("LOW", "HIGH"), default=[],
                        help="work RAM offsets the hashes take as zeros (the stack's)")
    arguments = parser.parse_args()
    out = Path(arguments.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    print("building genref with the C", flush=True)
    readable, board = build(arguments.c, arguments.translated, out, arguments.z80_c)
    base = ["--input", arguments.input, "--leaders", arguments.leaders, "--lazy"]
    if arguments.z80_timing:
        base += ["--z80-timing", arguments.z80_timing]
    z80_blank = []
    if not arguments.blank:
        # the stack: from the lowest A7 the reference reaches up to where it starts
        said = subprocess.run([str(board), arguments.rom, str(arguments.frames), *base], capture_output=True,
                              text=True).stderr
        line = next(line for line in said.splitlines() if line.startswith("stack: lowest A7"))
        low, high = int(line.split()[3].rstrip(","), 16), int(line.split()[5], 16)
        arguments.blank = [(f"{low & 0xFFFF:X}", f"{(high - 1) & 0xFFFF:X}")]
        print(f"the stack: work RAM {arguments.blank[0][0]}-{arguments.blank[0][1]} taken as zeros", flush=True)
        z80 = next((line for line in said.splitlines() if line.startswith("z80 stack:")), None)
        if z80 is not None and arguments.z80_c:
            low, high = int(z80.split()[4].rstrip(","), 16), int(z80.split()[6], 16)
            if high > low:
                z80_blank = ["--z80-blank", f"{low:X}", f"{high - 1:X}"]
                print(f"the Z80's stack: {low:04X}-{high - 1:04X} taken as zeros", flush=True)
    blanks = [item for pair in arguments.blank for item in ("--blank", *pair)] + z80_blank
    run = [*base, *blanks]
    reference = out / "reference_hashes.txt"
    jobs = [[str(board), arguments.rom, str(arguments.frames), *run, "--hashes", str(reference)],
            [str(readable), arguments.rom, str(arguments.frames), *run, "--readable", "--hashes",
             str(out / "c_hashes.txt")]]
    print(f"running {arguments.frames} frames", flush=True)
    with ThreadPoolExecutor() as pool:
        said = list(pool.map(lambda job: subprocess.run(job, capture_output=True, text=True), jobs))
    for done in said:
        for line in done.stderr.splitlines()[-5:]:
            print("  " + line)
    a, b = hashes(reference)[:arguments.frames], hashes(out / "c_hashes.txt")
    print(f"{len(b)} frames of C against the lazy reference, frames that differ: "
          + ", ".join(f"{name} {sum(1 for x, y in zip(a, b) if x[k + 1] != y[k + 1])}"
                      for k, name in enumerate(COLUMNS)))
    first = next((k for k, (x, y) in enumerate(zip(a, b)) if x[1:] != y[1:]), None)
    if first is None and len(b) < len(a):
        first = len(b)
    print("first frame that differs:", first)
    if first is None:
        return 0
    if first < len(b):
        print("  columns:", ", ".join(name for k, name in enumerate(COLUMNS) if a[first][k + 1] != b[first][k + 1]))
    blocks = []
    for binary, name, extra in ((board, "reference", []), (readable, "c", ["--readable"])):
        path = out / f"{name}_blocks.txt"
        blocks.append(path)
        subprocess.run([str(binary), arguments.rom, str(first + 1), *run, *extra, "--blocks", str(path),
                        str(max(first - 1, 0)), str(first)], capture_output=True)
    x, y = (path.read_text(encoding="ascii").split("\n") for path in blocks)
    at = next((k for k, (p, q) in enumerate(zip(x, y)) if p != q), None)
    print("first block that differs in those frames:", at, "of", len(x))
    if at is not None:
        for k in range(max(0, at - 5), min(at + 4, len(x), len(y))):
            print(f"{k:8} reference {x[k]:30} C {y[k]}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
