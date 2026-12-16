#!/usr/bin/env python3
"""Exercise build-slot through independent checkouts and ordinary commands."""

import errno
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "build-slot"
MARSHAL = SCRIPT.with_name("buildmarshal")
PYTHON = sys.executable


class BuildCapacityTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.projects = [self.root / name for name in ("web project", "native project")]
        for project in self.projects:
            project.mkdir()
            subprocess.run(["git", "init", "-q", project], check=True)
        self.pool = self.root / "shared"
        self.env = {
            "PATH": os.defpath,
            "HOME": str(self.root),
            "TMPDIR": str(self.root),
            "BUILD_SLOT_DIR": str(self.pool),
            "BUILD_SLOT_POLL": "0.05",
            "BUILD_SLOT_TIMEOUT": "8",
            "BUILD_SLOT_GRACE": "1",
        }

    def start(self, project, *args, **overrides):
        process = subprocess.Popen(
            [SCRIPT, *args], cwd=self.projects[project], env=self.env | overrides,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop, process)
        return process

    def run_slot(self, *args, cwd=None, input=None, **overrides):
        return subprocess.run(
            [SCRIPT, *args], cwd=cwd or self.projects[0], env=self.env | overrides,
            input=input, capture_output=True, text=True, timeout=5,
        )

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=10)
        process.stdout.close()
        process.stderr.close()

    def peak(self, limit):
        Path(f"{self.pool}.limit").write_text(f"{limit}\n")
        settings = self.projects[0] / ".buildmarshal"
        settings.mkdir(exist_ok=True)
        (settings / "slots").write_text("9\n")
        # Record transitions under a shared lock instead of comparing clocks across processes.
        events = self.root / "events"
        payload = """
import fcntl, os, sys, time

def record(change):
    with open(sys.argv[1], "a") as out:
        fcntl.flock(out, fcntl.LOCK_EX)
        print(change, file=out)

record(1)
time.sleep(0.45)
record(-1)
print(os.getcwd())
"""
        jobs = [self.start(index % 2, PYTHON, "-c", payload, events, BUILD_SLOTS="10")
                for index in range(6)]
        for index, job in enumerate(jobs):
            out, err = job.communicate(timeout=12)
            self.assertEqual(job.returncode, 0, err)
            self.assertEqual(Path(out.strip()).resolve(), self.projects[index % 2].resolve())
        changes = [int(line) for line in events.read_text().splitlines()]
        self.assertEqual(len(changes), 2 * len(jobs))
        active = peak = 0
        for change in changes:
            active += change
            peak = max(active, peak)
        self.assertEqual(active, 0)
        return peak

    def test_two_projects_share_one_slot(self):
        self.assertEqual(self.peak(1), 1)

    def test_two_projects_share_two_slots(self):
        self.assertEqual(self.peak(2), 2)

    def wait_for_file(self, path):
        deadline = time.monotonic() + 4
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(path.exists(), f"did not see {path.name}")

    def test_limit_precedence_is_visible_from_a_subdirectory(self):
        Path(f"{self.pool}.limit").write_text("4\n")
        settings = self.projects[0] / ".buildmarshal"
        settings.mkdir()
        (settings / "slots").write_text("2\n")
        subdir = self.projects[0] / "src"
        subdir.mkdir()
        for requested, effective in [("8", 2), ("1", 1)]:
            with self.subTest(requested=requested):
                result = self.run_slot("--status", cwd=subdir, BUILD_SLOTS=requested)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"0/4 slots active (effective limit {effective})", result.stdout)
        result = self.run_slot("--status", cwd=self.projects[1])
        self.assertIn("0/4 slots active (effective limit 4)", result.stdout)

    def status(self, *args, **overrides):
        result = subprocess.run(
            [MARSHAL, "status", *args], cwd=self.projects[0], env=self.env | overrides,
            capture_output=True, text=True, timeout=3,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def wait_for_status(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            snapshot = json.loads(self.status("--json"))
            if predicate(snapshot):
                return snapshot
            time.sleep(0.03)
        self.fail(f"unexpected final status: {snapshot}")

    def test_status_reports_an_empty_pool_without_creating_it(self):
        human = self.status(BUILD_SLOTS="2")
        self.assertIn("0/3 slots active (effective limit 2)", human)
        self.assertIn("0 waiting", human)
        self.assertEqual(json.loads(self.status("--json", BUILD_SLOTS="2")), {
            "capacity": 3, "effective_limit": 2, "holders": [], "waiters": [],
        })
        self.assertFalse(self.pool.exists())

    def test_status_reports_and_redacts_holders_and_waiters(self):
        self.env["BUILD_SLOT_DIR"] = str(self.root / "private-pool-value")
        Path(self.env["BUILD_SLOT_DIR"] + ".limit").write_text("1\n")
        ready = self.root / "status-holder"
        mark = self.root / "queued-command-ran"
        holder = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", ready,
                            "holder-argument-secret", TOKEN="environment-secret")
        self.wait_for_file(ready)
        waiter = self.start(1, "touch", mark, "waiter-argument-secret", TOKEN="environment-secret")
        snapshot = self.wait_for_status(lambda value: bool(value["waiters"]))
        self.assertEqual(snapshot["capacity"], 1)
        self.assertEqual(snapshot["effective_limit"], 1)
        self.assertEqual(snapshot["holders"][0]["pid"], holder.pid)
        self.assertEqual(snapshot["holders"][0]["slot"], 1)
        self.assertGreaterEqual(snapshot["holders"][0]["elapsed_seconds"], 0)
        self.assertEqual(snapshot["waiters"][0]["pid"], waiter.pid)
        self.assertGreaterEqual(snapshot["waiters"][0]["elapsed_seconds"], 0)
        human = self.status()
        self.assertIn("1/1 slots active", human)
        self.assertIn("1 waiting", human)
        self.assertIn(f"pid {holder.pid}", human)
        self.assertIn(f"pid {waiter.pid}", human)
        old_status = self.run_slot("--status")
        self.assertEqual(old_status.returncode, 0, old_status.stderr)
        for output in (human, json.dumps(snapshot), old_status.stdout):
            for value in ("holder-argument-secret", "waiter-argument-secret",
                          "environment-secret", "private-pool-value"):
                self.assertNotIn(value, output)
        self.assertFalse(mark.exists())

        waiter.send_signal(signal.SIGINT)
        _, err = waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 130)
        self.assertNotIn("holder-argument-secret", err)
        self.assertEqual(json.loads(self.status("--json"))["waiters"], [])
        self.assertFalse(mark.exists())
        holder.terminate()
        holder.communicate(timeout=3)
        self.assertEqual(json.loads(self.status("--json"))["holders"], [])

    def test_stale_stop_marker_cannot_cancel_the_next_holder(self):
        old_ready = self.root / "old-holder"
        old = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", old_ready)
        self.wait_for_file(old_ready)
        lease = self.pool / "1"
        old_token = (lease / "token").read_text().strip()
        old.terminate()
        old.communicate(timeout=3)

        ready, release = self.root / "current-holder", self.root / "release-current"
        payload = 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.05; done'
        current = self.start(1, "sh", "-c", payload, "sh", ready, release,
                             BUILD_SLOT_GRACE="0")
        self.wait_for_file(ready)
        # Simulate the predecessor's late watchdog write after this slot was reused.
        (lease / "stop").touch()
        (lease / f"stop.{old_token}").touch()
        holders = json.loads(self.status("--json"))["holders"]
        self.assertEqual([(row["pid"], row["stopping"]) for row in holders],
                         [(current.pid, False)])
        release.touch()
        _, err = current.communicate(timeout=3)
        self.assertEqual(current.returncode, 0, err)

    def test_status_shows_timeout_during_grace_then_clears_the_holder(self):
        ready = self.root / "status-timed-holder"
        command = 'trap "" TERM; touch "$1"; exec sleep 15'
        holder = self.start(0, "sh", "-c", command, "sh", ready,
                            BUILD_SLOT_TIMEOUT="2", BUILD_SLOT_GRACE="2")
        self.wait_for_file(ready)
        snapshot = self.wait_for_status(lambda value: any(
            row["stopping"] for row in value["holders"]
        ))
        row = snapshot["holders"][0]
        self.assertEqual(row["pid"], holder.pid)
        self.assertEqual(row["timeout_seconds"], 2)
        self.assertIn("stopping", self.status())
        _, err = holder.communicate(timeout=4)
        self.assertEqual(holder.returncode, 137)
        self.assertIn("time limit", err)
        self.assertEqual(json.loads(self.status("--json"))["holders"], [])

    def test_bad_limits_are_rejected_before_launch(self):
        for value in ("0", "-1", "", "2.5", "08", "a", "99999999999"):
            with self.subTest(value=value):
                result = self.run_slot("echo", "ran", BUILD_SLOTS=value)
                self.assertEqual(result.returncode, 64)
                self.assertIn("BUILD_SLOTS", result.stderr)
                self.assertEqual(result.stdout, "")
        host = Path(f"{self.pool}.limit")
        host.write_text("invalid\n")
        result = self.run_slot("true")
        self.assertEqual(result.returncode, 64)
        self.assertIn(str(host), result.stderr)
        host.unlink()
        settings = self.projects[0] / ".buildmarshal"
        settings.mkdir()
        (settings / "slots").write_text("0\n")
        result = self.run_slot("true")
        self.assertEqual(result.returncode, 64)
        self.assertIn(".buildmarshal/slots", result.stderr)

    def test_nested_command_reuses_the_existing_slot(self):
        result = self.run_slot(SCRIPT, "printf", "%s", "inner command", BUILD_SLOTS="1",
                               BUILD_SLOT_TIMEOUT="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "inner command")

    def test_arguments_input_stdout_stderr_cwd_and_exit_status(self):
        result = self.run_slot(
            PYTHON, "-c",
            "import json, os, sys; print(json.dumps([os.getcwd(), sys.argv[1:], "
            "sys.stdin.read()])); print('stderr', file=sys.stderr); sys.exit(7)",
            "with spaces", "", "*", "--option", input="payload\n",
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stderr, "stderr\n")
        cwd, args, stdin = json.loads(result.stdout)
        self.assertEqual(Path(cwd).resolve(), self.projects[0].resolve())
        self.assertEqual(args, ["with spaces", "", "*", "--option"])
        self.assertEqual(stdin, "payload\n")

    def test_interrupted_waiter_never_runs_its_payload(self):
        ready = self.root / "ready"
        holder = self.start(0, "sh", "-c", 'touch "$1"; sleep 4', "sh", ready,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        mark = self.root / "waiter-ran"
        waiter = self.start(1, "touch", mark, BUILD_SLOTS="1")
        readable, _, _ = select.select([waiter.stderr], [], [], 3)
        self.assertTrue(readable)
        self.assertIn("busy", waiter.stderr.readline())
        waiter.send_signal(signal.SIGINT)
        waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 130)
        self.assertFalse(mark.exists())
        self.assertIsNone(holder.poll())

    def test_queued_holder_pid_read_does_not_take_mutex(self):
        ready = self.root / "ready"
        holder = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", ready,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        pid = self.pool / "1/pid"
        token = (self.pool / "1/token").read_text()
        mark = self.root / "waiter-ran"
        waiter = self.start(1, "touch", mark, BUILD_SLOTS="1")
        deadline = time.monotonic() + 3
        report = b""
        while report.count(b"\n") < 2:
            remaining = deadline - time.monotonic()
            self.assertGreater(remaining, 0, "missing waiter report")
            readable, _, _ = select.select([waiter.stderr], [], [], remaining)
            self.assertTrue(readable, f"missing waiter report: {report!r}")
            chunk = os.read(waiter.stderr.fileno(), 4096)
            self.assertTrue(chunk, f"incomplete waiter report: {report!r}")
            report += chunk
        self.assertIn(b"busy", report)
        self.assertIn(f"pid {holder.pid}".encode(), report)
        # A wrapper holds its slot even before its child PID is registered.
        (self.pool / "1/child").unlink()
        # Stall the next PID read until SIGINT, then restore the live holder's file.
        fifo = self.root / "pid"
        os.mkfifo(fifo)
        fifo.replace(pid)
        deadline = time.monotonic() + 3
        while True:
            try:
                writer = os.open(pid, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as err:
                if err.errno != errno.ENXIO or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        with os.fdopen(writer, "w"):
            self.assertFalse((self.pool / "mutex").exists())
            pid.unlink()
            pid.write_text(f"{holder.pid}\n")
            waiter.send_signal(signal.SIGINT)
        _, err = waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 130, err)
        self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())
        self.assertFalse((self.pool / "mutex").exists())
        self.assertFalse(mark.exists())
        self.assertIsNone(holder.poll())
        self.assertEqual((self.pool / "1/token").read_text(), token)
        following = self.start(1, "true", BUILD_SLOTS="1")
        self.wait_for_file(self.pool / f"waiter.{following.pid}")
        holder.terminate()
        holder.communicate(timeout=3)
        following.communicate(timeout=3)
        self.assertEqual(following.returncode, 0)

    def test_interrupt_during_waiter_mutex_release(self):
        live = self.pool / "1"
        live.mkdir(parents=True)
        (live / "pid").write_text(f"{os.getpid()}\n")
        (live / "token").write_text("live")
        mark = self.root / "waiter-ran"
        release = self.root / "rmdir"
        release.write_text('''#!/bin/sh
if [ "$PHASE" = fallback ] && [ ! -e "$HOME/first" ]; then
    # Make the second lease stale to force a locked recheck on the next poll.
    touch "$HOME/first"
    rm "$BUILD_SLOT_DIR/2/pid" || exit 1
    exec /bin/rmdir "$@"
fi
# Simulate Ctrl-C reaching both the wrapper and its pending rmdir.
kill -INT "$PPID" "$$"
sleep 0.1
if [ "$PHASE" = fallback ] && [ "$BUILD_SLOTS" = 1 ]; then
    [ -f "$BUILD_SLOT_DIR/waiter.$PPID" ] || exit 1
fi
if [ "$RESULT" != 0 ]; then exit "$RESULT"; fi
exec /bin/rmdir "$@"
''')
        release.chmod(0o755)
        for phase in ("initial", "fallback"):
            for slots in (1, 2):
                for result in (0, 73, 255):
                    with self.subTest(phase=phase, slots=slots, result=result):
                        other = self.pool / "2"
                        if phase == "fallback":
                            other.mkdir()
                            (other / "pid").write_text(f"{os.getpid()}\n")
                        waiter = self.start(1, "touch", mark, BUILD_SLOTS=str(slots),
                                            PHASE=phase, RESULT=str(result),
                                            PATH=f"{self.root}:{os.defpath}")
                        _, err = waiter.communicate(timeout=3)
                        if phase == "fallback":
                            (self.root / "first").unlink()
                        mutex = self.pool / "mutex"
                        pending = mutex.exists()
                        if pending:
                            mutex.rmdir()
                        self.assertEqual(waiter.returncode, result or 130, err)
                        self.assertEqual(pending, result != 0)
                        self.assertFalse(other.exists())
                        self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())
                        self.assertFalse(mark.exists())
                        self.assertEqual((live / "token").read_text(), "live")
                        following = self.run_slot("echo", "next", BUILD_SLOTS="2")
                        self.assertEqual(following.returncode, 0, following.stderr)
                        self.assertEqual(following.stdout, "next\n")

    def test_waiter_interrupted_before_poll_exits_promptly(self):
        ready = self.root / "ready"
        holder = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", ready,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        # Deliver SIGINT at the first release, before Bash waits for its poll timer.
        release = self.root / "rmdir"
        release.write_text('''#!/bin/sh
/bin/rmdir "$@" || exit 1
kill -INT "$PPID"
''')
        release.chmod(0o755)
        mark = self.root / "waiter-ran"
        waiter = self.start(1, "touch", mark, BUILD_SLOTS="1", BUILD_SLOT_POLL="5",
                            PATH=f"{self.root}:{os.defpath}")
        waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 130)
        self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())
        self.assertFalse(mark.exists())
        self.assertIsNone(holder.poll())
        self.assertEqual((self.pool / "1/pid").read_text().strip(), str(holder.pid))

    def test_waiter_interrupted_just_before_wait(self):
        ready = self.root / "ready"
        holder = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", ready,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        token = (self.pool / "1/token").read_text()
        # Trigger the trap after launching the timer but before the builtin can be interrupted.
        hook = self.root / "signal.bash"
        hook.write_text('''
wait() {
  if [[ -f "$BUILD_SLOT_DIR/waiter.$$" && ! -f "$HOME/timer" ]]; then
    echo "$!" > "$HOME/timer"
    builtin kill -INT "$$"
  fi
  builtin wait "$@"
}
''')
        mark = self.root / "waiter-ran"
        polls = ["5", "0.1m"]
        if sys.platform.startswith("linux"):
            polls.append("inf")
        for poll in polls:
            with self.subTest(poll=poll):
                waiter = self.start(1, "touch", mark, BUILD_SLOTS="1", BUILD_SLOT_POLL=poll,
                                    BASH_ENV=str(hook))
                timer = self.root / "timer"
                self.wait_for_file(timer)
                _, err = waiter.communicate(timeout=2)
                self.assertEqual(waiter.returncode, 130, err)
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(timer.read_text()), 0)
                timer.unlink()
                self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())
                self.assertFalse((self.pool / "mutex").exists())
                self.assertFalse(mark.exists())
                self.assertIsNone(holder.poll())
                self.assertEqual((self.pool / "1/token").read_text(), token)

    def test_queued_poll_duration(self):
        # Release the fake holder during the first sleep. The wrapper must finish
        # the configured interval before checking the pool again.
        hook = self.root / "poll.bash"
        hook.write_text('''
sleep() {
  if [[ -f "$BUILD_SLOT_DIR/waiter.$$" ]]; then
    echo "$1" >> "$HOME/delays"
    rm -f "$BUILD_SLOT_DIR/1/pid"
  else
    command sleep "$@"
  fi
}
''')
        delays = self.root / "delays"
        for poll, expected in (("5", 5), ("+1.25", 1.25), (" 0.02m", 1.2), ("0x1p-2", 0.25),
                               ("0x0.d", 0.8125)):
            with self.subTest(poll=poll):
                (self.pool / "1").mkdir(parents=True, exist_ok=True)
                (self.pool / "1/pid").write_text(f"{os.getpid()}\n")
                delays.write_text("")
                result = self.run_slot("true", BUILD_SLOTS="1", BUILD_SLOT_POLL=poll,
                                       BASH_ENV=str(hook))
                self.assertEqual(result.returncode, 0, result.stderr)
                intervals = [float(value) for value in delays.read_text().splitlines()]
                self.assertAlmostEqual(sum(intervals), expected)
                self.assertLessEqual(len(intervals), 5)

    def test_invalid_queued_poll(self):
        (self.pool / "1").mkdir(parents=True)
        (self.pool / "1/pid").write_text(f"{os.getpid()}\n")
        for poll in ("invalid", "'invalid", '"abc'):
            with self.subTest(poll=poll):
                waiter = self.start(1, "true", BUILD_SLOTS="1", BUILD_SLOT_POLL=poll)
                _, err = waiter.communicate(timeout=1)
                self.assertEqual(waiter.returncode, 64)
                self.assertIn("BUILD_SLOT_POLL", err)
                self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())

    def test_waiter_interrupted_while_checking_holder(self):
        ready = self.root / "ready"
        holder = self.start(0, "sh", "-c", 'touch "$1"; exec sleep 15', "sh", ready,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        # Reproduce Bash waiting on a command substitution after its pipe closes.
        hook = self.root / "signal.bash"
        hook.write_text('''
kill() {
  if [[ "$1" == -0 && -f "$BUILD_SLOT_DIR/waiter.$$" && ( -d "$BUILD_SLOT_DIR/mutex" || "$BASH_SUBSHELL" == 0 ) ]]; then
    if (( BASH_SUBSHELL )); then
      exec >&- 2>&-
      sleep 0.1
    fi
    builtin kill -INT "$$"
  fi
  builtin kill "$@"
}
''')
        mark = self.root / "waiter-ran"
        waiter = self.start(1, "touch", mark, BUILD_SLOTS="1", BASH_ENV=str(hook))
        waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 130)
        self.assertFalse((self.pool / f"waiter.{waiter.pid}").exists())
        self.assertFalse((self.pool / "mutex").exists())
        self.assertFalse(mark.exists())
        self.assertIsNone(holder.poll())
        self.assertEqual((self.pool / "1/pid").read_text().strip(), str(holder.pid))

    def test_lower_limit_counts_work_already_running_in_higher_slots(self):
        Path(f"{self.pool}.limit").write_text("2\n")
        first, second = self.root / "first", self.root / "second"
        release_first, release_second = self.root / "release-first", self.root / "release-second"
        payload = 'touch "$1"; while [ ! -e "$2" ]; do sleep 0.05; done'
        one = self.start(0, "sh", "-c", payload, "sh", first, release_first)
        self.wait_for_file(first)
        two = self.start(1, "sh", "-c", payload, "sh", second, release_second)
        self.wait_for_file(second)
        release_first.touch()
        one.communicate(timeout=3)
        self.assertEqual(one.returncode, 0)
        mark = self.root / "lower-limit-ran"
        waiter = self.start(0, "touch", mark, BUILD_SLOTS="1")
        readable, _, _ = select.select([waiter.stderr], [], [], 3)
        self.assertTrue(readable)
        self.assertIn("busy", waiter.stderr.readline())
        self.assertFalse(mark.exists())
        release_second.touch()
        two.communicate(timeout=3)
        waiter.communicate(timeout=3)
        self.assertEqual(waiter.returncode, 0)
        self.assertTrue(mark.exists())

    def test_signal_is_forwarded_to_running_command(self):
        ready = self.root / "ready"
        command = """
import pathlib, signal, sys, time
signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
pathlib.Path(sys.argv[1]).touch()
time.sleep(5)
"""
        holder = self.start(0, PYTHON, "-c", command, ready)
        self.wait_for_file(ready)
        holder.send_signal(signal.SIGINT)
        holder.communicate(timeout=3)
        self.assertEqual(holder.returncode, 42)

    def test_timeout_allows_a_full_second_across_a_clock_boundary(self):
        # Start late in a wall-clock second so Bash's SECONDS ticks well before expiry.
        time.sleep((0.65 - time.time()) % 1)
        start = time.monotonic()
        result = self.run_slot("sleep", "10", BUILD_SLOT_TIMEOUT="1")
        self.assertGreaterEqual(time.monotonic() - start, 1)
        self.assertEqual(result.returncode, 143)
        self.assertIn("time limit", result.stderr)

    def test_timer_expires_during_early_cancellation(self):
        timer = self.root / "timer.py"
        timer.write_text("""
import os, pathlib, time
root = pathlib.Path.home()
assert os.getpgrp() == os.getppid()
(root / "timer-ready").write_text(str(os.getpgrp()))
end = time.monotonic() + 6
while not (root / "expire").exists() and time.monotonic() < end:
    time.sleep(0.02)
""")
        hook = self.root / "watch-kill"
        hook.write_text("""
sleep() {
    if [[ "$1" == "$BUILD_SLOT_TIMEOUT" ]]; then exec "$PYTHON" "$HOME/timer.py"; fi
    command sleep "$@"
}
kill() {
    if [[ -n "${timer:-}" && "$1" != -0 ]]; then
        # Expire and reap the timer after the running-job check. Record the
        # intended target instead of ever signalling a potentially reused PID.
        touch "$HOME/expire"
        wait "$timer" || return 1
        echo "${!#}" > "$HOME/target"
        return
    fi
    builtin kill "$@"
}
""")
        payload = 'touch "$HOME/ready"; while [ ! -e "$HOME/done" ]; do sleep 0.02; done'
        holder = self.start(0, "sh", "-c", payload, PYTHON=PYTHON, BASH_ENV=str(hook))
        self.wait_for_file(self.root / "ready")
        self.wait_for_file(self.root / "timer-ready")
        # Leave cleanup to the watchdog, without the wrapper racing to stop it.
        holder.kill()
        holder.wait(timeout=2)
        (self.root / "done").touch()
        _, err = holder.communicate(timeout=3)
        group = (self.root / "timer-ready").read_text()
        self.assertEqual((self.root / "target").read_text().strip(), f"-{group}", err)

    def test_timeout_does_not_signal_expired_timer(self):
        # Record signals without needing to force PID reuse after the timer exits.
        hook = self.root / "watch-kill"
        hook.write_text("""
kill() {
    if [[ -n "${timer:-}" && "$1" != -0 && "${!#}" == "$timer" ]]; then
        touch "$HOME/timer-signalled"
    fi
    builtin kill "$@"
}
""")
        result = self.run_slot("sh", "-c", 'trap "" TERM; sleep 20',
                               BUILD_SLOT_TIMEOUT="1", BASH_ENV=str(hook))
        self.assertEqual(result.returncode, 137, result.stderr)
        self.assertFalse((self.root / "timer-signalled").exists())

    def test_timeout_stops_a_command_that_ignores_term(self):
        start = time.monotonic()
        result = self.run_slot("sh", "-c", 'trap "" TERM; sleep 20',
                               BUILD_SLOT_TIMEOUT="1")
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(result.returncode, 137)
        self.assertIn("time limit", result.stderr)

    def test_killing_holder_and_command_leader_keeps_surviving_child_covered(self):
        ready = self.root / "ready"
        release = self.root / "release"
        finished = self.root / "finished"
        payload = """
import os, pathlib, sys, time
ready, release, finished = map(pathlib.Path, sys.argv[1:])
if os.fork() == 0:
    os.close(1)
    os.close(2)
    ready.write_text(str(os.getppid()))
    deadline = time.monotonic() + 5
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    finished.touch()
    os._exit(0)
time.sleep(5)
"""
        holder = self.start(0, PYTHON, "-c", payload, ready, release, finished,
                            BUILD_SLOTS="1")
        self.wait_for_file(ready)
        deadline = time.monotonic() + 1
        while not ready.read_text() and time.monotonic() < deadline:
            time.sleep(0.01)
        holder.kill()
        holder.wait(timeout=2)
        os.kill(int(ready.read_text()), signal.SIGKILL)
        mark = self.root / "waiter-ran"
        waiter = self.start(1, "touch", mark, BUILD_SLOTS="1")
        readable, _, _ = select.select([waiter.stderr], [], [], 3)
        self.assertTrue(readable)
        self.assertIn("busy", waiter.stderr.readline())
        self.assertFalse(mark.exists())
        release.touch()
        _, err = waiter.communicate(timeout=4)
        self.assertEqual(waiter.returncode, 0, err)
        self.assertTrue(finished.exists())
        self.assertTrue(mark.exists())
        # The orphaned watchdog must stop its live timer and close the pipes.
        holder.communicate(timeout=3)


if __name__ == "__main__":
    unittest.main()
