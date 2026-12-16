#!/usr/bin/env python3
"""Installed Gradle routes with a fake wrapper and no Android SDK."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GradleRoutes(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("build-slot", "buildmarshal-gradle"):
            if (ROOT / "bin" / name).exists():
                shutil.copy(ROOT / "bin" / name, tools)
        self.cli = tools / "buildmarshal-gradle"
        self.options = dict(cwd=self.root, env=dict(
            HOME=work.name, PATH="/usr/bin:/bin", BUILD_SLOT_DIR=str(self.root / "build-pool"),
            ANDROID_SERIAL="physical"))
        self.trace = self.root / "trace"
        self.script(self.root / "gradlew", """
: "${BUILD_SLOT_ACTIVE_TOKEN:?}"
echo "${ANDROID_SERIAL:-none} $*" > trace
if [ "$MODE" = hold ]; then exec sleep 60; fi
if [ "$MODE" = fail ]; then exit 23; fi
if [ "$MODE" = stale ]; then exit 0; fi
case "$1" in
  *connected*) folder=outputs/androidTest-results/connected/debug ;;
  *) folder=test-results/testDebugUnitTest ;;
esac
mkdir -p lib/core/build/"$folder"
if [ -n "$CASES" ]; then
  echo "<testsuite>$CASES</testsuite>" > lib/core/build/"$folder"/TEST-test.xml
  exit 0
fi
if [ "$MODE" = ignored ]; then
  echo "<testsuite><testcase classname='pkg.Tests' name='works'><failure/></testcase></testsuite>" > lib/core/build/"$folder"/TEST-test.xml
  exit 0
fi
echo "<testsuite><testcase classname='pkg.Tests' name='${MODE:-works}'/></testsuite>" > lib/core/build/"$folder"/TEST-test.xml
""")

    def script(self, path, body):
        path.write_text("#!/bin/sh\nset -e\n" + body)
        path.chmod(0o755)

    def invoke(self, route="unit", pattern="pkg.Tests.works", code=0):
        result = subprocess.run([self.cli, route, ":lib:core", pattern],
                                capture_output=True, text=True, timeout=10, **self.options)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr

    def fake_device(self):
        self.script(self.cli.with_name("emulator-slot"), """
: "${BUILD_SLOT_ACTIVE_TOKEN:?}"
export ANDROID_SERIAL=emulator-5566
exec "$@"
""")

    def test_unit(self):
        self.invoke()
        self.assertEqual(self.trace.read_text().strip(),
                         "none :lib:core:testDebugUnitTest --tests pkg.Tests.works --rerun")

    def test_instrumentation(self):
        self.assertIn("emulator-slot", self.invoke("instrumentation", "pkg.Tests#works", 2))
        self.assertFalse(self.trace.exists())
        self.fake_device()
        self.invoke("instrumentation", "pkg.Tests#works")
        self.assertEqual(self.trace.read_text().strip(), "emulator-5566 :lib:core:connectedDebugAndroidTest "
                         "-Pandroid.testInstrumentationRunnerArguments.class=pkg.Tests#works --rerun")
        self.options["env"]["MODE"] = "other"
        self.assertIn("no matching", self.invoke("instrumentation", "pkg.Tests#works", 1))

    def test_no_fresh_match(self):
        self.invoke()
        for mode in ("stale", "other"):
            self.options["env"]["MODE"] = mode
            self.assertIn("no matching", self.invoke(code=1))

    def test_skipped_only(self):
        self.options["env"]["CASES"] = ("<testcase classname='pkg.Tests' name='works'><skipped/></testcase>"
                                        "<testcase classname='pkg.Tests' name='other'/>")
        self.assertIn("executed=0 skipped=1", self.invoke(code=1))

    def test_pass_and_skip(self):
        self.fake_device()
        self.options["env"]["CASES"] = ("<testcase classname='pkg.Tests' name='works'/>"
                                        "<testcase classname='pkg.Tests' name='other'><skipped/></testcase>")
        self.assertIn("executed=1 skipped=1", self.invoke("instrumentation", "pkg.Tests"))

    def test_failure(self):
        self.options["env"]["MODE"] = "fail"
        self.invoke(code=23)

    def test_ignored_failure(self):
        self.options["env"]["MODE"] = "ignored"
        self.assertIn("failed", self.invoke(code=1))

    def test_physical(self):
        self.assertIn("physical device", self.invoke("physical", "pkg.Tests#works", 2))
        self.assertFalse(self.trace.exists())

    def test_cancel(self):
        self.fake_device()
        self.options["env"]["MODE"] = "hold"
        with subprocess.Popen([self.cli, "instrumentation", ":lib:core", "pkg.Tests#works"],
                              **self.options) as job:
            for _ in range(100):
                if self.trace.exists() or job.poll() is not None:
                    break
                time.sleep(.05)
            job.terminate()
            self.assertTrue(self.trace.exists())
            self.assertEqual(job.wait(timeout=10), 143)
        self.assertFalse((self.root / "build-pool/1").exists())


if __name__ == "__main__":
    unittest.main()
