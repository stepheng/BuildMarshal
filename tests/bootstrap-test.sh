#!/bin/bash
set -euo pipefail
source_dir=$(cd "$(dirname "$0")/.." && pwd -P)
node_bin=$(command -v node)
npm_bin=$(command -v npm)
python_bin=$(command -v python3)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/home/.local/bin" "$work/project" "$work/tmp"
install -m 755 "$source_dir/bin/build-slot" "$work/home/.local/bin/build-slot"

env -i HOME="$work/home" CFFIXED_USER_HOME="$work/home" TMPDIR="$work/tmp/" \
  PATH="${node_bin%/*}:${npm_bin%/*}:${python_bin%/*}:/usr/bin:/bin:/usr/sbin:/sbin" \
  work="$work" source_dir="$source_dir" /bin/bash --noprofile --norc <<'RUN'
set -euo pipefail
cd "$work/project"
echo "Bash $BASH_VERSION"
python3 --version
node --version
npm --version

smoke() {
  local label=$1 output
  shift
  output=$("$@" printf '%s\n' "$label")
  test "$output" = "$label"
  echo "$output"
}

export PATH="$HOME/.local/bin:$PATH" BUILD_SLOT_DIR="$work/pool" BUILD_SLOTS=2
previous=$PATH
old="$HOME/.local/bin/build-slot"
test "$(command -v build-slot)" = "$old"
smoke "standalone" build-slot

core="$HOME/.local/opt/buildmarshal/core"
next="$HOME/.local/opt/buildmarshal/candidate"
python3 "$source_dir/install.py" --prefix "$core" --version 0.1.0
python3 "$source_dir/install.py" --prefix "$next" --version 0.1.0
"$next/bin/buildmarshal" doctor
# Optional tools for this fresh candidate prefix only
install -m 755 "$source_dir/bin/"{sim-slot,emulator-slot,buildmarshal-gradle} "$next/bin/"

# No other jobs are admitted during either switch
for origin in standalone core; do
  export PATH="$previous"
  if [[ "$origin" = core ]]; then
    export PATH="$core/bin:$PATH"
    hash -r
    test "$(command -v build-slot)" = "$core/bin/build-slot"
    test "$(command -v buildmarshal)" = "$core/bin/buildmarshal"
    smoke "core" build-slot
  fi
  (
    printf '1\n' > "$BUILD_SLOT_DIR.limit"
    export PATH="$next/bin:$PATH"
    hash -r
    for tool in build-slot buildmarshal buildmarshal-swift sim-slot emulator-slot buildmarshal-gradle; do
      test "$(command -v "$tool")" = "$next/bin/$tool"
    done
    buildmarshal doctor
    smoke "candidate" build-slot
    CI=true smoke "absolute CI" "$next/bin/build-slot"
    buildmarshal status --json | python3 -c '
import json, sys
status = json.load(sys.stdin)
if (status["capacity"], status["effective_limit"], status["holders"], status["waiters"]) != (1, 1, [], []):
    sys.exit(f"Unexpected pool state: {status}")
print(status)
'
  )
  # Subshell restored PATH. Restore the previously absent limit file.
  unlink "$BUILD_SLOT_DIR.limit"
  hash -r
  if [[ "$origin" = core ]]; then
    test "$PATH" = "$core/bin:$previous"
    test "$(command -v build-slot)" = "$core/bin/build-slot"
    test "$(command -v buildmarshal)" = "$core/bin/buildmarshal"
    smoke "core rollback" build-slot
  else
    test "$PATH" = "$previous"
    test "$(command -v build-slot)" = "$old"
    smoke "rollback" build-slot
    CI=true smoke "absolute rollback" "$old"
  fi
done
cd "$source_dir"

# unittest exits successfully even when required cases were skipped.
run_tests() {
  local expected=$1
  shift
  python3 "$@" -v 2>&1 | tee "$work/results"
  grep -Eq "^Ran $expected tests? in " "$work/results"
  grep -qx 'OK' "$work/results"
}

run_tests 1 tests/buildmarshal-test.py BuildMarshalTest.test_clean_install_shares_capacity_across_two_projects
run_tests 6 tests/emulator-slot-test.py ContentionTest
run_tests 2 tests/swift-routing-test.py Routes.test_grouped_and_explicit_routes_share_one_slot Routes.test_cancel_queued_and_running_routes
run_tests 3 tests/gradle-routing-test.py GradleRoutes.test_unit GradleRoutes.test_instrumentation GradleRoutes.test_physical
run_tests 1 tests/web-workflow-test.py WebWorkflowTest.test_filter_quoting_and_status
run_tests 5 tests/agents-test.py
RUN
