"""
Name:        check_port.py
Description: checks an exported port's program against the reference, frame by frame

Usage: python3 tools/check.py PROGRAM ROM

(In an exported repository this is tools/check.py; tools/port/export_repo.py copies it there, with checks/.)

Runs PROGRAM (the port, built) on ROM with the recorded input checks/input.txt, without a window or sound, and has
it write a hash of each frame's state: the work RAM, the video memory, the palette, the scroll table, the picture,
the sound and the Z80 (its --hashes). Those must be checks/reference_hashes.txt's, which the reference emulator wrote
for the same input: then the program is still the original on every frame of it. checks/check.txt says how many
frames, and the work RAM's ranges both sides take as zeros (the stack's, which the C does not keep as the 68000
does). Prints the frames that differ in each part and the first one; exits 1 if any does.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKS = ROOT / "checks"
PARTS = ("ram", "vram", "cram", "vsram", "picture", "sound", "z80")


def settings():
    frames, blanks = 6000, []
    for line in (CHECKS / "check.txt").read_text().splitlines():
        words = line.split("#")[0].split()
        if not words:
            continue
        if words[0] == "frames":
            frames = int(words[1])
        elif words[0] == "blank":
            blanks.append((words[1], words[2]))
    return frames, blanks


def main(arguments):
    if len(arguments) != 2:
        raise SystemExit(__doc__)
    program, rom = arguments
    frames, blanks = settings()
    with tempfile.TemporaryDirectory() as work:
        hashes = Path(work) / "hashes.txt"
        command = [program, rom, "--input", str(CHECKS / "input.txt"), "--hashes", str(hashes), "--fast",
                   "--frames", str(frames)]
        for low, high in blanks:
            command += ["--blank", low, high]
        environment = dict(os.environ, SDL_VIDEO_DRIVER="dummy", SDL_AUDIO_DRIVER="dummy")
        subprocess.run(command, check=True, env=environment)
        found = hashes.read_text().splitlines()
    wanted = (CHECKS / "reference_hashes.txt").read_text().splitlines()[:frames]
    differ = {part: 0 for part in PARTS}
    first = None
    for number in range(frames):
        mine = found[number].split() if number < len(found) else []
        theirs = wanted[number].split() if number < len(wanted) else []
        if mine != theirs:
            first = number if first is None else first
            for k, part in enumerate(PARTS, start=1):
                if k >= len(mine) or k >= len(theirs) or mine[k] != theirs[k]:
                    differ[part] += 1
    print(f"{frames} frames against the reference, frames that differ: "
          + ", ".join(f"{part} {count}" for part, count in differ.items()))
    if first is None:
        print("equal on every frame")
        return 0
    print(f"first frame that differs: {first}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
