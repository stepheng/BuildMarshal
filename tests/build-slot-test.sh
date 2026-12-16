#!/usr/bin/env bash
# Checks for build-slot. Run: bash tests/build-slot-test.sh
set -euo pipefail

script="${BUILD_SLOT_SCRIPT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../bin" && pwd)/build-slot}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export BUILD_SLOT_DIR="$work/slots" BUILD_SLOTS=2 BUILD_SLOT_POLL=0.2

fail() { echo "FAIL: $*" >&2; exit 1; }

# At most BUILD_SLOTS commands run at once.
mkdir "$work/running"
job='touch "$1/running/$$"; ls "$1/running" | wc -l >> "$1/counts"; sleep 1; rm "$1/running/$$"'
for _ in 1 2 3 4 5; do "$script" bash -c "$job" _ "$work" & done
wait
max="$(sort -n "$work/counts" | tail -n 1 | tr -d ' ')"
[[ "$max" -le 2 ]] || fail "expected at most 2 at once, saw $max"
[[ "$(wc -l < "$work/counts")" -eq 5 ]] || fail "expected all 5 commands to run"

# The command's exit status is passed through, and its slot is freed.
status=0; "$script" bash -c 'exit 3' || status=$?
[[ "$status" -eq 3 ]] || fail "expected exit status 3, got $status"
[[ -z "$(ls "$work/slots")" ]] || fail "expected no slots held after the command exits"

# A slot held by a process that no longer exists is reclaimed.
sleep 0 & dead=$!; wait "$dead"
for i in 1 2; do mkdir -p "$work/slots/$i"; echo "$dead" > "$work/slots/$i/pid"; done
"$script" true &
waiter=$!
for _ in $(seq 50); do kill -0 "$waiter" 2>/dev/null || break; sleep 0.1; done
kill -0 "$waiter" 2>/dev/null && { kill "$waiter"; fail "dead holders' slots were not reclaimed"; }

# Waiters that all see the same dead holder still let only one command into its slot.
export BUILD_SLOTS=1
rm -rf "$work/slots" "$work/counts"; mkdir -p "$work/slots/1"; echo "$dead" > "$work/slots/1/pid"
for _ in 1 2 3 4; do "$script" bash -c "$job" _ "$work" & done
wait
max="$(sort -n "$work/counts" | tail -n 1 | tr -d ' ')"
[[ "$max" -le 1 ]] || fail "expected 1 at once after reclaiming a dead slot, saw $max"

# Stopping the wrapper stops its command before the slot is freed.
"$script" bash -c 'echo $$ > "$1/child"; sleep 30' _ "$work" &
wrapper=$!
for _ in $(seq 50); do [[ -s "$work/child" ]] && break; sleep 0.1; done
kill -TERM "$wrapper"; wait "$wrapper" 2>/dev/null || true
child="$(cat "$work/child")"
ps -p "$child" >/dev/null && { kill "$child"; fail "the command kept running after the wrapper was stopped"; }
[[ -z "$(ls "$work/slots")" ]] || fail "expected the slot to be freed once the command stopped"

# A wrapper killed outright still holds its slot while its command runs.
rm -f "$work/child"
"$script" bash -c 'echo $$ > "$1/child"; exec sleep 30' _ "$work" &
wrapper=$!
for _ in $(seq 50); do [[ -s "$work/child" ]] && break; sleep 0.1; done
child="$(cat "$work/child")"
kill -KILL "$wrapper"; wait "$wrapper" 2>/dev/null || true
"$script" true &
waiter=$!
sleep 2
kill -0 "$waiter" 2>/dev/null || { kill "$child"; fail "a slot was reclaimed while its command was still running"; }
kill "$child"
for _ in $(seq 50); do kill -0 "$waiter" 2>/dev/null || break; sleep 0.1; done
kill -0 "$waiter" 2>/dev/null && { kill "$waiter"; fail "the slot was not reclaimed after its command stopped"; }

