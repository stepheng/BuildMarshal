# Rehearse a runner migration

From the root of a reviewed release checkout or extracted source archive,
run the [rehearsal script](../tests/bootstrap-test.sh) as in the
[hosted macOS job](../.github/workflows/rehearsal.yml). Use macOS with
Bash, standard Unix tools, Python 3.9+, Node.js and npm. The fake Android
tools need loopback sockets. No mobile SDKs or credentials are required.

```bash
/bin/bash tests/bootstrap-test.sh
```

The script uses this release for all three layouts in a temporary home.
It switches from a standalone `build-slot` and a core installation to a
separate installation with the optional device and Gradle tools. It checks
PATH, absolute CI commands and the one-slot limit, then restores each
original layout and removes the temporary tree on exit. This tests rollback
within one version. Verify compatibility with older versions separately.

## Inventory and rollout

- The original build pool defaults to three jobs, a 3600 s timeout,
  30 s grace and a 5 s poll. Use one OS account, an absolute `BUILD_SLOT_DIR`
  and an adjacent `.limit` file across projects. Local `BUILD_SLOTS` and `.buildmarshal/slots`
  can lower admission. Keep schemes, filters and worker counts in each job.
- Legacy iOS defaults to four slots and the newest supported iPhone on the
  newest iOS runtime. Set `SIM_SLOT_DEVICE` to pin a type. Use a fresh shared
  `SIM_SLOT_DIR`. BuildMarshal manages only registered UDIDs. Legacy
  name matches stay outside the pool.
  For a single-device rehearsal, set `SIM_SLOTS=1`, disable Xcode parallel
  testing and change device-first invocations to
  `build-slot sim-slot xcodebuild test … -destination id={udid}`.
  Android gets a separate `EMULATOR_SLOT_DIR`, `EMULATOR_SLOTS=1` by default,
  a 180 s boot deadline and pool-created AVDs. Set device caps consistently
  for every caller. Both pools reset across sessions.
- [Pilot examples](pilot.md) show how to compare exact SwiftPM, Gradle and
  Vitest selections before migrating. Keep a single build lease. Use explicit
  Swift hosted/device adapters and Gradle `instrumentation` only after platform
  validation. Physical tests stay on hardware. Opt in to Xcode caching with
  [xcode-cache-config](../README.md#reuse-xcode-compilations-across-worktrees).
- Live device checks need an installed compatible iOS runtime or the
  [Android SDK, tools and image](../README.md#lease-an-android-emulator).
- [Install shared guidance](../README.md#add-project-guidance-for-codex-and-claude-code)
  in each project after reconciling old lease order. Both clients should
  preserve filters, stop on missing tools and report observed counts only.

Before any approved switch **pause submissions and drain the whole runner**.
Check CI, local processes, waiting jobs and leases, including legacy callers.
Older wrappers may ignore the host limit file. Status alone cannot prove
legacy callers are idle. Save the original job environment, pool settings,
guidance and workflow revision. Provision the candidate in a separate prefix under
`$HOME/.local/opt/buildmarshal/<full commit SHA>` under the runner account using the
[installer](../README.md#install-a-pinned-release) from a retained checkout
at the pin. Update PATH and all absolute callers
together. In this example, set `RELEASE_SHA` to the full reviewed commit hash.

```diff
-          "$HOME/.local/bin/build-slot" xcodebuild build
+          "$HOME/.local/opt/buildmarshal/$RELEASE_SHA/bin/build-slot" xcodebuild build
```

For rollback drain again, reverse the diff, restore the saved environment
and settings including any original limit file. To remove applied guidance
from a fresh shell in each project, set `BM_SOURCE` to the absolute path of
the retained checkout at the pin.

```sh
case "${BM_SOURCE:?Set BM_SOURCE to the absolute pinned source path}" in
  /*) python3 "$BM_SOURCE/install-agents.py" --remove --apply ;;
  *) echo "BM_SOURCE must be absolute" >&2; false ;;
esac
```

Restore project rules. Check command resolution and repeat the applicable
rollback payloads before resuming.
Never move credentials, dotfiles, runtime state or device images.

## Verification boundary

The rehearsal runs these targeted checks from the current source tree.

| Checks | Count | Evidence |
| --- | ---: | --- |
| Clean install | 1 | Two projects share one build slot |
| Contention | 6 | Independent one-slot fake iOS and Android pools, cancellation (143), cleanup and reuse |
| Swift | 2 | Grouped and explicit fake routes under one lease, queued and running cancellation |
| Gradle | 3 | Fake JVM `pkg.Tests.works`, instrumentation `pkg.Tests#works`, physical route refusal |
| Web | 1 | npm fixture preserves quoted filters and returns 0, 7 and 1 for pass, failure and no match |
| Agent guidance | 5 | Offline installation, rollback, conflict and prompt checks for Codex and Claude Code |

## Release comparisons

Use the [pilot commands](pilot.md) from disposable checkouts. Compare the
same exact test directly and through BuildMarshal, and verify identities
in the Swift or Gradle reports or Vitest output. Use a one-slot pool to
confirm a second checkout waits until the first build releases its slot.

### Android instrumentation

Use a disposable SDK copy, fresh Android and Gradle homes, a dedicated
private `EMULATOR_SLOT_DIR` and an isolated runner with no other devices.
Use the same emulator session for both commands and compare fresh XML.
Run from the Gradle project root and substitute your module and method.

```bash
set -e
export EMULATOR_SLOT_IMAGE='system-images;android-36;google_apis;arm64-v8a'
export EMULATOR_SLOTS=1 EMULATOR_SLOT_BOOT_TIMEOUT=240
export CLAUDE_CODE_SESSION_ID=disposable
trap 'emulator-slot --shutdown' EXIT
case_id='com.example.app.DraftScreenTest#opensDraft'
emulator-slot ./gradlew :app:connectedDebugAndroidTest \
  "-Pandroid.testInstrumentationRunnerArguments.class=$case_id" --rerun
buildmarshal-gradle instrumentation :app "$case_id"
```

## Agent checks and remaining gaps

From an empty project run `python3 "$BM_SOURCE/install-agents.py" --apply`
with `BM_SOURCE` pointing to the release checkout. Start fresh clients
in the project. Ask for the effective limit with host 3, environment 2
and project 1, a Linux device-only test, two grouped native filters with
one pass and one skip, and recovery when Swift is missing.

Physical hardware and app-specific hosted tests remain outside this
rehearsal. A live cutover requires separate approval after parity review.
