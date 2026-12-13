"""
Name:        check_z80.py
Description: the frame check of a Mega Drive game's Z80 program as C: built into genref, run on a recorded input,
             compared frame by frame with the reference's lazy Z80

The Z80's C (decompile_z80.py --out) runs in place of the Z80's core where the Z80's RAM holds its program
(genref_z80); the reference runs the core with the same timing model (genref --z80-timing, decompile_z80.py
--timing). The 68000 is the reference's in both (genref --lazy). Each frame's hashes (the work RAM, VRAM, CRAM,
VSRAM, the picture, the sound's samples, the Z80's RAM without its stack's bytes) must be equal. Where a frame
differs, both runs list their blocks up to it (MS_BLOCKS: each block's time and cycles, the reference's address)
and the first block that differs is shown.

Usage: python3 tools/core/genesis/check_z80.py ROM --c DIR --timing FILE --input FILE [--frames 6000] [--out DIR]
The stack's bytes are the Z80's RAM from the lowest SP the reference's lazy Z80 starts a block with up to the
highest: the C keeps its stack in its own variables.
"""
import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GENESIS = Path(__file__).resolve().parent
COLUMNS = ["ram", "vram", "cram", "vsram", "picture", "sound", "z80"]


def build(c_dir, out):
    """genref_z80 built with the Z80's C, and genref: their paths. The C is built with its timing merged back in
    (reading.py): the checked C, byte for byte"""
    import reading
    build_dir = out / "cmake"
    c_dir = reading.buildable(c_dir, out / "merged_z80_c")
    subprocess.run(["cmake", "-S", str(GENESIS), "-B", str(build_dir), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
                    f"-DGENESIS_Z80={Path(c_dir).resolve()}"], check=True, capture_output=True)
    subprocess.run(["cmake", "--build", str(build_dir), "--target", "genref_z80", "genref"], check=True)
    bin_dir = build_dir.parent / "bin"
    return bin_dir / "genref_z80", bin_dir / "genref"


def hashes(path):
    return [line.split() for line in Path(path).read_text(encoding="ascii").splitlines()]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("rom")
    parser.add_argument("--c", required=True, help="the Z80's C (decompile_z80.py --out)")
    parser.add_argument("--timing", required=True, help="its timing model (decompile_z80.py --timing)")
    parser.add_argument("--input", required=True, help="the recorded input")
    parser.add_argument("--frames", type=int, default=6000)
    parser.add_argument("--out", default="build/check_z80")
    arguments = parser.parse_args()
    out = Path(arguments.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    print("building genref with the Z80's C", flush=True)
    c_run, board = build(arguments.c, out)
    base = ["--input", arguments.input, "--lazy"]
    said = subprocess.run([str(board), arguments.rom, str(arguments.frames), *base, "--z80-timing", arguments.timing],
                          capture_output=True, text=True).stderr
    line = next((line for line in said.splitlines() if line.startswith("z80 stack:")), None)
    if line is None:
        print("the Z80 never ran the program")
        return 1
    low, high = int(line.split()[4].rstrip(","), 16), int(line.split()[6], 16)
    blank = ["--z80-blank", f"{low:X}", f"{max(high - 1, low):X}"] if high > low else []
    print(f"the Z80's stack: {low:04X}-{high - 1:04X} taken as zeros" if blank else "the Z80's stack: never used")
    reference = out / "reference_hashes.txt"
    jobs = [[str(board), arguments.rom, str(arguments.frames), *base, *blank, "--z80-timing", arguments.timing,
             "--hashes", str(reference)],
            [str(c_run), arguments.rom, str(arguments.frames), *base, *blank, "--hashes", str(out / "c_hashes.txt")]]
    print(f"running {arguments.frames} frames", flush=True)
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda job: subprocess.run(job, capture_output=True, text=True), jobs))
    a, b = hashes(reference)[:arguments.frames], hashes(out / "c_hashes.txt")
    print(f"{len(b)} frames of the Z80's C against the reference's lazy Z80, frames that differ: "
          + ", ".join(f"{name} {sum(1 for x, y in zip(a, b) if x[k + 1] != y[k + 1])}"
                      for k, name in enumerate(COLUMNS)))
    first = next((k for k, (x, y) in enumerate(zip(a, b)) if x[1:] != y[1:]), None)
    if first is None and len(b) < len(a):
        first = len(b)
    print("first frame that differs:", first)
    if first is None:
        return 0
    logs = []
    for binary, name, extra in ((board, "reference", ["--z80-timing", arguments.timing]), (c_run, "c", [])):
        path = out / f"{name}_z80_blocks.txt"
        logs.append(path)
        subprocess.run([str(binary), arguments.rom, str(first + 1), *base, *blank, *extra],
                       capture_output=True, env={**os.environ, "MS_BLOCKS": str(path)})
    x, y = (path.read_text(encoding="ascii").split("\n") for path in logs)
    at = next((k for k, (p, q) in enumerate(zip(x, y)) if p.split()[:2] != q.split()[:2]), None)
    print("first block that differs:", at, "of", len(x))
    if at is not None:
        for k in range(max(0, at - 5), min(at + 4, len(x), len(y))):
            print(f"{k:10} reference {x[k]:28} C {y[k]}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
