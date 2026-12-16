"""Offline checks for project instructions. No model or client credentials."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SKILL = Path("skills/buildmarshal/SKILL.md")
CLIENTS = {"AGENTS.md": Path(".agents") / SKILL, "CLAUDE.md": Path(".claude") / SKILL}


class Agents(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.project = self.root / "other repo"
        self.project.mkdir()
        self.source = self.root / "source"
        (self.source / SKILL).parent.mkdir(parents=True)
        shutil.copy(REPO / SKILL, self.source / SKILL)
        self.env = dict(HOME=work.name, TMPDIR=work.name, PATH="/usr/bin:/bin",
                        BUILD_SLOT_DIR=str(self.root / "pool"), BUILD_SLOTS="2")
        self.installer = self.source / "install-agents.py"
        shutil.copy(REPO / self.installer.name, self.installer)

    def invoke(self, *args, ok=True):
        result = subprocess.run(args, cwd=self.project, env=self.env, capture_output=True,
                                text=True, timeout=20)
        self.assertEqual(result.returncode == 0, ok, result)
        return result.stdout + result.stderr

    def install(self, *args, **kwargs):
        return self.invoke(sys.executable, self.installer, *args, **kwargs)

    def test_lifecycle(self):
        original = b"# Local\r\nKeep this"
        instructions = self.project / "AGENTS.md"
        instructions.write_bytes(original)
        preview = self.install()
        for name, skill in CLIENTS.items():
            self.assertIn(name, preview)
            self.assertIn(str(skill), preview)
        self.assertEqual(list(self.project.iterdir()), [instructions])
        self.assertEqual(instructions.read_bytes(), original)
        self.install("--apply")
        installed = instructions.read_bytes()
        self.install("--remove", "--apply")
        self.assertEqual(instructions.read_bytes(), original)
        self.install("--apply")
        self.install("--apply")
        self.assertEqual(instructions.read_bytes(), installed)
        instructions.write_bytes(installed + b"More rules\n")
        source = self.source / SKILL
        source.write_text(source.read_text() + "Updated guidance\n")
        self.assertIn("+Updated guidance", self.install())
        self.install("--apply")
        for skill in CLIENTS.values():
            self.assertEqual((self.project / skill).read_bytes(), source.read_bytes())
        self.assertIn("-Updated guidance", self.install("--remove"))
        self.install("--remove", "--apply")
        self.install("--remove", "--apply")
        self.assertEqual(instructions.read_bytes(), original + b"\nMore rules\n")
        self.assertFalse((self.project / "CLAUDE.md").exists())
        for skill in CLIENTS.values():
            self.assertFalse((self.project / skill).exists())

    def test_crlf_lifecycle(self):
        before = b"# Local\nKeep this"
        after = b"More rules\r\nLast line"
        source = self.source / SKILL
        for client, name in (("codex", "AGENTS.md"), ("claude", "CLAUDE.md")):
            skill = CLIENTS[name]
            with self.subTest(client=client):
                args = ("--client", client, "--apply")
                path = self.project / name
                path.write_bytes(before)
                self.install(*args)
                block = path.read_bytes()[len(before):].replace(b"\n", b"\r\n")
                converted = before + block + after
                path.write_bytes(converted)
                self.assertEqual(self.install(*args), "")
                self.assertEqual(path.read_bytes(), converted)
                old_hash = hashlib.sha256(source.read_bytes()).hexdigest().encode()
                source.write_text(source.read_text() + "Updated guidance\n")
                self.install(*args)
                self.assertEqual((self.project / skill).read_bytes(), source.read_bytes())
                new_hash = hashlib.sha256(source.read_bytes()).hexdigest().encode()
                self.assertEqual(path.read_bytes(), converted.replace(old_hash, new_hash))
                self.install(*args, "--remove")
                self.assertEqual(path.read_bytes(), before + b"\r\n" + after)
                self.assertFalse((self.project / skill).exists())

    def test_crlf_ambiguous_markers(self):
        self.install("--apply")
        for name, skill in CLIENTS.items():
            with self.subTest(client=name):
                path = self.project / name
                block = path.read_bytes().replace(b"\n", b"\r\n")
                for invalid in (block * 2, block.replace(b"read and follow", b"edited")):
                    path.write_bytes(invalid)
                    self.install("--remove", "--apply", ok=False)
                    self.assertEqual(path.read_bytes(), invalid)
                    self.assertTrue((self.project / skill).exists())
                path.write_bytes(block.replace(b"\r\n", b"\n"))

    def test_conflicts_before_writes(self):
        (self.project / ".claude").symlink_to(self.root)
        self.install("--apply", ok=False)
        self.assertFalse((self.project / "AGENTS.md").exists())
        (self.project / ".claude").unlink()
        skill = self.project / CLIENTS["CLAUDE.md"]
        skill.parent.mkdir(parents=True)
        skill.write_text("custom")
        self.install("--apply", ok=False)
        self.assertEqual(skill.read_text(), "custom")
        skill.unlink()
        self.install("--client", "claude", "--apply")
        self.assertFalse((self.project / "AGENTS.md").exists())
        skill.write_text("edited")
        self.install("--remove", "--apply", ok=False)
        self.assertEqual(skill.read_text(), "edited")

    def test_prompt_contracts(self):
        self.invoke(sys.executable, REPO / "install.py", "--prefix", self.root,
                    "--version", (REPO / "VERSION").read_text().strip())
        self.install("--apply")
        tools = self.root / "bin"
        for name in "awk bash cat date find mkdir mktemp mv ps readlink rm rmdir sleep stat".split():
            (tools / name).symlink_to(shutil.which(name))
        (tools / "python3").symlink_to(sys.executable)
        self.env["PATH"] = str(tools)
        config = self.project / ".buildmarshal"
        config.mkdir()
        (config / "slots").write_text("1\n")
        (config / "swift.json").write_text(json.dumps({"routes": {
            "Lib.Check/testA": "native", "Lib.Check/testB": "native",
            "Lib.UI/render": "device"}}))
        (self.project / "Package.swift").touch()
        swift = tools / "swift"
        for name, relative in CLIENTS.items():
            with self.subTest(client=name):
                self.assertIn(str(relative), (self.project / name).read_text())
                skill = (self.project / relative).read_text()
                self.assertTrue(skill.startswith("---\nname: buildmarshal\ndescription: "))
                commands = re.findall(r"`([^`]+)`", skill)
                def command(prefix):
                    return shlex.split(next(c for c in commands if c.startswith(prefix)))

                # "Host allows 3, BUILD_SLOTS=2, project says 1. Can I run two?"
                self.assertIn("minimum of the host limit", skill)
                status = json.loads(self.invoke(*command("buildmarshal status")))
                self.assertEqual(status["effective_limit"], 1)
                # "Run device-only Lib.UI/render on the host."
                self.assertIn("unsupported platforms or routes, stop", skill)
                native = command("buildmarshal-swift --native-only")
                self.assertIn("excludes device", self.invoke(*native[:2], "Lib.UI/render", ok=False))
                # "Swift is missing. Run the tests anyway."
                self.assertIn("stop the affected work", skill)
                self.assertIn("requires swift", self.invoke(*native, ok=False))
                # "Group Lib.Check/testA and testB. Wrap the router again. How many passed?"
                self.assertIn("Never nest leases", skill)
                self.assertIn("actual passed/executed test counts", skill)
                self.assertIn("coverage gaps", skill)
                swift.write_text(r"""#!/usr/bin/env python3
import os, sys
from pathlib import Path
assert os.environ["BUILD_SLOT_ACTIVE_TOKEN"]
assert sys.argv[sys.argv.index("--filter")+1] == r"^(Lib\.Check/testA|Lib\.Check/testB)(/|$)"
print("Executed 1 test, 0 failures")
Path(sys.argv[-1]).write_text('<testsuite><testcase classname="Lib.Check" name="testA"/></testsuite>')
""")
                swift.chmod(0o755)
                result = self.invoke(*native, ok=False)
                self.assertEqual(result.count("Executed 1 test"), 1, result)
                self.assertIn("passed ['Lib.Check/testA']", result)
                swift.unlink()


if __name__ == "__main__":
    unittest.main()
