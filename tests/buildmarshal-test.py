#!/usr/bin/env python3
"""Exercise installation and contributor commands from temporary prefixes."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]
VERSION = "0.1.0"


class BuildMarshalTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.prefix = self.work / "user prefix"
        self.project = self.work / "web project"
        self.project.mkdir()
        (self.project / "package.json").write_text("{}\n")
        self.env = {
            "PATH": os.defpath,
            "HOME": str(self.work),
            "TMPDIR": str(self.work),
            "BUILD_SLOT_DIR": str(self.work / "pool"),
        }

    def invoke(self, *args, cwd=None, **overrides):
        return subprocess.run(
            args, cwd=cwd or self.project, env=self.env | overrides,
            capture_output=True, text=True, timeout=10,
        )

    def installer(self, *args, from_checkout=REPO):
        return self.invoke(sys.executable, from_checkout / "install.py",
                           "--prefix", self.prefix, *args)

    def install(self):
        result = self.installer("--version", VERSION)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def cli(self, *args, **kwargs):
        return self.invoke(REPO / "bin" / "buildmarshal", *args, **kwargs)

    def test_pinned_install_versions_paths_and_sample_command(self):
        result = self.install()
        command_bin = self.prefix / "bin"
        for name in ("buildmarshal", "build-slot"):
            command = command_bin / name
            self.assertIn(str(command), result.stdout)
            self.assertEqual(self.invoke(command, "--version").stdout, f"{name} {VERSION}\n")
        result = self.invoke(command_bin / "build-slot", "printf", "%s", "hello world")
        self.assertEqual((result.returncode, result.stdout), (0, "hello world"), result.stderr)
        self.assertFalse((command_bin / "sim-slot").exists())

    def test_opt_in_xcode_cache_config(self):
        self.install()
        command = self.prefix / "bin" / "buildmarshal"
        result = self.invoke(command, "xcode-cache-config")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "COMPILATION_CACHE_ENABLE_CACHING = YES",
            "SWIFT_ENABLE_PREFIX_MAPPING = YES",
            "CLANG_ENABLE_PREFIX_MAPPING = YES",
            "SWIFT_ENABLE_PROJECT_PREFIX_MAPPING = YES",
            "CLANG_ENABLE_PROJECT_PREFIX_MAPPING = YES",
            "SWIFT_OTHER_PREFIX_MAPPINGS = $(WORKSPACE_DIR)=/^ws",
            "CLANG_OTHER_PREFIX_MAPPINGS = $(WORKSPACE_DIR)=/^ws",
        ])
        self.assertEqual(list(self.project.iterdir()), [self.project / "package.json"])
        self.assertEqual(self.invoke(command, "xcode-cache-config", "--apply").returncode, 64)

    def test_reinstall_upgrade_and_remove_keep_unrelated_files(self):
        self.install()
        build_slot = self.prefix / "bin" / "build-slot"
        first_link = build_slot.lstat()
        first_release = build_slot.resolve()
        nearby = build_slot.with_name("unrelated")
        nearby.write_text("untouched\n")
        self.install()
        self.assertEqual(build_slot.lstat().st_ino, first_link.st_ino)
        self.assertEqual(build_slot.resolve(), first_release)

        release = self.work / "next checkout"
        (release / "bin").mkdir(parents=True)
        for file in ("install.py", "bin/buildmarshal", "bin/build-slot", "bin/buildmarshal-swift"):
            shutil.copy2(REPO / file, release / file)
        (release / "VERSION").write_text("0.2.0\n")
        upgraded = self.installer("--version", "0.2.0", from_checkout=release)
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertTrue(first_release.is_file())
        self.assertEqual(self.invoke(build_slot, "--version").stdout, "build-slot 0.2.0\n")

        # A command the user replaces after installation belongs to the user on removal.
        build_slot.unlink()
        build_slot.write_text("#!/bin/sh\necho custom\n")
        build_slot.chmod(0o755)
        removed = self.installer("--remove")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(first_release.exists())
        self.assertFalse(build_slot.with_name("buildmarshal").is_symlink())
        self.assertEqual(self.invoke(build_slot).stdout, "custom\n")
        self.assertEqual(nearby.read_text(), "untouched\n")
        self.assertEqual(self.installer("--remove").returncode, 0)

    def test_remove_pre_swift_install(self):
        self.install()
        command = self.prefix / "bin/buildmarshal-swift"
        command.resolve().unlink()
        command.unlink()
        result = self.installer("--remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.prefix / "bin/build-slot").is_symlink())

    def test_install_refuses_to_overwrite_an_unrelated_command(self):
        command = self.prefix / "bin" / "buildmarshal"
        command.parent.mkdir(parents=True)
        command.write_text("#!/bin/sh\necho existing\n")
        command.chmod(0o755)
        result = self.installer("--version", VERSION)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(command), result.stderr)
        self.assertEqual(self.invoke(command).stdout, "existing\n")
        self.assertFalse(command.with_name("build-slot").exists())

    def test_version_must_match_the_checkout(self):
        result = self.installer("--version", "99.0.0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(VERSION, result.stderr)
        self.assertFalse(self.prefix.exists())

    def test_install_does_not_follow_links_to_other_installations(self):
        elsewhere = self.work / "other tools"
        elsewhere.mkdir()
        self.prefix.mkdir()
        (self.prefix / "lib").symlink_to(elsewhere)
        result = self.installer("--version", VERSION)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.prefix / "lib"), result.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_setup_previews_and_is_idempotent(self):
        # A .git file is how a Git worktree marks the repository root.
        (self.project / ".git").write_text("gitdir: /example/worktree\n")
        (self.project / "Package.swift").touch()
        nested = self.project / "src"
        nested.mkdir()
        settings = self.project / ".buildmarshal"
        settings.mkdir()
        keep = settings / "unrelated"
        keep.write_text("keep\n")
        project_types = settings / "project-types"
        slots = settings / "slots"
        preview = self.cli("setup", "--slots", "2", cwd=nested)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        for value in ("javascript", "swift", str(slots.resolve()), "2"):
            self.assertIn(value, preview.stdout)
        self.assertFalse(project_types.exists())
        self.assertFalse(slots.exists())
        snapshots = []
        for _ in range(2):
            applied = self.cli("setup", "--apply", "--slots", "2", cwd=nested)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            snapshots.append({p.name: (p.read_text(), p.stat().st_mtime_ns) for p in settings.iterdir()})
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(project_types.read_text(), "javascript\nswift\n")
        self.assertEqual(slots.read_text(), "2\n")
        self.assertEqual(keep.read_text(), "keep\n")
        self.assertEqual(self.cli("setup", "--apply").returncode, 0)
        self.assertEqual(slots.read_text(), "2\n")

    def unix_path(self):
        tools = self.work / "unix tools"
        tools.mkdir()
        for name in ("awk", "bash", "cat", "date", "find", "mkdir", "mktemp", "mv",
                     "ps", "readlink", "rm", "rmdir", "sleep", "stat"):
            (tools / name).symlink_to(shutil.which(name, path=os.defpath))
        return str(tools)

    def test_web_doctor_succeeds_without_platform_or_agent_tools(self):
        self.install()
        doctor = self.prefix / "bin" / "buildmarshal"
        result = self.invoke(doctor, "doctor", PATH=self.unix_path())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"buildmarshal {VERSION}", result.stdout)
        self.assertIn(f"build-slot {VERSION}", result.stdout)
        self.assertIn(str(doctor), result.stdout)
        self.assertIn("javascript", result.stdout)

    def test_clean_install_shares_capacity_across_two_projects(self):
        self.install()
        self.env["PATH"] = self.unix_path()
        command_bin = self.prefix / "bin"
        build_slot = command_bin / "build-slot"
        buildmarshal = command_bin / "buildmarshal"
        other_project = self.work / "other project"
        other_project.mkdir()
        (other_project / "Package.swift").touch()
        Path(f"{self.env['BUILD_SLOT_DIR']}.limit").write_text("1\n")
        for project in (self.project, other_project):
            preview = self.invoke(buildmarshal, "setup", cwd=project)
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertFalse((project / ".buildmarshal").exists())
            setup = self.invoke(buildmarshal, "setup", "--apply", cwd=project)
            self.assertEqual(setup.returncode, 0, setup.stderr)
            doctor = self.invoke(buildmarshal, "doctor", cwd=project)
            self.assertEqual(doctor.returncode, 0, doctor.stderr)

        ready, release = self.work / "ready", self.work / "release"
        payload = """
