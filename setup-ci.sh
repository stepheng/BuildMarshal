#!/usr/bin/env bash
# Use the same setup from a composite action or a runner-local checkout.
set -eu
: "${RUNNER_TEMP:?}" "${GITHUB_PATH:?}"
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
prefix=$(mktemp -d "$RUNNER_TEMP/buildmarshal.XXXXXXXX")
python3 -I "$source_dir/install.py" --prefix "$prefix" --version "$(cat "$source_dir/VERSION")"
install -m 755 "$source_dir/bin/"{sim-slot,emulator-slot,buildmarshal-gradle} "$prefix/bin/"
"$prefix/bin/buildmarshal" doctor
printf '%s\n' "$prefix/bin" >> "$GITHUB_PATH"
