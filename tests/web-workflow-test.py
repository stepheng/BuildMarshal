#!/usr/bin/env python3
"""Verify the installed npm workflow without a mobile toolchain."""

from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[1]


class WebPrerequisiteTest(unittest.TestCase):
    def test_missing_tool(self):
        for missing, present in (("node", "npm"), ("npm", "node")):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tools:
                (Path(tools) / present).symlink_to(sys.executable)
                result = subprocess.run([sys.executable, __file__, "WebWorkflowTest"],
                                        env={"PATH": tools}, capture_output=True,
                                        text=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"Missing {missing} on PATH", result.stderr)
                self.assertIn("Install Node.js with npm", result.stderr)
                self.assertIn("Ran 0 tests", result.stderr)


class WebWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for tool in ("node", "npm"):
            if not shutil.which(tool):
                raise RuntimeError(f"Missing {tool} on PATH. Install Node.js with npm "
                                   "or add its bin directory to PATH.")

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        tools = self.work / "unix tools"
        tools.mkdir()
        for name in ("awk", "basename", "bash", "cat", "date", "dirname", "find", "mkdir",
                     "mv", "node", "ps", "rm", "rmdir", "sh", "sleep", "stat"):
            (tools / name).symlink_to(shutil.which(name))
        # Invoke npm at its installed path so package-manager shims can find their runtime.
        self.npm = shutil.which("npm")
        self.env = {
            "PATH": str(tools),
            "HOME": work.name,
            "TMPDIR": work.name,
            "BUILD_SLOT_DIR": str(self.work / "pool"),
            "BUILD_SLOT_POLL": "0.05",
            "BUILD_SLOT_TIMEOUT": "10",
            "BUILD_SLOT_GRACE": "1",
        }
        (self.work / "pool.limit").write_text("1\n")

        prefix = self.work / "user prefix"
        version = (REPO / "VERSION").read_text().strip()
        subprocess.run([sys.executable, REPO / "install.py", "--prefix", prefix,
                        "--version", version], check=True, capture_output=True, timeout=10)
        self.wrapper = prefix / "bin" / "build-slot"
        self.project = self.work / "web project"
        self.project.mkdir()
        (self.project / "package.json").write_text('{"scripts":{"test":"node runner.cjs"}}\n')
        (self.project / "runner.cjs").write_text("""
const fs = require('node:fs');
const [file, option, pattern] = process.argv.slice(2);
if (file !== 'tests/file with spaces.test.js' || option !== '--testNamePattern') {
  throw new Error(JSON.stringify(process.argv.slice(2)));
}
if (pattern === 'wait for cancellation') {
  process.on('SIGTERM', () => {
    fs.writeFileSync('stopped', '');
    process.exit(143);
  });
  fs.writeFileSync('started', '');
  setInterval(() => {}, 1000);
} else if (pattern === 'run selected (one|two)') {
  console.log('selected test ran');
} else if (pattern === 'fail selected test') {
  console.error('selected test failed');
  process.exitCode = 7;
} else {
  console.error('no tests matched');
  process.exitCode = 1;
}
""")

    def web(self, pattern):
        return [self.wrapper, self.npm, "test", "--", "tests/file with spaces.test.js",
                "--testNamePattern", pattern]

    def wait_for_file(self, path):
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(path.exists(), f"Timed out waiting for {path.name}")

    def start(self, args, cwd):
        process = subprocess.Popen(args, cwd=cwd, env=self.env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate, timeout=5)
        self.addCleanup(process.terminate)
        return process

    def test_filter_quoting_and_status(self):
        for pattern, expected, message in (
            ("run selected (one|two)", 0, "selected test ran"),
            ("fail selected test", 7, "selected test failed"),
            ("missing test", 1, "no tests matched"),
        ):
            with self.subTest(pattern=pattern):
                result = subprocess.run(self.web(pattern), cwd=self.project, env=self.env,
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertIn(message, result.stdout + result.stderr)

    def test_queues_behind_an_unrelated_build_and_cancels(self):
        holder = self.start([self.wrapper, "sh", "-c", ": > ready; exec sleep 30"], self.work)
        self.wait_for_file(self.work / "ready")
        web = self.start(self.web("wait for cancellation"), self.project)
        self.wait_for_file(self.work / "pool" / f"waiter.{web.pid}")
        self.assertFalse((self.project / "started").exists())

        holder.send_signal(signal.SIGTERM)
        self.assertEqual(holder.wait(timeout=5), 143)
        self.wait_for_file(self.project / "started")
        web.send_signal(signal.SIGTERM)
        self.assertEqual(web.wait(timeout=5), 143)
        self.assertTrue((self.project / "stopped").exists())
        self.assertEqual(list((self.work / "pool").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
