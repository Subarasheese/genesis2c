"""
Name:        rename_symbol.py
Description: renames a function, variable, label or field in an exported port's C, its timing sidecars with it, so
             that the build still merges them into the C the frame check proved equal to the original

Usage: python3 tools/rename.py OLD NEW [--fields]

(In an exported repository this is tools/rename.py; tools/port/export_repo.py copies it there.)

The clean source (src/) and its sidecars (timing/) are merged at build time (tools/merge_timing.py), and each
function's sidecar entry holds a hash of the function's clean text: editing a name by hand stops the build. This
renames OLD to NEW as a whole word everywhere the game's C has it (src/, timing/, translated/, z80/, port/,
generated/), and writes each sidecar's hashes for the renamed text. Before it writes anything it checks, file by file,
that the merged C afterwards is the merged C before with only the name changed: the program is the same.

A name used as a structure's field (after "->" or "."): every field of that name is renamed, in every structure,
only with --fields (unk_14 is a field of many). NEW must be a C identifier that nothing uses yet. A file whose
function no longer matches its sidecar (edited since) stops it: the merge would fail before the rename too.
"""
import hashlib
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))
from merge_timing import Mismatch, merge, pieces_of  # noqa: E402

FOLDERS = ("src", "timing", "translated", "z80", "port", "generated")
SUFFIXES = (".c", ".h", ".timing", ".txt")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
KEYWORDS = {"auto", "break", "case", "char", "const", "continue", "default", "do", "double", "else", "enum", "extern",
            "float", "for", "goto", "if", "inline", "int", "long", "register", "restrict", "return", "short",
            "signed", "sizeof", "static", "struct", "switch", "typedef", "union", "unsigned", "void", "volatile",
            "while", "bool", "true", "false"}


def word(name):
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def files():
    for folder in FOLDERS:
        base = ROOT / folder
        if base.is_dir():
            yield from sorted(path for path in base.rglob("*") if path.is_file() and path.suffix in SUFFIXES)


def renamed_sidecar(rows, old, new, clean):
    """The sidecar's text with OLD renamed in its function names and its lines, and each entry's hash that of the
    renamed clean text's piece"""
    pieces = pieces_of(clean)
    lines = rows.split("\n")
    number = 0
    for k, line in enumerate(lines):
        if line.startswith("|"):
            lines[k] = "|" + word(old).sub(new, line[1:])
        elif line.startswith("piece "):
            parts = line.split(" ")
            if number >= len(pieces):
                raise Mismatch("the sidecar has more entries than the source has pieces")
            parts[1] = word(old).sub(new, parts[1])
            parts[2] = hashlib.sha1(pieces[number].encode("ascii")).hexdigest()[:16]
            lines[k] = " ".join(parts)
            number += 1
    return "\n".join(lines)


def main(arguments):
    fields = "--fields" in arguments
    arguments = [argument for argument in arguments if argument != "--fields"]
    if len(arguments) != 2:
        raise SystemExit(__doc__)
    old, new = arguments
    for name in (old, new):
        if not IDENTIFIER.match(name) or name in KEYWORDS:
            raise SystemExit(f"rename: {name!r} is not a C identifier")
    if not new.isascii():
        raise SystemExit("rename: the C is ASCII")
    texts = {path: path.read_text(encoding="ascii") for path in files()}
    if not any(word(old).search(text) for text in texts.values()):
        raise SystemExit(f"rename: nothing is called {old}")
    taken = [path for path, text in texts.items() if word(new).search(text)]
    if taken:
        raise SystemExit(f"rename: {new} is already used ({taken[0].relative_to(ROOT)})")
    if not fields and any(re.search(rf"(->|\.)\s*{re.escape(old)}(?![A-Za-z0-9_])", text) for text in texts.values()):
        raise SystemExit(f"rename: {old} is a structure's field; --fields renames every field called {old}, in every "
                         "structure")
    board = ROOT / "board"
    if board.is_dir():
        for path in board.rglob("*"):
            if path.is_file() and path.suffix in (".c", ".h", ".cpp", ".hpp") \
                    and word(old).search(path.read_text(encoding="utf-8", errors="replace")):
                raise SystemExit(f"rename: the board uses {old} ({path.relative_to(ROOT)}): not a name of the game's")

    changed = {path: word(old).sub(new, text) for path, text in texts.items()}
    timing = ROOT / "timing"
    for path in texts:
        if path.suffix != ".timing" or not path.is_relative_to(timing):
            continue
        source = ROOT / "src" / path.relative_to(timing).with_suffix(".c")
        if source not in texts:
            raise SystemExit(f"rename: no source for {path.relative_to(ROOT)}")
        try:
            before = merge(texts[source], texts[path], source.name)
            changed[path] = renamed_sidecar(texts[path], old, new, changed[source])
            after = merge(changed[source], changed[path], source.name)
        except Mismatch as problem:
            raise SystemExit(f"rename: {problem}")
        if after != word(old).sub(new, before):
            raise SystemExit(f"rename: {source.relative_to(ROOT)} would not merge into the same C renamed: nothing "
                             "written")
    written = 0
    for path, text in changed.items():
        if text != texts[path]:
            path.write_text(text, encoding="ascii")
            written += 1
    print(f"{old} -> {new}: {written} files")


if __name__ == "__main__":
    main(sys.argv[1:])
