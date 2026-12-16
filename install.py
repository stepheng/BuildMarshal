#!/usr/bin/env python3
"""Install the selected checkout into a user-owned Unix prefix."""

import argparse
import contextlib
import fcntl
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile


SOURCE = Path(__file__).resolve().parent
CORE = ("build-slot", "buildmarshal")
COMMANDS = (*CORE, "buildmarshal-swift")
FILES = ("VERSION", *(f"bin/{name}" for name in COMMANDS))
VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def exists(path):
    return path.exists() or path.is_symlink()


def points_to(path, target):
    return path.is_symlink() and os.readlink(path) == target


def entry_points(prefix):
    for name in COMMANDS:
        yield prefix / "bin" / name, f"../lib/buildmarshal/current/bin/{name}"


def package_at(path, *, allow_legacy=True):
    # Earlier releases shipped only the core commands.
    legacy = allow_legacy and not exists(path / "bin/buildmarshal-swift")
    commands = CORE if legacy else COMMANDS
    files = ("VERSION", *(f"bin/{name}" for name in commands))
    return (
        not path.is_symlink() and path.is_dir()
        and VERSION_PATTERN.fullmatch(path.name)
        and {child.name for child in path.iterdir()} == {"VERSION", "bin"}
        and not (path / "bin").is_symlink() and (path / "bin").is_dir()
        and {child.name for child in (path / "bin").iterdir()} == set(commands)
        and all((path / file).is_file() and not (path / file).is_symlink() for file in files)
        and (path / "VERSION").read_text().strip() == path.name
    )


def current_target(current):
    if not exists(current):
        return None
    if current.is_symlink():
        target = os.readlink(current)
        if re.fullmatch(r"versions/[0-9]+\.[0-9]+\.[0-9]+", target) and package_at(current.parent / target):
            return target
    raise ValueError(f"Will not change an unrelated path at {current}")


def install(prefix, root, version):
    current = root / "current"
    package = root / "versions" / version
    target = f"versions/{version}"
    previous = current_target(current)
    for command, link in entry_points(prefix):
        if exists(command) and not points_to(command, link):
            raise ValueError(f"Will not overwrite existing command {command}")

    if exists(package):
        if not package_at(package, allow_legacy=False) or any(
            (package / file).read_bytes() != (SOURCE / file).read_bytes() for file in FILES
        ):
            raise ValueError(f"Existing version at {package} differs from this checkout")
    else:
        package.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as staging:
            draft = Path(staging) / version
            (draft / "bin").mkdir(parents=True)
            for file in FILES:
                shutil.copyfile(SOURCE / file, draft / file)
                (draft / file).chmod(0o644 if file == "VERSION" else 0o755)
            draft.rename(package)

    (prefix / "bin").mkdir(exist_ok=True)
    created = []
    try:
        for command, link in entry_points(prefix):
            if not points_to(command, link):
                command.symlink_to(link)
                created.append((command, link))
        if previous != target:
            with tempfile.TemporaryDirectory(dir=root) as staging:
                pointer = Path(staging) / "current"
                pointer.symlink_to(target)
                pointer.replace(current)
    except OSError:
        for command, link in created:
            if points_to(command, link):
                command.unlink()
        raise

    print(f"Installed BuildMarshal {version}")
    for command, _ in entry_points(prefix):
        print(command)


def remove(prefix, root):
    current = root / "current"
    previous = current_target(current)
    for command, link in entry_points(prefix):
        if points_to(command, link):
            command.unlink()
    if previous:
        current.unlink()
    versions = root / "versions"
    if versions.is_dir():
        for package in versions.iterdir():
            if package_at(package):
                shutil.rmtree(package)
    for directory in (versions, root):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    print(f"Removed BuildMarshal commands from {prefix / 'bin'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--version", help="version in this checkout's VERSION file")
    action.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    prefix = Path(os.path.abspath(args.prefix.expanduser()))
    root = prefix / "lib" / "buildmarshal"
    try:
        if args.remove and not prefix.exists():
            return 0
        if not args.remove:
            version = (SOURCE / "VERSION").read_text().strip()
            if args.version != version or not VERSION_PATTERN.fullmatch(version):
                raise ValueError(f"This checkout provides version {version}, requested {args.version}")
            prefix.mkdir(parents=True, exist_ok=True)

        # Lock the stable prefix so concurrent installs and removals serialize without a leftover lockfile.
        with contextlib.ExitStack() as cleanup:
            fd = os.open(prefix, os.O_RDONLY)
            cleanup.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            for directory in (prefix / "bin", prefix / "lib", root, root / "versions"):
                if directory.is_symlink():
                    raise ValueError(f"Will not follow a symbolic link at {directory}")
            if args.remove:
                remove(prefix, root)
            else:
                install(prefix, root, version)
    except (OSError, ValueError) as error:
        print(f"install.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
