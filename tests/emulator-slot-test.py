#!/usr/bin/env python3
"""Exercise the repository CLI with a closed PATH and a disposable fake SDK."""

import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


SLOT = Path(__file__).resolve().parents[1] / "bin" / "emulator-slot"
IMAGE = "system-images;android-35;google_apis;x86_64"
EXTERNAL = {"hardware-123": "device", "emulator-5554": "device"}
FAKE = r'''#!/usr/bin/env python3
import json, os, signal, socket, sys, time
from pathlib import Path

root = Path(os.environ["FIXTURE"]).resolve()
sdk = Path(os.environ["ANDROID_HOME"])
tool = Path(sys.argv[0]).name
args = sys.argv[1:]

def log(*event):
    with (root / "events").open("a") as out:
        out.write(json.dumps(event) + "\n")

def serials():
    return {p.name: json.loads(p.read_text()) for p in (root / "running").iterdir()}

log(tool, *args)
if tool == "avdmanager":
    avds = Path(os.environ["ANDROID_AVD_HOME"])
    assert avds.is_relative_to(root / "pool"), avds
    assert args[:2] == ["create", "avd"] and "--force" not in args and "-f" not in args
    name = args[args.index("-n") + 1]
    package = args[args.index("-k") + 1]
    destination = Path(args[args.index("-p") + 1])
    assert destination == avds / (name + ".avd")
    assert sdk.joinpath(*package.split(";"), "system.img").is_file()
    assert sys.stdin.read() == "no\n"
    destination.mkdir()
    (destination / "config.ini").write_text("image.sysdir.1=" + package.replace(";", "/") + "/\nhw.sdCard=yes\n")
    (avds / (name + ".ini")).write_text("path=" + str(destination) + "\n")
    print("Created AVD " + name)
elif tool == "emulator":
    assert Path(os.environ["ANDROID_USER_HOME"]).resolve() == root / "home" / ".android"
    name = args[args.index("-avd") + 1]
    port = int(args[args.index("-port") + 1])
    report = args[args.index("-report-console") + 1]
    avds = Path(os.environ["ANDROID_AVD_HOME"])
    assert avds.is_relative_to(root / "pool"), avds
    destination = avds / (name + ".avd")
    assert destination.joinpath("config.ini").is_file()
    assert "-no-snapshot" in args
    serial = "emulator-" + str(port)
    visible = root / "running" / serial
    if os.getenv("FAIL_LAUNCH"):
        sys.exit(12)
    if os.getenv("COLLIDE"):
        (root / "collision").write_text(serial)
        sys.exit(13)
    listeners = []
    for number in [port, port + 1]:
        listener = socket.socket()
        listener.bind(("127.0.0.1", number))
        listener.listen()
        listeners.append(listener)
    if "-wipe-data" in args:
        (destination / "app-data").unlink(missing_ok=True)
    # Use a unique transport ID even when a new emulator reuses the same serial.
    transport = str(os.getpid())
    pending = root / ("transport-" + transport)
    pending.write_text(json.dumps({"transport": transport, "name": name}))
    pending.rename(visible)
    def stop(signum, frame):
        visible.unlink(missing_ok=True)
        log("stopped", serial, name)
        sys.exit(0)
    for sig in [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]:
        signal.signal(sig, stop)
    if os.getenv("SHARED_DAEMON") and os.fork() == 0:
        # Like netsimd, a helper in the emulator's group can serve other AVDs.
        for listener in listeners:
            listener.close()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        for _ in range(300):
            if (root / "probe-helper").exists():
                (root / "helper-alive").touch()
                break
            time.sleep(0.02)
        os._exit(0)
    if os.getenv("WITHHOLD_REPORT"):
        (root / "withheld-report").touch()
        while True:
            time.sleep(0.05)
    address, report_port, *_ = report.split(":", 2)
    assert address == "tcp"
    with socket.create_connection(("127.0.0.1", int(report_port.split(",")[0]))) as sock:
        sock.sendall(str(port + 2 if os.getenv("WRONG_CONSOLE") else port).encode())
    while True:
        time.sleep(0.05)
elif tool == "adb":
    assert Path(os.environ["ANDROID_USER_HOME"]).resolve() == root / "home" / ".android"
    active = serials()
    if args == ["devices", "-l"]:
        print("List of devices attached")
        print("hardware-123 device transport_id:1")
        print("emulator-5554 device transport_id:2")
        if (root / "collision").is_file():
            print((root / "collision").read_text() + " device transport_id:3")
        for serial, item in active.items():
            print(f"{serial} device transport_id:{item['transport']}")
        if os.getenv("DUPLICATE_SERIAL") and active:
            print(sorted(active)[-1] + " device transport_id:4")
        sys.exit(0)
    if args[0] == "-t":
        matches = [s for s, d in active.items() if d["transport"] == args[1]]
        assert len(matches) == 1, (args, active)
        serial = matches[0]
        args = args[2:]
    elif args[0] == "-s":
        serial = args[1]
        args = args[2:]
    else:
        raise AssertionError(args)
    assert serial in active, (serial, active)
    if args == ["shell", "getprop", "sys.boot_completed"]:
        if os.getenv("HOLD_BOOT"):
            (root / "booting").touch()
            while not (root / "release-boot").exists():
                time.sleep(0.03)
        if os.getenv("HANG_ADB"):
            time.sleep(30)
        if os.getenv("CHANGE_TRANSPORT"):
            item = active[serial]
            item["transport"] = "4"
            replacement = root / "replacement-transport"
            replacement.write_text(json.dumps(item))
            replacement.rename(root / "running" / serial)
        print("0" if os.getenv("NEVER_BOOT") else "1")
    elif args == ["shell", "pm", "path", "android"]:
        if not os.getenv("NO_PACKAGE_MANAGER"):
            print("package:/system/framework/framework-res.apk")
    elif args == ["shell", "am", "instrument"]:
        print("instrumented " + serial)
    else:
        raise AssertionError(args)
elif tool == "gradlew":
    assert args[0] == "connectedAndroidTest"
    serial = os.environ["ANDROID_SERIAL"]
    assert args[1] == "target=" + serial
    active = serials()
    destination = next((root / "pool").glob("slot-*/avds/" + active[serial]["name"] + ".avd"))
    data = destination / "app-data"
    sdcard = destination / "sdcard.img"
    has_sdcard = "hw.sdCard=yes" in (destination / "config.ini").read_text().splitlines()
    dirty = data.exists() or (has_sdcard and sdcard.exists())
    print(serial + (" dirty" if dirty else " clean"), flush=True)
    data.touch()
    if has_sdcard:
        sdcard.touch()
    if os.getenv("RESIST_TERM") and os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        (root / "resistant-descendant").touch()
        while not (root / "release-resistant").exists():
            time.sleep(0.03)
        os._exit(0)
    if os.getenv("HOLD_PAYLOAD"):
        (root / ("payload-" + os.environ["HOLD_PAYLOAD"])).touch()
        while not (root / ("release-" + os.environ["HOLD_PAYLOAD"])).exists():
            time.sleep(0.03)
    sys.exit(int(os.getenv("PAYLOAD_STATUS", "0")))
else:
    raise AssertionError(tool)
'''


class DeviceFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="emulator-slot-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sdk = self.root / "sdk"
        self.pool = self.root / "pool"
        self.processes = []
        for name in ("bin", "home", "tmp", "running", "inherited-avds"):
            (self.root / name).mkdir()
        (self.root / "inherited-avds" / "buildmarshal-existing.avd").mkdir()
        (self.root / "inherited-avds" / "buildmarshal-existing.avd" / "keep").touch()
        (self.root / "bin" / "python3").symlink_to(sys.executable)
        ps = next(path for path in (Path("/bin/ps"), Path("/usr/bin/ps")) if path.is_file())
        (self.root / "bin" / "ps").symlink_to(ps)
        image = self.sdk.joinpath(*IMAGE.split(";"))
        image.mkdir(parents=True)
        (image / "system.img").touch()
        for relative in ("platform-tools/adb", "emulator/emulator", "cmdline-tools/latest/bin/avdmanager"):
            executable = self.sdk / relative
            executable.parent.mkdir(parents=True)
            executable.write_text(FAKE)
            executable.chmod(0o755)
            (self.root / "bin" / executable.name).symlink_to(executable)
        gradle = self.root / "bin" / "gradlew"
        gradle.write_text(FAKE)
        gradle.chmod(0o755)
        self.env = {
            "PATH": str(self.root / "bin"),
            "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root / "tmp"),
            "FIXTURE": str(self.root),
            "ANDROID_HOME": str(self.sdk),
            "ANDROID_USER_HOME": str(self.root / "home" / ".android"),
            "ANDROID_AVD_HOME": str(self.root / "inherited-avds"),
            "ANDROID_SERIAL": "hardware-123",
            "EMULATOR_SLOT_IMAGE": IMAGE,
            "EMULATOR_SLOT_DIR": str(self.pool),
            "EMULATOR_SLOT_BOOT_TIMEOUT": "2",
            "CLAUDE_CODE_SESSION_ID": "session-a",
        }
        self.addCleanup(self.clean_processes)
        self.command = [str(SLOT)]

    def clean_processes(self):
        for marker in self.root.glob("payload-*"):
            (self.root / marker.name.replace("payload-", "release-", 1)).touch()
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            try:
                process.communicate(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=3)
        if SLOT.exists():
            command = self.command + ["--shutdown"]
            subprocess.run(command, env=self.env, cwd=self.root, timeout=8, capture_output=True)

    def run_slot(self, *args, **changes):
        return subprocess.run(self.command + list(args), env=self.env | changes,
                              cwd=self.root, text=True, capture_output=True, timeout=8)

    def begin(self, *args, **changes):
        process = subprocess.Popen(self.command + list(args), env=self.env | changes,
                                   cwd=self.root, text=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        self.processes.append(process)
        return process

    def gradle(self, **changes):
        return self.run_slot("gradlew", "connectedAndroidTest", "target={serial}", **changes)

    def begin_gradle(self, name, **changes):
        return self.begin("gradlew", "connectedAndroidTest", "target={serial}",
                          HOLD_PAYLOAD=name, **changes)

    def events(self, tool):
        log = self.root / "events"
        return [event[1:] for line in log.read_text().splitlines() if (event := json.loads(line))[0] == tool] if log.exists() else []

    def wait_for(self, marker, seconds=4):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if (self.root / marker).exists():
                return
            time.sleep(0.03)
        self.fail(f"missing {marker}; launches: {self.events('emulator')}")

    def succeeded(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()


class EmulatorSlotTest(DeviceFixture):
    def test_routes_adb_and_gradle_only_to_the_leased_serial(self):
        serial, data = self.succeeded(self.gradle()).split()
        self.assertEqual(data, "clean")
        self.assertNotIn(serial, EXTERNAL)
        self.assertEqual(self.succeeded(self.run_slot("adb", "-s", "{serial}", "shell", "am", "instrument")),
                         "instrumented " + serial)
        self.assertEqual(len(self.events("avdmanager")), 1)
        self.assertEqual(len(self.events("emulator")), 1)
        targeted = [args for args in self.events("adb") if args != ["devices", "-l"]]
        self.assertTrue(all(args[0] == "-t" or args[:2] == ["-s", serial] for args in targeted), targeted)
        self.assertTrue((self.root / "inherited-avds" / "buildmarshal-existing.avd" / "keep").is_file())

    def test_reports_missing_sdk_tool_before_any_tool_runs(self):
        (self.sdk / "platform-tools" / "adb").unlink()
        result = self.gradle()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("platform-tools/adb", result.stderr)
        self.assertFalse((self.root / "events").exists())

    def test_reports_missing_or_invalid_image_without_running_tools(self):
        (self.sdk.joinpath(*IMAGE.split(";")) / "system.img").unlink()
        for image in (IMAGE, "system-images;..;google_apis;x86_64"):
            with self.subTest(image=image):
                result = self.gradle(EMULATOR_SLOT_IMAGE=image)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("image", result.stderr)
                self.assertFalse((self.root / "events").exists())

    def test_same_session_reuses_state_and_cross_session_wipes(self):
        serial, status = self.succeeded(self.gradle()).split()
        self.assertEqual(status, "clean")
        self.assertEqual(self.succeeded(self.gradle()), serial + " dirty")
        self.assertEqual(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="session-b")).split()[1], "clean")
        self.assertEqual(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="session-b")).split()[1], "dirty")
        self.assertEqual(len(self.events("avdmanager")), 1)
        self.assertEqual(len(self.events("emulator")), 2)
        self.assertIn("-wipe-data", self.events("emulator")[1])

    def test_anonymous_sessions_wipe_and_codex_session_reuses(self):
        self.succeeded(self.gradle())
        for _ in range(2):
            self.assertTrue(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="")).endswith(" clean"))
        self.assertTrue(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="", CODEX_THREAD_ID="thread-a")).endswith(" clean"))
        self.assertTrue(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="", CODEX_THREAD_ID="thread-a")).endswith(" dirty"))

    def test_launch_failure_and_external_collision_never_send_targeted_adb(self):
        for mode in ("FAIL_LAUNCH", "COLLIDE", "WRONG_CONSOLE"):
            with self.subTest(mode=mode):
                result = self.gradle(**{mode: "1"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("exited before reporting its console port", result.stderr)
                self.assertFalse(self.events("gradlew"))
                self.assertTrue(all(args == ["devices", "-l"] for args in self.events("adb")))
        self.assertEqual(len(self.events("avdmanager")), 1)

    def test_duplicate_serial_refuses_targeted_adb(self):
        failed = self.gradle(DUPLICATE_SERIAL="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("ambiguous adb transport", failed.stderr)
        self.assertEqual(len(self.events("emulator")), 1)
        self.assertFalse(self.events("gradlew"))
        self.assertTrue(all(args == ["devices", "-l"] for args in self.events("adb")))

    def test_changed_transport_is_rejected_before_another_targeted_probe(self):
        failed = self.gradle(CHANGE_TRANSPORT="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("adb transport changed", failed.stderr)
        self.assertFalse(self.events("gradlew"))
        targeted = [args for args in self.events("adb") if args[0] == "-t"]
        self.assertEqual(len(targeted), 1, targeted)
        self.assertEqual(targeted[0][2:], ["shell", "getprop", "sys.boot_completed"])

    def test_concurrent_launch_port_wait_respects_shorter_boot_deadline(self):
        holder = self.begin_gradle("not-yet-ready", EMULATOR_SLOTS="2", WITHHOLD_REPORT="1",
                                   EMULATOR_SLOT_BOOT_TIMEOUT="6")
        self.wait_for("withheld-report")
        started = time.monotonic()
        failed = self.gradle(EMULATOR_SLOTS="2", EMULATOR_SLOT_BOOT_TIMEOUT="1")
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("boot timed out", failed.stderr)
        self.assertIsNone(holder.poll())
        self.assertEqual(len(self.events("emulator")), 1)

    def test_boot_completion_and_package_manager_are_required(self):
        for mode in ("NEVER_BOOT", "HANG_ADB", "NO_PACKAGE_MANAGER"):
            with self.subTest(mode=mode):
                failed = self.gradle(EMULATOR_SLOT_BOOT_TIMEOUT="1", **{mode: "1"})
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn("boot", failed.stderr)
                self.assertFalse(self.events("gradlew"))
                self.assertFalse(list((self.root / "running").iterdir()))
        self.assertIn(" clean", self.succeeded(self.gradle()))
        self.assertEqual(len(self.events("avdmanager")), 1)

    def test_shutdown_preserves_shared_emulator_daemon(self):
        self.succeeded(self.gradle(SHARED_DAEMON="1"))
        self.succeeded(self.run_slot("--shutdown"))
        self.assertEqual(len(self.events("stopped")), 1)
        (self.root / "probe-helper").touch()
        self.wait_for("helper-alive", seconds=2)

    def test_single_slot_waits_and_shutdown_skips_held_slot(self):
        holder = self.begin_gradle("first")
        self.wait_for("payload-first")
        queued = self.begin_gradle("next")
        time.sleep(0.2)
        self.assertIsNone(queued.poll())
        self.succeeded(self.run_slot("--shutdown"))
        self.assertFalse(self.events("stopped"))
        self.assertFalse((self.root / "payload-next").exists())
        (self.root / "release-first").touch()
        self.assertEqual(holder.wait(timeout=6), 0)
        self.wait_for("payload-next")
        (self.root / "release-next").touch()
        self.assertEqual(queued.wait(timeout=6), 0)
        self.succeeded(self.run_slot("--shutdown"))
        self.assertEqual(len(self.events("stopped")), 1)
        self.assertFalse(list((self.root / "running").iterdir()))

    def test_disappearing_affinity_record_keeps_contender_waiting_for_lease(self):
        holder = self.begin_gradle("holder")
        self.wait_for("payload-holder")
        slot = self.pool / "slot-1"
        records = {name: (slot / name).read_bytes() for name in ("avd.json", "runtime.json", "session.json")}
        serial = next((self.root / "running").iterdir())
        transport = json.loads(serial.read_text())["transport"]

        # Withdraw the record just before the contender opens it, then restore
        # it while the holder still owns the slot.
        race = """
from pathlib import Path
import runpy
import sys

read_text = Path.read_text

def read_after_withdrawal(path, *args, **kwargs):
    if path.name != "session.json":
        return read_text(path, *args, **kwargs)
    Path.read_text = read_text
    withdrawn = path.rename(path.with_suffix(".withdrawn"))
    try:
        return read_text(path, *args, **kwargs)
    finally:
        withdrawn.rename(path)

Path.read_text = read_after_withdrawal
runpy.run_path(sys.argv.pop(1), run_name="__main__")
"""
        self.command = [sys.executable, "-c", race, str(SLOT)]
        try:
            contender = self.begin_gradle("contender")
        finally:
            self.command = [str(SLOT)]

        ready, _, _ = select.select([contender.stderr], [], [], 4)
        self.assertTrue(ready, "contender never reported its lease status")
        waiting = contender.stderr.readline()
        self.assertIn("slots leased; waiting", waiting)
        self.assertIsNone(holder.poll())
        self.assertFalse((self.root / "payload-contender").exists())

        (self.root / "release-holder").touch()
        holder_output, holder_error = holder.communicate(timeout=6)
        self.assertEqual(holder.returncode, 0, holder_error)
        self.assertEqual(holder_output.strip(), f"{serial.name} clean")
        self.wait_for("payload-contender")
        (self.root / "release-contender").touch()
        contender_output, contender_error = contender.communicate(timeout=6)
        self.assertEqual(contender.returncode, 0, contender_error)
        self.assertEqual(contender_output.strip(), f"{serial.name} dirty")

        self.assertEqual({name: (slot / name).read_bytes() for name in records}, records)
        self.assertEqual(len(self.events("avdmanager")), 1)
        self.assertEqual(len(self.events("emulator")), 1)
        self.assertFalse(self.events("stopped"))
        targeted = [args[:2] for args in self.events("adb") if args != ["devices", "-l"]]
        self.assertTrue(targeted)
        self.assertEqual(set(map(tuple, targeted)), {("-t", transport)})

    def test_two_slots_lease_distinct_serials_and_shutdown_only_idle(self):
        holder = self.begin_gradle("first", EMULATOR_SLOTS="2")
        self.wait_for("payload-first")
        second = self.succeeded(self.gradle(EMULATOR_SLOTS="2", CLAUDE_CODE_SESSION_ID="session-b")).split()[0]
        first = holder.stdout.readline().split()[0]
        self.assertNotEqual(first, second)
        self.succeeded(self.run_slot("--shutdown", EMULATOR_SLOTS="2"))
        self.assertEqual([args[0] for args in self.events("stopped")], [second])
        (self.root / "release-first").touch()
        self.assertEqual(holder.wait(timeout=6), 0)
        self.succeeded(self.run_slot("--shutdown", EMULATOR_SLOTS="2"))
        self.assertEqual([args[0] for args in self.events("stopped")], [second, first])

    def test_cancellation_releases_boot_and_payload_leases(self):
        boot = self.begin("gradlew", "connectedAndroidTest", "target={serial}", NEVER_BOOT="1")
        end = time.monotonic() + 4
        while not any(args[:1] == ["-t"] for args in self.events("adb")):
            self.assertLess(time.monotonic(), end, "boot never reached the fake adb")
            time.sleep(0.03)
        boot.send_signal(signal.SIGTERM)
        self.assertEqual(boot.wait(timeout=6), 143)
        self.assertFalse(self.events("gradlew"))
        self.assertFalse(list((self.root / "running").iterdir()))
        payload = self.begin_gradle("cancel")
        self.wait_for("payload-cancel")
        payload.send_signal(signal.SIGTERM)
        _, stderr = payload.communicate(timeout=6)
        self.assertEqual(payload.returncode, 143, stderr)
        self.assertTrue(self.succeeded(self.gradle()).endswith(" dirty"))
        self.assertEqual(len(self.events("avdmanager")), 1)

    def test_wrapper_crash_during_boot_never_runs_the_payload(self):
        boot = self.begin("gradlew", "connectedAndroidTest", "target={serial}",
                          WITHHOLD_REPORT="1", EMULATOR_SLOT_BOOT_TIMEOUT="6")
        self.wait_for("withheld-report")
        boot.kill()
        self.assertEqual(boot.wait(timeout=6), -signal.SIGKILL)
        self.assertTrue(self.succeeded(self.gradle()).endswith(" clean"))
        self.assertEqual(len(self.events("gradlew")), 1)
        self.assertEqual(len(self.events("avdmanager")), 1)

    def test_wrapper_crash_keeps_running_payload_leased_then_recovers(self):
        crashed = self.begin_gradle("crash")
        self.wait_for("payload-crash")
        crashed.kill()
        self.assertEqual(crashed.wait(timeout=6), -signal.SIGKILL)
        next_run = self.begin_gradle("after-crash", CLAUDE_CODE_SESSION_ID="session-b")
        time.sleep(0.2)
        self.assertIsNone(next_run.poll())
        self.assertFalse((self.root / "payload-after-crash").exists())
        self.succeeded(self.run_slot("--shutdown"))
        self.assertFalse(self.events("stopped"))
        (self.root / "release-crash").touch()
        self.wait_for("payload-after-crash")
        (self.root / "release-after-crash").touch()
        stdout, stderr = next_run.communicate(timeout=6)
        self.assertEqual(next_run.returncode, 0, stderr)
        self.assertTrue(stdout.endswith(" clean\n"), stdout)

    def test_warm_lease_refuses_changed_supervisor_console_identity(self):
        self.succeeded(self.gradle())
        runtime = self.pool / "slot-1" / "runtime.json"
        original = runtime.read_text()
        prior_adb = len(self.events("adb"))
        try:
            record = json.loads(original)
            record["port"] = 5554
            runtime.write_text(json.dumps(record))
            failed = self.gradle(EMULATOR_SLOT_BOOT_TIMEOUT="1")
            self.assertNotEqual(failed.returncode, 0)
            targeted = self.events("adb")[prior_adb:]
            self.assertTrue(all(args == ["devices", "-l"] for args in targeted), targeted)
            self.assertIn("supervisor identity", failed.stderr)
            self.assertEqual(len(self.events("gradlew")), 1)
        finally:
            runtime.write_text(original)

    def test_warm_lease_refuses_changed_transport_before_targeted_adb(self):
        serial = self.succeeded(self.gradle()).split()[0]
        visible = self.root / "running" / serial
        record = json.loads(visible.read_text())
        record["transport"] = "44"
        visible.write_text(json.dumps(record))
        prior_adb = len(self.events("adb"))
        failed = self.gradle()
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("adb transport changed", failed.stderr)
        self.assertTrue(all(args == ["devices", "-l"] for args in self.events("adb")[prior_adb:]))
        self.assertEqual(len(self.events("gradlew")), 1)

    def test_supervisor_authentication_failure_never_relaunches_or_wipes_avd(self):
        serial = self.succeeded(self.gradle()).split()[0]
        runtime = self.pool / "slot-1" / "runtime.json"
        original = runtime.read_text()
        wrong_token = dict(json.loads(original), token="0" * 32)
        for record, diagnostic in ((wrong_token, "supervisor identity"), ({}, "unresolved emulator ownership")):
            with self.subTest(diagnostic=diagnostic):
                runtime.write_text(json.dumps(record))
                try:
                    failed = self.gradle(CLAUDE_CODE_SESSION_ID="session-b")
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertIn(diagnostic, failed.stderr)
                    self.assertNotEqual(self.run_slot("--shutdown").returncode, 0)
                    self.assertEqual(len(self.events("emulator")), 1)
                    self.assertEqual(len(self.events("gradlew")), 1)
                    self.assertEqual([entry.name for entry in (self.root / "running").iterdir()], [serial])
                    self.assertFalse(self.events("stopped"))
                finally:
                    # If the assertion fails, stop any second fake with its own record first.
                    if len(list((self.root / "running").iterdir())) > 1:
                        self.run_slot("--shutdown")
                    runtime.write_text(original)
        self.succeeded(self.run_slot("--shutdown"))
        self.assertFalse(list((self.root / "running").iterdir()))

    def test_owned_avd_rejects_drift_in_image_sd_card_or_ini_path(self):
        self.succeeded(self.gradle())
        self.succeeded(self.run_slot("--shutdown"))
        avds = self.pool / "slot-1" / "avds"
        config = next(avds.glob("*.avd/config.ini"))
        ini = next(avds.glob("*.ini"))
        original_config = config.read_text()
        original_ini = ini.read_text()
        drift = [
            (config, original_config.replace("android-35", "android-36"), "image"),
            (config, original_config.replace("hw.sdCard=no", "hw.sdCard=yes"), "removable SD"),
            (ini, original_ini + f"path={self.root / 'inherited-avds'}\n", "path"),
        ]
        for file, contents, diagnostic in drift:
            with self.subTest(diagnostic=diagnostic):
                file.write_text(contents)
                prior_calls = len(self.events("emulator"))
                try:
                    failed = self.gradle(CLAUDE_CODE_SESSION_ID="session-b")
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertIn(diagnostic, failed.stderr)
                    self.assertEqual(len(self.events("emulator")), prior_calls)
                finally:
                    self.succeeded(self.run_slot("--shutdown"))
                    config.write_text(original_config)
                    ini.write_text(original_ini)
        self.assertTrue(self.succeeded(self.gradle(CLAUDE_CODE_SESSION_ID="session-b")).endswith(" clean"))

    def test_cancellation_escalates_to_term_resistant_payload_descendant(self):
        holder = self.begin_gradle("leader", RESIST_TERM="1")
        self.wait_for("payload-leader")
        self.wait_for("resistant-descendant")
        queued = self.begin_gradle("queued")
        try:
            time.sleep(0.2)
            self.assertFalse((self.root / "payload-queued").exists())
            holder.send_signal(signal.SIGTERM)
            self.assertEqual(holder.wait(timeout=6), 143)
            # Its inherited pipe remains open while the resistant helper is alive.
            holder.communicate(timeout=1)
            self.wait_for("payload-queued")
            (self.root / "release-queued").touch()
            self.assertEqual(queued.wait(timeout=6), 0)
            self.succeeded(self.run_slot("--shutdown"))
            self.assertEqual(len(self.events("stopped")), 1)
        finally:
            (self.root / "release-resistant").touch()
            (self.root / "release-queued").touch()

    def test_preserves_payload_exit_status_without_repeating_the_command(self):
        result = self.gradle(PAYLOAD_STATUS="75")
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(len(self.events("gradlew")), 1)

    def test_stale_guard_never_adopts_an_external_emulator_with_reused_serial(self):
        serial = self.succeeded(self.gradle()).split()[0]
        self.succeeded(self.run_slot("--shutdown"))
        (self.root / "collision").write_text(serial)
        result = self.succeeded(self.gradle()).split()[0]
        self.assertNotEqual(result, serial)
        self.assertEqual(len(self.events("avdmanager")), 1)
        self.assertTrue(all(args[:2] != ["-s", serial] for args in self.events("adb")))


@unittest.skipUnless(sys.platform == "darwin", "sim-slot requires macOS lockf")
class ContentionTest(DeviceFixture):
    def setUp(self):
        super().setUp()
        tools = self.root / "bin"
        for name in "awk bash cat date find lockf mkdir mktemp mv readlink rm rmdir sed seq sh sleep stat touch true".split():
            (tools / name).symlink_to(shutil.which(name, path=os.defpath))
        # Install core and opt in to both device wrappers, without a host SDK on PATH.
        source = SLOT.parents[1]
        subprocess.run([sys.executable, source / "install.py", "--prefix", self.root,
                        "--version", (source / "VERSION").read_text().strip()],
                       check=True, env=self.env, stdout=subprocess.DEVNULL)
        for name in ("sim-slot", "emulator-slot"):
            shutil.copy2(source / "bin" / name, tools / name)
        self.command = ["emulator-slot"]
        self.env.update(SIM_SLOTS="1", SIM_SLOT_DIR=str(self.root / "ios"), EMULATOR_SLOTS="1",
                        BUILD_SLOT_DIR=str(self.root / "build"), BUILD_SLOT_POLL="0.05", BUILD_SLOT_GRACE="1")
        (self.root / "build.limit").write_text("1\n")
        for repo in ("a", "b"):
            (self.root / repo / ".git").mkdir(parents=True)
        ios = self.root / "ios"
        ios.mkdir()
        (ios / "1.udid").write_text("11111111-1111-1111-1111-111111111111\n")
        (ios / "1.owner").write_text("session-a\n")
        xcrun = tools / "xcrun"
        xcrun.write_text("""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["FIXTURE"])
with (root / "ios-events").open("a") as out:
    print(sys.argv[1:], file=out)
udid = (root / "ios/1.udid").read_text().strip()
assert sys.argv[1] == "simctl"
if sys.argv[2:] == ["list", "devices", "-j"]:
    print(json.dumps({"devices": {"runtime": [{"udid": udid, "isAvailable": True}]}}))
elif sys.argv[2:] == ["list", "runtimes", "-j"]:
    print(json.dumps({"runtimes": [{"platform": "iOS", "version": "27", "isAvailable": True,
          "identifier": "runtime", "supportedDeviceTypes": [{"productFamily": "iPhone", "identifier": "phone"}]}]}))
else:
    assert sys.argv[2:] == ["bootstatus", udid, "-b"]
    if os.getenv("HOLD_BOOT"):
        (root / "booting").touch()
        while not (root / "release-boot").exists():
            time.sleep(0.03)
""")
        xcrun.chmod(0o755)
        self.addCleanup((self.root / "release-ios").touch)
        self.addCleanup((self.root / "release-boot").touch)

    def start(self, repo, *command, **changes):
        job = subprocess.Popen(command, cwd=self.root / repo, env=self.env | changes,
                               text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.processes.append(job)
        return job

    def status(self, *args):
        result = subprocess.run(["buildmarshal", "status", *args], env=self.env, cwd=self.root / "a",
                                capture_output=True, text=True, timeout=4)
        self.assertNotIn("private-argument", result.stdout)
        return self.succeeded(result)

    def snapshot(self):
        return json.loads(self.status("--json"))

    def wait_status(self, predicate):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            snapshot = self.snapshot()
            if predicate(snapshot):
                return snapshot
            time.sleep(0.03)
        self.fail(f"unexpected status {snapshot}")

    def finish(self, job, code=0):
        _, error = job.communicate(timeout=6)
        self.assertEqual(job.returncode, code, error)

    def test_device_first_and_nested_device_requests_fail_before_queueing(self):
        for outer, inner in (("sim-slot", "build-slot"), ("emulator-slot", "build-slot"),
                             ("sim-slot", "emulator-slot"), ("emulator-slot", "sim-slot")):
            with self.subTest(outer=outer, inner=inner):
                job = self.start("a", outer, inner, "touch", "ran")
                self.finish(job, 64)
                self.assertFalse((self.root / "a/ran").exists())

    def test_two_repos_share_build_and_independent_device_queues(self):
        self.assertFalse(self.snapshot().get("devices"))
        self.assertFalse((self.root / "ios-events").exists())
        self.assertFalse((self.root / "events").exists())
        ios = self.start("a", "sim-slot", "sh", "-c",
                         'touch "$FIXTURE/payload-ios"; while [ ! -e "$FIXTURE/release-ios" ]; do sleep 0.1; done',
                         "private-argument", HOLD_BOOT="1")
        self.wait_for("booting")
        self.assertEqual(self.snapshot()["devices"][0]["phase"], "boot")
        (self.root / "release-boot").touch()
        self.wait_for("payload-ios")
        android = self.start("b", "emulator-slot", "gradlew", "connectedAndroidTest",
                             "target={serial}", HOLD_PAYLOAD="android")
        self.wait_for("payload-android")
        compile_job = self.start("b", "build-slot", "sh", "-c", 'touch "$FIXTURE/payload-build"; exec sleep 15')
        self.wait_for("payload-build")
        web = self.start("a", "build-slot", "touch", "private-argument")
        waiting = [self.start(repo, device, "touch", "private-argument")
                   for repo, device in (("a", "emulator-slot"), ("b", "sim-slot"))]
        before = [(self.root / log).read_bytes() for log in ("ios-events", "events")]
        live = self.wait_status(lambda s: s["waiters"] and len(s.get("devices", [])) == 4)
        self.assertEqual([row["pid"] for row in live["holders"]], [compile_job.pid])
        self.assertEqual([row["pid"] for row in live["waiters"]], [web.pid])
        self.assertEqual({(d["platform"], d["phase"], d["slot"], d["pid"]) for d in live["devices"]},
                         {("ios", "test", 1, ios.pid), ("android", "test", 1, android.pid),
                          ("android", "queue", None, waiting[0].pid), ("ios", "queue", None, waiting[1].pid)})
        human = self.status()
        for d in live["devices"]:
            self.assertIn(f'pid {d["pid"]}', human)
            for phase in ("queue", "boot", "test"):
                self.assertGreaterEqual(d[phase + "_seconds"], 0)
        self.assertEqual(before, [(self.root / log).read_bytes() for log in ("ios-events", "events")])
        for job in waiting:
            job.terminate()
            self.assertNotEqual(job.wait(timeout=3), 0)
        self.assertFalse(list(self.root.glob("*/private-argument")))
        compile_job.terminate()
        self.finish(compile_job, 143)
        self.finish(web)
        self.assertTrue((self.root / "a/private-argument").exists())
        (self.root / "release-ios").touch()
        (self.root / "release-android").touch()
        self.finish(ios)
        self.finish(android)
        self.assertFalse(self.snapshot().get("devices"))

    def held_device(self, device, **changes):
        return self.start("a", device, "sh", "-c",
                          'touch "$FIXTURE/payload-$1"; while [ ! -e "$FIXTURE/release-$1" ]; do sleep 0.1; done',
                          "private-argument", device, **changes)

    def test_status_survives_phase_change(self):
        for device, pool in (("sim-slot", self.root / "ios"), ("emulator-slot", self.pool)):
            with self.subTest(device=device):
                for marker in ("booting", "release-boot"):
                    (self.root / marker).unlink(missing_ok=True)
                job = self.held_device(device, HOLD_BOOT="1")
                self.wait_for("booting")
                self.assertEqual(self.snapshot()["devices"][0]["phase"], "boot")
                record = pool / f"activity.{job.pid}"
                # A reader that opened the boot snapshot must still see it intact after publication.
                boot = record.read_text()
                with record.open() as reader:
                    (self.root / "release-boot").touch()
                    self.wait_for("payload-" + device)
                    self.assertEqual(self.snapshot()["devices"][0]["phase"], "test")
                    observed = reader.read()
                (self.root / ("release-" + device)).touch()
                self.finish(job)
                self.assertEqual(observed, boot)

    def test_status_survives_wrapper_loss(self):
        for device, platform, pool in (("sim-slot", "ios", self.root / "ios"),
                                       ("emulator-slot", "android", self.pool)):
            with self.subTest(device=device):
                job = self.held_device(device)
                self.wait_for("payload-" + device)
                job.kill()
                self.assertEqual(job.wait(timeout=3), -signal.SIGKILL)
                log = self.root / ("ios-events" if platform == "ios" else "events")
                before = log.read_bytes()
                rows = self.snapshot().get("devices", [])
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual((row["platform"], row["slot"], row["phase"]), (platform, 1, "test"))
                self.assertNotEqual(row["pid"], job.pid)
                os.kill(row["pid"], 0)
                self.assertIn(f'pid {row["pid"]}', self.status())
                self.assertEqual(log.read_bytes(), before)
                (self.root / ("release-" + device)).touch()
                self.finish(job, -signal.SIGKILL)
                self.wait_status(lambda s: not s.get("devices"))
                self.assertFalse(list(pool.glob("activity.*")))
                self.finish(self.start("a", device, "sh", "-c", "exit 75"), 75)

    def test_orphaned_ios_lease_survives_group_term_until_payload_exit(self):
        job = subprocess.Popen(["sim-slot", "sh", "-c", """
            trap 'touch "$FIXTURE/terminating"' TERM
            touch "$FIXTURE/payload-ios"
            while [ ! -e "$FIXTURE/release-ios" ]; do sleep 0.1; done
        """], cwd=self.root, env=self.env, start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.processes.append(job)
        self.wait_for("payload-ios")
        job.kill()
        self.assertEqual(job.wait(timeout=3), -signal.SIGKILL)
        os.killpg(job.pid, signal.SIGTERM)
        self.wait_for("terminating")
        self.assertEqual([d["phase"] for d in self.snapshot().get("devices", [])], ["test"])
        probe = ["lockf", "-s", "-k", "-t", "0", str(self.root / "ios/1.lock"), "true"]
        self.finish(self.start("b", *probe), 75)
        (self.root / "release-ios").touch()
        self.finish(job, -signal.SIGKILL)
        self.finish(self.start("b", *probe))
        self.assertFalse(self.snapshot().get("devices"))
        self.assertFalse(list((self.root / "ios").glob("activity.*")))

    def test_cancelling_combined_jobs_releases_both_leases(self):
        for device in ("sim-slot", "emulator-slot"):
            with self.subTest(device=device):
                job = self.start("a", "build-slot", device, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", device)
                self.wait_for("a/" + device)
                next_job = self.start("b", "build-slot", device, "touch", device)
                live = self.wait_status(lambda s: s["waiters"])
                self.assertEqual(len(live.get("devices", [])), 1)
                job.terminate()
                self.finish(job, 143)
                self.finish(next_job)
                self.assertTrue((self.root / "b" / device).exists())
                self.assertFalse(self.snapshot().get("devices"))


if __name__ == "__main__":
    unittest.main()