# A holder counts as running when process inspection is blocked, as in some agent sandboxes.
export BUILD_SLOTS=1
rm -rf "$work/slots"; mkdir -p "$work/stubs" "$work/slots/1"; echo 1 > "$work/slots/1/pid"
printf '#!/bin/sh\nexit 1\n' > "$work/stubs/ps"; chmod +x "$work/stubs/ps"
PATH="$work/stubs:$PATH" "$script" true &
waiter=$!
sleep 1
kill -0 "$waiter" 2>/dev/null || fail "a slot held by a running process (pid 1) was reclaimed"
kill "$waiter"; wait "$waiter" 2>/dev/null || true

# Stopping the wrapper also stops processes its command started.
export BUILD_SLOTS=2
rm -rf "$work/slots" "$work/grandchild"
"$script" bash -c 'sleep 30 & echo $! > "$1/grandchild"; wait' _ "$work" &
wrapper=$!
for _ in $(seq 50); do [[ -s "$work/grandchild" ]] && break; sleep 0.1; done
kill -TERM "$wrapper"; wait "$wrapper" 2>/dev/null || true
grandchild="$(cat "$work/grandchild")"
sleep 0.5
kill -0 "$grandchild" 2>/dev/null && { kill "$grandchild"; fail "a process started by the command survived the wrapper"; }

# A command that runs past BUILD_SLOT_TIMEOUT is stopped, killed if it ignores TERM, and its slot freed.
rm -rf "$work/slots"
start=$SECONDS status=0
BUILD_SLOT_TIMEOUT=1 BUILD_SLOT_GRACE=1 "$script" bash -c 'trap "" TERM; sleep 30' 2> "$work/err" || status=$?
(( SECONDS - start < 10 )) || fail "a command past its time limit was not stopped"
[[ "$status" -ne 0 ]] || fail "expected a failing status for a command stopped at its time limit"
grep -q "time limit" "$work/err" || fail "expected a message naming the time limit, got: $(cat "$work/err")"
[[ -z "$(ls "$work/slots")" ]] || fail "expected the slot to be freed after the time limit"

# The time limit still applies when the wrapper is killed outright.
rm -f "$work/child"
BUILD_SLOT_TIMEOUT=2 BUILD_SLOT_GRACE=1 "$script" bash -c 'echo $$ > "$1/child"; sleep 30' _ "$work" 2>/dev/null &
wrapper=$!
for _ in $(seq 50); do [[ -s "$work/child" ]] && break; sleep 0.1; done
child="$(cat "$work/child")"
kill -KILL "$wrapper"; wait "$wrapper" 2>/dev/null || true
for _ in $(seq 60); do kill -0 "$child" 2>/dev/null || break; sleep 0.1; done
kill -0 "$child" 2>/dev/null && { kill "$child"; fail "a command outlived its time limit after its wrapper was killed"; }

# A waiter reports the holder's PID and flags one past its time limit.
export BUILD_SLOTS=1
rm -rf "$work/slots"
"$script" sleep 2 &
holder=$!
sleep 0.5
"$script" true 2> "$work/err"
wait "$holder"
grep -q "pid $holder," "$work/err" || fail "expected the waiter to name the holder PID, got: $(cat "$work/err")"
if grep -q "sleep 2" "$work/err"; then fail "the waiter disclosed the holder's arguments"; fi
mkdir -p "$work/slots/1"; echo 1 > "$work/slots/1/pid"; echo 60 > "$work/slots/1/timeout"
touch -t 200001010000 "$work/slots/1"
BUILD_SLOT_TIMEOUT=60 "$script" true 2> "$work/err" &
waiter=$!
sleep 1; kill "$waiter"; wait "$waiter" 2>/dev/null || true
grep "pid 1," "$work/err" | grep -q "past" || fail "expected the waiter to flag a holder past the time limit, got: $(cat "$work/err")"

# Each finished command is logged with its wait, run time and status.
export BUILD_SLOTS=2
rm -rf "$work/slots" "$work/slots.log"
"$script" bash -c 'exit 4' || true
grep -q "status 4: bash -c exit 4" "$work/slots.log" || fail "expected a log line, got: $(cat "$work/slots.log" 2>&1)"

echo "build-slot: 12/12 checks pass"
