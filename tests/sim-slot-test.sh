#!/bin/bash -p
# Checks for sim-slot. Run: ./tests/sim-slot-test.sh
#
# It runs sim-slot against a fake `xcrun simctl` and its own lock directory, so it touches no real simulator
# and no lease held by another session. It checks that:
#   1. a lease creates sim-slot-1 on the newest iOS runtime with the first iPhone it lists, and passes its UDID
#      as {udid} and SIM_SLOT_UDID;
#   2. the same session leasing again does not erase the simulator;
#   3. a second lease while the first is held gets sim-slot-2;
#   4. a killed run frees its lease, and another session taking it erases the simulator first;
#   5. a session prefers the simulator it used last;
#   6. the command's exit status comes back, and a command that exits 75 is not run twice;
#   7. when every simulator is leased, a run waits for one to be freed;
#   8. shutdown leaves a leased simulator alone;
#   9. after a newer iOS runtime is installed, a pool simulator is recreated on it;
#  10. an unavailable pool simulator is replaced;
#  11. SIM_SLOT_DEVICE pins the device type, and an unknown one fails without running the command;
#  12. a simulator left with a File Provider folder, which blocks erase, has it moved out to
#      $SIM_SLOT_DIR/file-provider-orphans and deleted there, with no boot or uninstall, then is erased; one without
#      such a folder is erased as before;
#  13. each lease adds one line to $SIM_SLOT_DIR.log: when it was asked for, how long it waited for a simulator, how
#      long the simulator took to get ready, how long the command ran, its exit status, the simulator and the command;
#      a log that can't be written changes nothing else;
#  14. Codex sessions reuse devices without weakening anonymous or cross-session isolation;
#  15. a session can reset one app or erase its whole simulator;
#  16. cold boots run one at a time while warm leases can proceed;
#  17. diagnostics preserve ownership and refuse device creation, replacement and resets;
#  18. same-name developer devices and legacy owner markers do not grant pool ownership;
#  19. failed cleanup preserves the owned identity for retry, and missing identities are replaced;
#  20. cancelling a cold boot releases the slot without forgetting its registered device;
#  21. interrupted creation recovers only a proven new UDID and refuses incomplete or conflicting evidence.
set -uo pipefail

# The privileged-mode shebang skips caller startup code. A clean environment also keeps
# imported function definitions out of the ordinary Bash processes the fixture starts.
if [[ "${1:-}" != --fixture-env ]]; then
  exec /usr/bin/env -i PATH="${PATH:-}" TMPDIR="${TMPDIR:-/tmp}" SIM_SLOT_SCRIPT="${SIM_SLOT_SCRIPT:-}" \
    /bin/bash "${BASH_SOURCE[0]}" --fixture-env
fi

set -m # Each background job gets its own process group, so a test can kill a whole run.

if [[ "$(/usr/bin/uname -s)" != Darwin ]]; then
  echo "sim-slot fake tests require macOS (lockf, plutil and File Provider filesystem APIs)" >&2
  exit 2
fi
python_path="$(type -P python3)"
if [[ -z "$python_path" || "$python_path" -ef /usr/bin/python3 ]]; then
  echo "sim-slot fake tests require a standalone macOS python3 with stat.SF_DATALESS on PATH" >&2
  exit 2
