"""Installed router checks. Only the generated local packages use a real toolchain."""
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
A = "AlphaTests.Check/testA"
B = "AlphaTests.Proof/abc()"
C = "AlphaTests.Check/testExtra"


class Routes(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        prefix = self.root / "user prefix"
        subprocess.run([sys.executable, REPO / "install.py", "--prefix", prefix,
                        "--version", (REPO / "VERSION").read_text().strip()],
                       check=True, capture_output=True)
        self.command = prefix / "bin/buildmarshal-swift"
        self.tools = self.root / "tools"
        self.tools.mkdir()
        for name in "awk bash cat date dirname find mkdir mv ps rm rmdir sleep stat python3".split():
            (self.tools / name).symlink_to(shutil.which(name))
        self.env = dict(PATH=str(self.tools), HOME=work.name, TMPDIR=work.name,
                        BUILD_SLOT_DIR=str(self.root / "pool"), BUILD_SLOTS="1",
                        CLANG_MODULE_CACHE_PATH=str(self.root / "cache"))
        self.config = self.root / ".buildmarshal/swift.json"
        self.config.parent.mkdir()
        self.log = self.root / "runs"
        self.runner = self.root / "fake"
        self.runner.write_text("""#!/usr/bin/env python3
from pathlib import Path
import os, sys
mode, selection, report = sys.argv[1:]
assert os.environ['BUILD_SLOT_ACTIVE_TOKEN']
with open("runs", "a") as out:
    print(mode, selection, file=out)
cases = ""
for entry in selection.split(","):
    suite, method = entry.split("/")
    cases += f'<testcase classname="{suite}" name="{method}"/>'
Path(report).write_text("<testsuite>" + cases + "</testsuite>")
""")
        self.runner.chmod(0o755)
        self.configure({A: "standalone", B: "standalone", C: "device"})

    def configure(self, routes):
        self.config.write_text(json.dumps({"routes": routes, "runners": {
            name: "./fake" for name in ("standalone", "hosted", "device")}}))

    def invoke(self, *args, nested=False):
        cmd = [self.command, *args]
        if nested:
            cmd.insert(0, self.command.with_name("build-slot"))
        return subprocess.run(cmd, cwd=self.root, env=self.env, timeout=100,
                              text=True, capture_output=True)

    def test_preview_and_preflight(self):
        preview = self.invoke("--preview", A, C)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        for method, route in [(A, "standalone"), (C, "device")]:
            self.assertIn(f"{method} -> {route}:", preview.stdout)
        for args in [(A, C), (A, B + "x"), ("--native-only", A), ("--hosted", C)]:
            self.assertNotEqual(self.invoke(*args).returncode, 0)
        self.configure({A: "invalid"})
        self.assertNotEqual(self.invoke(A).returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / "pool").exists())

    def test_missing_later_runner_prevents_partial_run(self):
        config = json.loads(self.config.read_text())
        config["runners"]["device"] = "./missing"
        self.config.write_text(json.dumps(config))
        self.assertNotEqual(self.invoke("--device", A, C).returncode, 0)
        self.assertFalse(self.log.exists())

    def test_grouped_and_explicit_routes_share_one_slot(self):
        result = self.invoke("--device", A, B, C, nested=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), [f"standalone {A},{B}", f"device {C}"])
        self.assertEqual(len((self.root / "pool.log").read_text().splitlines()), 1)
        self.configure({A: "hosted"})
        self.assertEqual(self.invoke("--hosted", A).returncode, 0)

    def test_cancel_queued_and_running_routes(self):
        # The silent adapter handles HUP and returns success after cleanup.
        with self.runner.open("a") as script:
            script.write("""
if os.environ.get("PAUSE") and mode == "standalone":
    import signal, time
    def stop(number, frame):
        Path("stopped").touch()
        sys.exit(0)
    signal.signal(signal.SIGHUP, stop)
    Path("ready").touch()
    while not Path("release").exists():
        time.sleep(0.02)
""")
        pool = self.root / "pool"

        def wait_for(check):
            deadline = time.monotonic() + 5
            while not check() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(check())

        def start(method):
            job = subprocess.Popen([self.command, "--device", method, C], cwd=self.root,
                                   env=dict(self.env, PAUSE="1", BUILD_SLOT_POLL="0.05"),
                                   stdout=subprocess.DEVNULL)
            self.addCleanup(job.wait, timeout=5)
            self.addCleanup(job.terminate)
            return job

        running = start(A)
        try:
            wait_for((self.root / "ready").exists)
            queued = start(B)
            wait_for(lambda: any(pool.glob("waiter.*")))
            queued.terminate()
            queued_code = queued.wait(timeout=5)
            waiter_left = any(pool.glob("waiter.*"))
            running.send_signal(signal.SIGHUP)
            running_code = running.wait(timeout=5)
            self.assertEqual((queued_code, running_code), (143, 129))
            self.assertFalse(waiter_left)
            self.assertTrue((self.root / "stopped").exists())
            self.assertEqual(list(pool.iterdir()), [])
        finally:
            (self.root / "release").touch()
            wait_for(lambda: not any(pool.iterdir()))

        self.assertEqual(self.invoke(B).returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), [f"standalone {A}", f"standalone {B}"])

    def test_adapter_failure_and_identity(self):
        self.runner.write_text("#!/bin/sh\nexit 37\n")
        self.assertEqual(self.invoke(A).returncode, 37)
        for case in ["", '<testcase classname="Other.Check" name="testA"/>',
                     '<testcase classname="AlphaTests.Check" name="testA"><skipped/></testcase>']:
            self.runner.write_text(f"""#!/bin/sh
echo '<testsuite>{case}</testsuite>' > "$3"
""")
            self.assertNotEqual(self.invoke(A).returncode, 0)

    @unittest.skipUnless(shutil.which("swift") and sys.platform == "darwin", "requires macOS Swift 6")
    def test_native_packages(self):
        # Outer CI sandboxes may disallow nested sandbox-exec. Only these generated
        # dependency-free fixture manifests use this shim.
        swift = self.tools / "swift"
        swift.write_text(f'#!/bin/sh\nshift\nexec "{shutil.which("swift")}" test --disable-sandbox "$@"\n')
        swift.chmod(0o755)
        self.env["PATH"] += ":/usr/bin:/bin"
        for module, path in [("AlphaTests", "Tests/AlphaTests"), ("BetaChecks", "custom/spec")]:
            package = self.root / module
            tests = package / path
            tests.mkdir(parents=True)
            custom = "" if module == "AlphaTests" else f', path: "{path}"'
            (package / "Package.swift").write_text(f"""// swift-tools-version: 6.0
import PackageDescription
let package = Package(name: "Probe", targets: [.testTarget(name: "{module}"{custom})])
""")
            file = tests / "Checks.swift"
            source = """import XCTest
import Testing
struct Proof { @Test func abc() { #expect(1 == 1) } }
final class Check: XCTestCase {
    func testA() {}
    func testAlso() { XCTFail() }
}
"""
            file.write_text(source)
            a, b, missing = [name.replace("AlphaTests", module) for name in (A, B, C)]
            self.config.write_text(json.dumps({"package": module,
                                              "routes": dict.fromkeys([a, b, missing], "native")}))
            result = self.invoke("--native-only", a, b)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            selected = self.invoke(b)
            self.assertEqual(selected.returncode, 0, selected.stderr + selected.stdout)
            self.assertIn(f"{b} -> native:", selected.stdout)
            self.assertIn("Test abc() passed", selected.stdout)
            self.assertIn("Test run with 1 test in 1 suite passed", selected.stdout)
            unmatched = self.invoke(missing)
            self.assertNotEqual(unmatched.returncode, 0)
            self.assertIn(f"expected ['{missing}'], passed []", unmatched.stderr)
            self.assertNotEqual(self.invoke(a, missing).returncode, 0)
            file.write_text(source.replace("1 == 1", "1 == 2"))
            failed = self.invoke(b)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Expectation failed", failed.stdout + failed.stderr)


if __name__ == "__main__":
    unittest.main()
