#!/usr/bin/env python3
"""Preview or apply BuildMarshal project guidance in the current directory."""

import argparse
import difflib
import hashlib
from pathlib import Path
import re
import sys
import tempfile


SKILL = Path("skills/buildmarshal/SKILL.md")
CLIENTS = {"codex": ("AGENTS.md", ".agents"), "claude": ("CLAUDE.md", ".claude")}
MARKER = "<!-- BuildMarshal skill "


def read(path):
    for parent in path.parents:
        if parent.is_symlink():
            raise ValueError(f"Refusing symbolic link at {parent}")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Expected regular file at {path}")
    return path.read_bytes().decode() if path.exists() else None


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def changes(client, source):
    name, directory = CLIENTS[client]
    instructions = Path(name)
    skill = Path(directory) / SKILL
    old = read(instructions)
    copy = read(skill)
    text = old or ""
    origin = "created" if old is None else "existing"
    pointer = f"For BuildMarshal workflows, read and follow `{skill}`."
    newline = "\n"
    pattern = rf"(\r?\n)\1{MARKER}(created|existing) ([0-9a-f]{{64}}) -->\1{re.escape(pointer)}\1"
    match = re.search(pattern, text)
    if text.count(MARKER) != int(bool(match)):
        raise ValueError(f"Check edited or duplicate BuildMarshal instructions in {name}")
    if match:
        newline, origin, checksum = match.groups()
        if copy is None or digest(copy) != checksum:
            raise ValueError(f"Missing or edited skill at {skill}")
        before, after = text[:match.start()], text[match.end():]
    elif copy is not None:
        raise ValueError(f"Unmanaged skill at {skill}")
    else:
        before, after = text, ""

    if source is None:
        # Appended local rules may rely on the generated block's final newline.
        if before and after and not before.endswith("\n") and not after.startswith(("\r", "\n")):
            before += newline
        updated = before + after
        if not updated and origin == "created":
            updated = None
    else:
        block = f"{newline}{newline}{MARKER}{origin} {digest(source)} -->{newline}{pointer}{newline}"
        updated = before + block + after
    return [(skill, copy, source), (instructions, old, updated)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=CLIENTS, help="default: both")
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    source = None if args.remove else (Path(__file__).resolve().parent / SKILL).read_text()
    clients = [args.client] if args.client else CLIENTS
    pending = [change for client in clients for change in changes(client, source)]
    for path, old, new in pending:
        if old == new:
            continue
        print("".join(difflib.unified_diff(
            (old or "").splitlines(True), (new or "").splitlines(True),
            fromfile=str(path), tofile=str(path), n=0)))
        if args.apply:
            if new is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=path.parent) as temp:
                    draft = Path(temp) / path.name
                    draft.write_text(new)
                    if old is not None:
                        draft.chmod(path.stat().st_mode & 0o777)
                    draft.replace(path)
    if not args.apply:
        print("Preview only. Repeat with --apply to write changes.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"install-agents.py: {error}")