fi
[[ "$python_path" == /* ]] || python_path="$PWD/$python_path"

tmp="$(/usr/bin/mktemp -d)" || exit 2
failures=0

cleanup() {
  for pid in $(jobs -p); do kill -9 -- "-$pid" 2>/dev/null; done
  /bin/rm -rf "$tmp"
}
trap cleanup EXIT

# Use only these host utilities. If the fake xcrun is unavailable there is no executable to fall back to.
/bin/mkdir "$tmp/bin" "$tmp/home" "$tmp/state" || exit 2
for utility in bash cat chmod date dirname echo grep lockf ls mkdir mktemp mv plutil printf rm rmdir sed seq sh sleep touch tr true wc; do
  path="/usr/bin/$utility"
  [[ -x "$path" ]] || path="/bin/$utility"
  if [[ ! -x "$path" ]]; then
    echo "sim-slot fake tests require the macOS utility $utility" >&2
    exit 2
  fi
  /bin/ln -s "$path" "$tmp/bin/$utility" || exit 2
done
/bin/ln -s "$python_path" "$tmp/bin/python3" || exit 2
export HOME="$tmp/home" TMPDIR="$tmp" PATH="$tmp/bin"
if ! python3 -I -c 'import ctypes, os, stat, sys; sys.exit(not (hasattr(stat, "SF_DATALESS") and hasattr(os, "lchflags") and hasattr(ctypes.CDLL(None), "setiopolicy_np")))' >/dev/null 2>&1; then
  echo "sim-slot fake tests require a standalone macOS python3 with stat.SF_DATALESS and File Provider filesystem APIs" >&2
  exit 2
fi

sim="${SIM_SLOT_SCRIPT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin" && pwd)/sim-slot}"
cat >"$tmp/bin/xcrun" <<'EOF' || exit 2
#!/usr/bin/env python3
# Fake `xcrun simctl`: keeps runtimes and devices in $FAKE_SIMCTL_STATE/sim.json and logs every call.
# Like the real one, erase fails while data/Library/CloudStorage holds a File Provider folder.
import fcntl, json, os, sys, time, uuid
from pathlib import Path
state = os.environ["FAKE_SIMCTL_STATE"]
if sys.argv[1:2] != ["simctl"]:
    sys.exit(1)
args = sys.argv[2:]
# Wait outside the state lock so other leases can still inspect the fake devices.
root = Path(state)
if args[0] == "bootstatus" and os.getenv("FAKE_HOLD_BOOT"):
    (root / "booting").touch()
    for _ in range(200):
        if (root / "release").exists():
            break
        time.sleep(0.05)
    else:
        (root / "timed-out").touch()
if os.getenv("CLAUDE_CODE_SESSION_ID") == "Y":
    if args == ["list", "devices", "-j"]:
        (root / "planned").touch()
    if args[0] == "bootstatus" and not (root / "release").exists():
        (root / "overlap").touch()
with open(os.path.join(state, "lock"), "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    with open(os.path.join(state, "log"), "a") as log:
        log.write(" ".join(args) + "\n")
    path = os.path.join(state, "sim.json")
    s = json.load(open(path))
    if args == ["list", "runtimes", "-j"]:
        print(json.dumps({"runtimes": s["runtimes"]}))
    elif args == ["list", "devices", "-j"]:
        print(json.dumps({"devices": s["devices"]}))
    elif args == ["list", "devices"]:
        for devices in s["devices"].values():
            for d in devices:
                print(f"    {d['name']} ({d['udid']}) (Shutdown)")
    elif args[0] == "create":
        name, device_type, runtime = args[1:4]
        udid = str(uuid.uuid4()).upper()
        data = os.path.join(state, "devices", udid, "data")
        os.makedirs(data)
        s["devices"].setdefault(runtime, []).append(
            {"name": name, "udid": udid, "isAvailable": True, "deviceTypeIdentifier": device_type, "dataPath": data})
        if os.getenv("FAKE_CREATE_OUTPUT") != "missing":
            print(os.getenv("FAKE_CREATE_OUTPUT") or udid, flush=True)
    elif args[0] in ("bootstatus", "shutdown"):
        for ds in s["devices"].values():
            for d in ds:
                if d["udid"] == args[1]:
                    d["state"] = "Booted" if args[0] == "bootstatus" else "Shutdown"
    elif args[0] == "listapps":
        print(json.dumps({"com.example.one": {}, "com.example.two": {}}))
    elif args[0] == "uninstall" and os.getenv("FAKE_RESET_FAIL"):
        sys.exit(1)
    elif args[0] == "erase" and os.getenv("FAKE_ERASE_FAIL"):
        sys.exit("simulated erase failure")
    elif args[0] == "erase":
        d = next(d for ds in s["devices"].values() for d in ds if d["udid"] == args[1])
        cloud = os.path.join(d["dataPath"], "Library", "CloudStorage")
        if os.path.isdir(cloud) and os.listdir(cloud):
            sys.exit("An error was encountered processing the command (domain=NSCocoaErrorDomain, code=513)")
    elif args[0] == "delete" and os.getenv("FAKE_DELETE_FAIL"):
        sys.exit("simulated delete failure")
    elif args[0] == "delete":
        for runtime in s["devices"]:
            s["devices"][runtime] = [d for d in s["devices"][runtime] if d["udid"] != args[1]]
    json.dump(s, open(path, "w"))
if args[0] == "create" and os.getenv("FAKE_HOLD_CREATE"):
    (root / "created").write_text(udid)
    time.sleep(30)
EOF
chmod +x "$tmp/bin/xcrun" || exit 2

phone() { echo "{\"name\": \"$1\", \"identifier\": \"com.apple.CoreSimulator.SimDeviceType.${1// /-}\", \"productFamily\": \"iPhone\"}"; }
ipad="{\"name\": \"iPad Air\", \"identifier\": \"com.apple.CoreSimulator.SimDeviceType.iPad-Air\", \"productFamily\": \"iPad\"}"
runtime() { # runtime <version>: an available iOS runtime that lists an iPad, then iPhone 18 Pro, then iPhone 17
  echo "{\"platform\": \"iOS\", \"isAvailable\": true, \"version\": \"$1\", \"identifier\": \"com.apple.CoreSimulator.SimRuntime.iOS-${1//./-}\", \"supportedDeviceTypes\": [$ipad, $(phone "iPhone 18 Pro"), $(phone "iPhone 17")]}"
}
# 27.10 sorts first as text, so this also checks that versions compare as numbers.
echo "{\"runtimes\": [$(runtime 27.10), $(runtime 27.2)], \"devices\": {}}" >"$tmp/state/sim.json"
export FAKE_SIMCTL_STATE="$tmp/state" SIM_SLOT_DIR="$tmp/locks" SIM_SLOTS=3
unset SIM_SLOT_DEVICE CODEX_THREAD_ID CLAUDE_CODE_SESSION_ID

expect() { # expect <description> <command...>: the command succeeds
  local description="$1"
  shift
  if "$@"; then echo "PASS $description"; else echo "FAIL $description"; failures=$((failures + 1)); fi
}

expect "the fixture runs its fake xcrun" test "$(xcrun simctl list devices -j)" == '{"devices": {}}'
expect "a Bash child runs the same fake xcrun" test "$(bash -c 'xcrun simctl list devices -j')" == '{"devices": {}}'
[[ "$failures" == 0 ]] || exit 1

# state <python expression over s, the fake's state>: print it, or with --write run it as a statement and save.
state() {
  python3 - "$tmp/state/sim.json" "$@" <<'EOF'
import json, sys
path, code = sys.argv[1], sys.argv[-1]
s = json.load(open(path))
if sys.argv[2] == "--write":
    exec(code)
    json.dump(s, open(path, "w"))
else:
    print(eval(code))
EOF
}
udid_of() { state "' '.join(d['udid'] for ds in s['devices'].values() for d in ds if d['name'] == '$1')"; }
runtime_of() { state "next(r for r, ds in s['devices'].items() for d in ds if d['udid'] == '$1')"; }
type_of() { state "next(d['deviceTypeIdentifier'] for ds in s['devices'].values() for d in ds if d['udid'] == '$1')"; }
erases() { grep -c "^erase $1" "$tmp/state/log"; }

# lease <session> <command...>: run the command under a lease, printing only its own output.
lease() {
  local session="$1"
  shift
  CLAUDE_CODE_SESSION_ID="$session" "$sim" "$@" 2>/dev/null
}

# hold <session> <name>: hold a lease in the background until killed; $held is its process group.
hold() {
  rm -f "$tmp/$2"
  CLAUDE_CODE_SESSION_ID="$1" "$sim" sh -c 'echo "$1" >"$2"; sleep 60' sh {udid} "$tmp/$2" 2>/dev/null &
  held=$!
  for _ in $(seq 1 100); do [[ -s "$tmp/$2" ]] && return; sleep 0.1; done
  echo "FAIL hold $2 never got a lease"
  failures=$((failures + 1))
}

release() { kill -9 -- "-$1" 2>/dev/null; wait "$1" 2>/dev/null; }

# 1
out="$(lease A sh -c 'echo "$1 $SIM_SLOT_UDID"' sh {udid})"
u1="$(udid_of sim-slot-1)"
expect "1. the first lease creates sim-slot-1" test -n "$u1"
expect "1. on the newest iOS runtime" test "$(runtime_of "$u1")" == com.apple.CoreSimulator.SimRuntime.iOS-27-10
expect "1. with the first iPhone it lists" test "$(type_of "$u1")" == com.apple.CoreSimulator.SimDeviceType.iPhone-18-Pro
expect "1. {udid} and SIM_SLOT_UDID are its UDID" test "$out" == "$u1 $u1"
expect "1. a new simulator is not erased" test "$(erases "$u1")" == 0
expect "the fixture isolates HOME and PATH from host tools" lease A sh -c '
  root=${FAKE_SIMCTL_STATE%/state}
  test "$HOME" = "$root/home" && test "$TMPDIR" = "$root" && test "$PATH" = "$root/bin"
'

# 2
lease A true
expect "2. the same session leasing again does not erase" test "$(erases "$u1")" == 0

# 3 and 4
hold A one
holder="$held"
out="$(lease B echo {udid})"
u2="$(udid_of sim-slot-2)"
expect "3. a second lease while the first is held gets sim-slot-2" test -n "$u2" -a "$out" == "$u2"
release "$holder"
out="$(lease C echo {udid})"
expect "4. a killed run frees sim-slot-1" test "$out" == "$u1"
expect "4. another session taking it erases it first" test "$(erases "$u1")" == 1

# 5
out="$(lease B echo {udid})"
expect "5. a session prefers the simulator it used last" test "$out" == "$u2"

# 6
lease A sh -c 'exit 7'
expect "6. the command's exit status comes back" test $? == 7
lease A sh -c 'echo ran >>"$1"; exit 75' sh "$tmp/ran"
expect "6. a command that exits 75 returns 75" test $? == 75
expect "6. and runs once" test "$(wc -l <"$tmp/ran" | tr -d ' ')" == 1

# Fail the Python lease helper before it can run the payload.
mkdir "$tmp/fail-bin"
printf '#!/bin/sh\nexit 42\n' >"$tmp/fail-bin/python3"
chmod +x "$tmp/fail-bin/python3"
PATH="$tmp/fail-bin:$PATH" "$sim" true 2>"$tmp/acquire-error"
expect "6. acquisition returns the helper's exit status" test $? == 42
expect "6. acquisition identifies the failing helper and lock" grep -Fxq \
  "sim-slot: python3 lease helper failed on $SIM_SLOT_DIR/1.lock (42)" "$tmp/acquire-error"

# 7
hold A one; h1="$held"
hold A two; h2="$held"
hold A three; h3="$held"
lease D sh -c 'touch "$1"' sh "$tmp/waiter" &
waiter=$!
sleep 1
expect "7. a fourth run waits while all three are leased" test ! -e "$tmp/waiter"
release "$h2"
wait "$waiter" 2>/dev/null
expect "7. it runs once one is freed" test -e "$tmp/waiter"

# 8
release "$h1"
: >"$tmp/state/log"
"$sim" --shutdown
u3="$(udid_of sim-slot-3)"
expect "8. shutdown shuts down a free simulator" grep -q "^shutdown $u1" "$tmp/state/log"
expect "8. shutdown leaves a leased simulator alone" test "$(grep -c "^shutdown $u3" "$tmp/state/log")" == 0
release "$h3"

# 9
state --write "s['runtimes'].append(json.loads('$(runtime 27.11)'))"
u1_before="$(udid_of sim-slot-1)"
out="$(lease C echo {udid})"
u1="$(udid_of sim-slot-1)"
expect "9. a newer runtime replaces sim-slot-1" test -n "$u1" -a "$u1" != "$u1_before" -a "$out" == "$u1"
expect "9. the new one is on the newer runtime" test "$(runtime_of "$u1")" == com.apple.CoreSimulator.SimRuntime.iOS-27-11
expect "9. the old one is deleted" grep -q "^delete $u1_before" "$tmp/state/log"
lease C true
expect "9. the next lease keeps it" test "$(udid_of sim-slot-1)" == "$u1"

# 10
state --write "[d.update(isAvailable=False) for ds in s['devices'].values() for d in ds if d['udid'] == '$u1']"
out="$(lease C echo {udid})"
expect "10. an unavailable sim-slot-1 is replaced" test -n "$out" -a "$out" != "$u1" -a "$(udid_of sim-slot-1)" == "$out"

# 11
u1="$(udid_of sim-slot-1)"
out="$(SIM_SLOT_DEVICE="iPhone 17" lease C echo {udid})"
expect "11. SIM_SLOT_DEVICE replaces a simulator of another type" test -n "$out" -a "$out" != "$u1"
expect "11. with the pinned type" test "$(type_of "$out")" == com.apple.CoreSimulator.SimDeviceType.iPhone-17
SIM_SLOT_DEVICE="iPhone 17" lease C true
expect "11. the next pinned lease keeps it" test "$(udid_of sim-slot-1)" == "$out"
SIM_SLOT_DEVICE="iPhone 99" lease C touch "$tmp/unknown"
expect "11. an unknown SIM_SLOT_DEVICE fails" test $? != 0
expect "11. without running the command" test ! -e "$tmp/unknown"

# 12
u1="$(udid_of sim-slot-1)"
domain="$(state "next(d['dataPath'] for ds in s['devices'].values() for d in ds if d['udid'] == '$u1')")/Library/CloudStorage/example-domain"
mkdir -p "$domain/ExampleProvider"
touch "$domain/ExampleProvider/photo.jpg"
: >"$tmp/state/log"
out="$(lease E echo {udid})"
expect "12. a simulator with a File Provider folder is leased" test "$out" == "$u1"
expect "12. the folder is moved out of it" test ! -e "$domain"
expect "12. and deleted" test -z "$(ls -A "$tmp/locks/file-provider-orphans" 2>/dev/null)"
expect "12. with no uninstall" test "$(grep -c "^uninstall" "$tmp/state/log")" == 0
expect "12. and no extra boot" test "$(grep -c "^bootstatus $u1" "$tmp/state/log")" == 1
expect "12. then it is erased" test "$(erases "$u1")" == 1
: >"$tmp/state/log"
lease F true
expect "12. a simulator without a File Provider folder is erased" test "$(erases "$u1")" == 1

# 13
log="$SIM_SLOT_DIR.log"
: >"$log"
lease F sh -c 'sleep 2; exit 7' sh {udid}
expect "13. the exit status still comes back" test $? == 7
time='[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}'
expect "13. a lease logs one line" test "$(wc -l <"$log" | tr -d ' ')" == 1
expect "13. with its times, status, simulator and command" \
  grep -qE "^$time asked $time waited [0-9]+s ready [0-9]+s ran [23]s status 7 sim-slot-1: sh -c sleep 2; exit 7 sh \{udid\}$" "$log"
hold A one; h1="$held"
hold B two; h2="$held"
hold C three; h3="$held"
: >"$log"
lease D true &
waiter=$!
sleep 3
release "$h2"
wait "$waiter" 2>/dev/null
release "$h1"
release "$h3"
expect "13. a lease that waited logs its wait" grep -qE " waited [2-9]s ready [0-9]+s ran [0-9]+s status 0 sim-slot-[1-3]: true$" "$log"
: >"$log"
lease F printf '%s\n' 'a
b' >/dev/null
expect "13. a command with a newline logs one line" test "$(wc -l <"$log" | tr -d ' ')" == 1
rm "$log"
mkdir "$log"
out="$(lease F echo ok)"
expect "13. a log that can't be written fails nothing" test $? == 0 -a "$out" == ok
rmdir "$log"

# 14
: >"$tmp/state/log"
CODEX_THREAD_ID=thread1 lease "" true
CODEX_THREAD_ID=thread1 lease "" true
expect "14. the Codex thread owns this lease" test "$(cat "$SIM_SLOT_DIR/1.owner")" == thread1
expect "14. a Codex thread erases only on takeover" test "$(erases "$u1")" == 1
CODEX_THREAD_ID=thread2 lease "" true
expect "14. a new Codex thread erases" test "$(erases "$u1")" == 2
CODEX_THREAD_ID=thread2 lease explicit true
CODEX_THREAD_ID=thread3 lease explicit true
expect "14. the explicit Claude session takes precedence" test "$(cat "$SIM_SLOT_DIR/1.owner")" == explicit -a "$(erases "$u1")" == 3
lease "" true
lease "" true
expect "14. anonymous runs always erase" test "$(erases "$u1")" == 5

# 15
lease X true
: >"$tmp/state/log"
out="$(lease X --reset-app com.example.one echo {udid})"
expect "15. reset runs the command on the same simulator" test "$out" == "$u1"
expect "15. reset targets just the requested app's permissions" grep -qx "privacy $u1 reset all com.example.one" "$tmp/state/log"
expect "15. reset uninstalls only that app" test "$(grep '^uninstall' "$tmp/state/log")" == "uninstall $u1 com.example.one"
out="$(lease X --reset-app com.example.absent echo ok)"
expect "15. a missing app needs no uninstall" test "$out" == ok -a "$(grep -c '^uninstall' "$tmp/state/log")" == 1
expect "15. app resets keep the device warm" test "$(erases "$u1")" == 0
FAKE_RESET_FAIL=1 lease X --reset-app com.example.one touch "$tmp/unreset"
expect "15. a failed reset prevents running the command" test $? != 0 -a ! -e "$tmp/unreset"
out="$(lease X --erase echo {udid})"
expect "15. explicit erase cleans even a same-session device" test "$out" == "$u1" -a "$(erases "$u1")" == 1

# 16. Keep the first device booting while a cold lease and a warm lease arrive.
state --write "[d.update(state='Booted' if d['name']=='sim-slot-3' else 'Shutdown') for ds in s['devices'].values() for d in ds]"
echo X >"$SIM_SLOT_DIR/1.owner"
echo Y >"$SIM_SLOT_DIR/2.owner"
echo Z >"$SIM_SLOT_DIR/3.owner"
: >"$tmp/state/log"
CLAUDE_CODE_SESSION_ID=X FAKE_HOLD_BOOT=1 "$sim" true 2>/dev/null &
first=$!
for _ in $(seq 1 100); do [[ -e "$tmp/state/booting" ]] && break; sleep 0.05; done
expect "16. first cold boot started" test -e "$tmp/state/booting"
CLAUDE_CODE_SESSION_ID=Y "$sim" touch "$tmp/second" 2>/dev/null &
second=$!
for _ in $(seq 1 100); do [[ -e "$tmp/state/planned" ]] && break; sleep 0.05; done
expect "16. second cold lease started" test -e "$tmp/state/planned"
lease Z touch "$tmp/warm"
expect "16. a warm device can run during a cold boot" test -e "$tmp/warm" -a ! -e "$tmp/state/timed-out"
expect "16. cold boots cannot overlap" test ! -e "$tmp/second" -a ! -e "$tmp/state/overlap"
touch "$tmp/state/release"
wait "$first"
wait "$second"
expect "16. the queued boot proceeds when ready" test -e "$tmp/second" -a ! -e "$tmp/state/overlap"

# 17. Diagnostics borrow only slot 1, without claiming it or preparing it for another session.
state --write "s['devices']={}"
export SIM_SLOT_DIR="$tmp/diagnostic-locks"
: >"$tmp/state/log"
lease B --diagnostic true
expect "17. missing simulator refused" test $? != 0 -a ! -s "$SIM_SLOT_DIR/1.owner"
expect "17. missing simulator not created" test -z "$(udid_of sim-slot-1)"
u1="$(lease A echo {udid})"
xcrun simctl shutdown "$u1"
: >"$tmp/state/log"
out="$(lease B --diagnostic sh -c 'echo "$1 $SIM_SLOT_UDID"; lockf -s -k -t 0 "$SIM_SLOT_DIR/1.lock" true; exit $?' sh {udid})"
expect "17. diagnostic holds the lock and returns payload status" test $? == 75
expect "17. diagnostic passes existing device to payload" test "$out" == "$u1 $u1"
expect "17. cold diagnostic boots once" test "$(grep -c "^bootstatus $u1 -b" "$tmp/state/log")" == 1
expect "17. anonymous warm diagnostic succeeds" lease "" --diagnostic true
expect "17. original owner preserved" test "$(cat "$SIM_SLOT_DIR/1.owner")" == A
expect "17. diagnostics only list and boot" test -z "$(grep -Ev '^(list |bootstatus )' "$tmp/state/log")"
: >"$tmp/state/log"
for flags in "--diagnostic --erase" "--erase --diagnostic" "--diagnostic --reset-app example" "--reset-app example --diagnostic"; do
  lease B $flags true
  expect "17. refuse $flags before leasing" test $? == 64
done
expect "17. invalid options do not touch devices" test ! -s "$tmp/state/log"
SIM_SLOT_DEVICE="iPhone 17" lease B --diagnostic true
expect "17. incompatible pin refused" test $? != 0
state --write "ds=next(iter(s['devices'].values())); ds.append(dict(ds[0],udid='duplicate'))"
lease B --diagnostic true
expect "17. an unowned same-name device does not make the registry ambiguous" test $? == 0
: >"$tmp/state/log"
state --write "ds=next(iter(s['devices'].values())); ds.pop(); ds[0]['isAvailable']=False"
lease B --diagnostic true
expect "17. unavailable slot refused" test $? != 0
expect "17. no boot or cleanup on refusal" test -z "$(grep -v '^list ' "$tmp/state/log")"
state --write "next(iter(s['devices'].values()))[0]['isAvailable']=True"
lease B true
expect "17. normal cross-session lease still erases" test "$(erases "$u1")" == 1

# 18. Even a matching pre-registry session marker grants no ownership.
state --write "s['devices']={}"
export SIM_SLOT_DIR="$tmp/collision-locks" SIM_SLOTS=1
mkdir "$SIM_SLOT_DIR"
echo Legacy >"$SIM_SLOT_DIR/1.owner"
developer="$(xcrun simctl create sim-slot-1 com.apple.CoreSimulator.SimDeviceType.iPhone-18-Pro com.apple.CoreSimulator.SimRuntime.iOS-27-11)"
domain="$tmp/state/devices/$developer/data/Library/CloudStorage/example-domain"
mkdir -p "$domain"
touch "$domain/keep"
: >"$tmp/state/log"
lease Legacy --diagnostic touch "$tmp/unowned-diagnostic"
expect "18. diagnostics refuse a name-only device" test $? != 0 -a ! -e "$tmp/unowned-diagnostic"
"$sim" --shutdown
expect "18. idle shutdown ignores a name-only device" test -z "$(grep '^shutdown ' "$tmp/state/log")"
outdated="$(xcrun simctl create sim-slot-1 com.apple.CoreSimulator.SimDeviceType.iPhone-18-Pro com.apple.CoreSimulator.SimRuntime.iOS-27-2)"
owned="$(lease Legacy --reset-app com.example.one echo {udid})"
expect "18. reset leases a newly created device" test -n "$owned" -a "$owned" != "$developer" -a "$owned" != "$outdated"
expect "18. reset boots the newly owned device" grep -Fxq "bootstatus $owned -b" "$tmp/state/log"
expect "18. reset changes privacy for the newly owned device" grep -Fxq "privacy $owned reset all com.example.one" "$tmp/state/log"
out="$(lease Other --erase echo {udid})"
expect "18. explicit erase leases the owned device" test "$out" == "$owned"
expect "18. erase changes the owned device" grep -Fxq "erase $owned" "$tmp/state/log"
expect "18. no lease mutation targeted either colliding device" test -z "$(grep -E "^(bootstatus|erase|delete|privacy|uninstall|shutdown) ($developer|$outdated)( |$)" "$tmp/state/log")"
expect "18. the developer's File Provider data stays in place" test -f "$domain/keep"
: >"$tmp/state/log"
"$sim" --shutdown
expect "18. idle shutdown targets only the owned device" test "$(grep '^shutdown ' "$tmp/state/log")" == "shutdown $owned"
state --write "[d.update(name='Renamed pool device') for ds in s['devices'].values() for d in ds if d['udid'] == '$owned']"
out="$(lease Other echo {udid})"
expect "18. an owned device is reusable after a rename" test "$out" == "$owned"

# 19. Leave the owned identity in place when cleanup fails and retry it on the next lease.
: >"$tmp/state/log"
FAKE_ERASE_FAIL=1 lease Next touch "$tmp/failed-erase"
expect "19. an erase failure prevents the payload" test $? != 0 -a ! -e "$tmp/failed-erase"
expect "19. an erase failure leaves the prior session owner" test "$(cat "$SIM_SLOT_DIR/1.owner")" == Other
out="$(lease Next echo {udid})"
expect "19. the next lease retries erase on the same UDID" test "$out" == "$owned" -a "$(erases "$owned")" == 2

state --write "s['saved_runtimes']=s['runtimes']; s['runtimes']=[]"
: >"$tmp/state/log"
lease Next touch "$tmp/no-runtime"
expect "19. no available runtime prevents the payload" test $? != 0 -a ! -e "$tmp/no-runtime"
expect "19. no available runtime leaves devices alone" test -z "$(grep -v '^list ' "$tmp/state/log")"
state --write "s['runtimes']=s.pop('saved_runtimes'); s['runtimes'].append(json.loads('$(runtime 27.12)'))"
: >"$tmp/state/log"
FAKE_DELETE_FAIL=1 lease Next touch "$tmp/failed-delete"
expect "19. a failed replacement cleanup prevents the payload" test $? != 0 -a ! -e "$tmp/failed-delete"
expect "19. a failed delete does not create another device" test -z "$(grep '^create ' "$tmp/state/log")"
replacement="$(lease Next echo {udid})"
expect "19. the next lease retries the same old identity before replacing it" test -n "$replacement" -a "$replacement" != "$owned" -a "$(grep -c "^delete $owned$" "$tmp/state/log")" == 2
expect "19. runtime replacement leaves unrelated devices alone" test -z "$(grep -E "^(shutdown|delete) ($developer|$outdated)$" "$tmp/state/log")"

xcrun simctl delete "$replacement"
: >"$tmp/state/log"
"$sim" --shutdown
expect "19. idle shutdown ignores missing owned identities" test -z "$(grep '^shutdown ' "$tmp/state/log")"
missing_replacement="$(lease Next echo {udid})"
expect "19. a missing owned identity is replaced" test -n "$missing_replacement" -a "$missing_replacement" != "$replacement"
expect "19. a missing owned identity never authorizes other devices" test -z "$(grep -E "^(bootstatus|erase|delete|privacy|uninstall|shutdown) ($developer|$outdated)( |$)" "$tmp/state/log")"

printf '%s\n%s\n' "$developer" "$missing_replacement" >"$SIM_SLOT_DIR/1.udid"
: >"$tmp/state/log"
lease Next touch "$tmp/corrupt-registry"
expect "19. a corrupt ownership record prevents leasing" test $? != 0 -a ! -e "$tmp/corrupt-registry"
"$sim" --shutdown 2>/dev/null
expect "19. a corrupt ownership record authorizes no operations" test ! -s "$tmp/state/log"

# 20. The create record survives a cancelled boot and the next lease reuses it.
export SIM_SLOT_DIR="$tmp/interrupted-locks"
rm -f "$tmp/state/booting" "$tmp/state/release"
: >"$tmp/state/log"
CLAUDE_CODE_SESSION_ID=Interrupted FAKE_HOLD_BOOT=1 "$sim" touch "$tmp/interrupted" 2>/dev/null &
interrupted=$!
for _ in $(seq 1 100); do [[ -e "$tmp/state/booting" ]] && break; sleep 0.05; done
expect "20. the first lease is interrupted during boot" test -e "$tmp/state/booting" -a ! -e "$tmp/interrupted"
booting="$(state "s['devices']['com.apple.CoreSimulator.SimRuntime.iOS-27-12'][-1]['udid']")"
release "$interrupted"
out="$(lease Interrupted echo {udid})"
expect "20. the next lease reuses the device whose boot was interrupted" test "$out" == "$booting"
expect "20. the interrupted slot creates just one device" test "$(grep -c '^create ' "$tmp/state/log")" == 1

# 21. Hold create after writing state and flushing stdout but before the wrapper can publish ownership.
interrupt_create() {
  export SIM_SLOT_DIR="$tmp/create-$1"
  rm -f "$tmp/state/created" "$tmp/unpublished"
  : >"$tmp/state/log"
  FAKE_CREATE_OUTPUT="$2" FAKE_HOLD_CREATE=1 "$sim" touch "$tmp/unpublished" 2>/dev/null &
  interrupted=$!
  for _ in $(seq 1 100); do [[ -s "$tmp/state/created" ]] && break; sleep 0.05; done
  release "$interrupted"
  expect "21. $1 interrupted before publication" test -s "$tmp/state/created" -a ! -e "$SIM_SLOT_DIR/1.udid" -a ! -e "$tmp/unpublished"
}

developer="$(xcrun simctl create sim-slot-1 com.apple.CoreSimulator.SimDeviceType.iPhone-18-Pro com.apple.CoreSimulator.SimRuntime.iOS-27-12)"
interrupt_create complete ""
created="$(cat "$tmp/state/created")"
lease Recovery --diagnostic true
expect "21. diagnostics cannot claim interrupted creations" test $? != 0 -a ! -e "$SIM_SLOT_DIR/1.udid"
out="$(lease Recovery echo {udid})"
expect "21. recover the exact interrupted UDID" test "$out" == "$created" -a "$(cat "$SIM_SLOT_DIR/1.udid")" == "$created"
expect "21. repeat recovery without another create" test "$(lease Recovery echo {udid})" == "$created" -a "$(grep -c '^create ' "$tmp/state/log")" == 1
expect "21. same-name developer device untouched" test -z "$(grep -F "$developer" "$tmp/state/log")"

for evidence in missing preexisting duplicate; do
  case "$evidence" in
    missing) interrupt_create missing missing ;;
    preexisting) interrupt_create preexisting "$developer" ;;
    duplicate)
      interrupt_create duplicate ""
      state --write "ds=s['devices']['com.apple.CoreSimulator.SimRuntime.iOS-27-12']; ds.append(ds[-1])"
      ;;
  esac
  : >"$tmp/state/log"
  "$sim" touch "$tmp/unpublished" 2>"$tmp/refusal"
  expect "21. refuse $evidence evidence" test $? != 0 -a ! -e "$tmp/unpublished" -a ! -e "$SIM_SLOT_DIR/1.udid"
  expect "21. explain how to resolve $evidence evidence" grep -Fq "inspect $SIM_SLOT_DIR/1.pending" "$tmp/refusal"
  expect "21. no mutation after $evidence evidence" test -z "$(grep -v '^list ' "$tmp/state/log")"
done

if [[ "$failures" == 0 ]]; then echo "All checks passed."; else echo "$failures check(s) failed."; exit 1; fi