import pathlib, sys, time
pathlib.Path(sys.argv[1]).touch()
for _ in range(250):
    if pathlib.Path(sys.argv[2]).exists():
        break
    time.sleep(0.02)
else:
    raise SystemExit("fixture release timed out")
"""
        env = self.env | {"BUILD_SLOT_POLL": "0.05", "BUILD_SLOT_TIMEOUT": "8"}
        with subprocess.Popen([build_slot, sys.executable, "-c", payload, ready, release],
                              cwd=self.project, env=env) as holder:
            try:
                deadline = time.monotonic() + 4
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(ready.exists())
                mark = self.work / "second-ran"
                second = "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()"
                with subprocess.Popen([build_slot, sys.executable, "-c", second, mark],
                                      cwd=other_project, env=env) as waiter:
                    try:
                        deadline = time.monotonic() + 4
                        while True:
                            result = self.invoke(buildmarshal, "status", "--json")
                            self.assertEqual(result.returncode, 0, result.stderr)
                            status = json.loads(result.stdout)
                            if status["waiters"] or time.monotonic() >= deadline:
                                break
                            time.sleep(0.02)
                        self.assertEqual(status["capacity"], 1)
                        self.assertEqual(len(status["holders"]), 1)
                        self.assertEqual(len(status["waiters"]), 1)
                        self.assertFalse(mark.exists())
                    finally:
                        release.touch()
                    self.assertEqual(waiter.wait(timeout=4), 0)
                    self.assertTrue(mark.exists())
            finally:
                release.touch()
            self.assertEqual(holder.wait(timeout=4), 0)
        final = self.invoke(buildmarshal, "status", "--json")
        self.assertEqual(final.returncode, 0, final.stderr)
        self.assertEqual(json.loads(final.stdout)["holders"], [])
        self.assertEqual(json.loads(final.stdout)["waiters"], [])
        removed = self.installer("--remove")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(buildmarshal.exists())
        self.assertFalse(build_slot.exists())

    def test_doctor_names_missing_dependencies_and_configuration_errors(self):
        tools = self.work / "incomplete tools"
        tools.mkdir()
        (tools / "bash").symlink_to(shutil.which("bash", path=os.defpath))
        result = self.cli("doctor", PATH=str(tools))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Missing: awk", result.stderr)
        self.assertIn("Install", result.stderr)
        result = self.cli("doctor", BUILD_SLOTS="0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("BUILD_SLOTS", result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root can write through mode 0500")
    def test_doctor_checks_where_the_pool_log_will_be_created(self):
        parent = self.work / "runner"
        pool = parent / "pool"
        pool.mkdir(parents=True)
        parent.chmod(0o500)
        self.addCleanup(parent.chmod, 0o700)
        result = self.cli("doctor", BUILD_SLOT_DIR=str(pool))
        self.assertEqual(result.returncode, 1)
        self.assertIn("writable runner path", result.stderr)


if __name__ == "__main__":
    unittest.main()
