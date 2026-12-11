"""
Name:        merge_timing.py
Description: the clean source and its timing sidecar merged into the C that is built

Usage: python3 merge_timing.py SOURCE.c SIDECAR.timing OUT.c

The clean source is the game's C as a person reads and edits it: its logic, without the calls that keep the
original's time (md_block, where a block of the 68000's code starts, and cycles, the time its instructions take).
The sidecar (tools/core/genesis/reading.py write_clean) has, for each function, the edits that put those back: the
program built is then the C that the frame check proved equal to the original on every frame, byte for byte.

Each function's entry in the sidecar has the hash of the clean text it was made from. A function whose text has
changed since stops the merge, with its name: its time is not the original's any more, and the program would not
be the original's.
"""
import hashlib
import sys
from pathlib import Path


class Mismatch(Exception):
    pass


def pieces_of(text):
    """'text', a file of the C, in pieces: each function (to the "}" that ends it at the line's start) and what is
    between them (as reading.py functions_of)"""
    pieces, current = [], []
    for line in text.split("\n"):
        current.append(line)
        if line == "}":
            pieces.append("\n".join(current))
            current = []
    pieces.append("\n".join(current))
    return pieces


def read_sidecar(rows, name):
    """[(function, hash, [(at, removed, [lines])])] from a sidecar's text"""
    entries = []
    lines = rows.split("\n")
    if not lines or not lines[0].startswith("# timing sidecar 1"):
        raise Mismatch(f"{name}: not a timing sidecar this script reads")
    k = 1
    while k < len(lines):
        line = lines[k]
        k += 1
        if not line:
            continue
        words = line.split()
        if words[0] == "piece":
            entries.append((words[1], words[2], []))
        elif words[0] == "at":
            at, removed, added = int(words[1]), int(words[2]), int(words[3])
            body = [text[1:] for text in lines[k:k + added]]
            if len(body) != added or any(not text.startswith("|") for text in lines[k:k + added]):
                raise Mismatch(f"{name}: a sidecar line is missing at {k + 1}")
            k += added
            entries[-1][2].append((at, removed, body))
        else:
            raise Mismatch(f"{name}: line {k} of the sidecar is not one this script reads")
    return entries


def merge(clean, rows, name="source"):
    """The C to build, from a clean file's text and its sidecar's"""
    pieces = pieces_of(clean)
    entries = read_sidecar(rows, name)
    if len(pieces) != len(entries):
        raise Mismatch(f"{name}: {len(pieces)} functions and gaps between them, the sidecar has {len(entries)}: a "
                       "function was added or taken out since the sidecar was made")
    merged = []
    for piece, (function, wanted, edits) in zip(pieces, entries):
        if hashlib.sha1(piece.encode("ascii")).hexdigest()[:16] != wanted:
            raise Mismatch(f"{name}: {function} is not the text its timing was made for (edited since?): the C "
                           "would not keep the original's time")
        lines = piece.split("\n")
        for at, removed, body in reversed(edits):
            lines[at:at + removed] = body
        merged.append("\n".join(lines))
    return "\n".join(merged)


def main(arguments):
    if len(arguments) != 3:
        raise SystemExit(__doc__)
    source, sidecar, out = Path(arguments[0]), Path(arguments[1]), Path(arguments[2])
    try:
        text = merge(source.read_text(encoding="ascii"), sidecar.read_text(encoding="ascii"), source.name)
    except Mismatch as problem:
        raise SystemExit(f"merge_timing: {problem}")
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists() or out.read_text(encoding="ascii") != text:
        out.write_text(text, encoding="ascii")


if __name__ == "__main__":
    main(sys.argv[1:])
