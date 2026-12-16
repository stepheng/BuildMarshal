# BuildMarshal

[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

When several coding agents or CI jobs start builds at once on the same machine, they compete for CPU and memory. Even if each project limits its own workers, the combined load can slow every build down.

BuildMarshal limits how many build and test commands run at once across repositories. Prefix your usual command with `build-slot`, for example `build-slot npm test`. When all slots are busy, the next command waits for one to free up.

The build CLI runs ordinary shell commands without mobile SDKs or an agent. See the [pilot and rollback guide](docs/pilot.md) for example migrations.

[Install](#install-a-pinned-release) · [Configure slots](#configure-slots) · [Monitor load](#monitor-load-and-tune-slot-counts) · [Sample prompts](#sample-prompts-for-codex-and-claude-code)

## Configure slots

After [installing BuildMarshal](#install-a-pinned-release), use the same OS account and absolute pool paths for every project, CI job and agent on the machine. Keep the pools outside your checkouts.

| Pool | Default slots | How to change the limit |
| --- | ---: | --- |
| Builds and tests (`build-slot`) | 3 | Write the number to `$BUILD_SLOT_DIR.limit` (default `/tmp/build-slots.limit`) |
| iOS simulators (`sim-slot`) | 4 | Set `SIM_SLOTS` for every caller sharing `SIM_SLOT_DIR` |
| Android emulators (`emulator-slot`) | 1 | Set `EMULATOR_SLOTS` for every caller sharing `EMULATOR_SLOT_DIR` |

Set the pool path in each shell or CI environment. Write the limit file once while the pool has no running or waiting jobs. This example allows **five concurrent builds**.

```sh
export BUILD_SLOT_DIR=/tmp/build-slots
printf '5\n' > "$BUILD_SLOT_DIR.limit"
buildmarshal status
```

### Can I limit Android and iOS jobs together?

Yes. For **one Android emulator, up to three iOS simulators and at most three jobs in total**, keep the default build limit of `3` or write `3` to the limit file. Set both device limits in every job and run the [device wrappers](#share-build-and-device-capacity) through `build-slot`.

```sh
export EMULATOR_SLOTS=1 SIM_SLOTS=3
build-slot emulator-slot ./gradlew connectedAndroidTest
build-slot sim-slot xcodebuild test -scheme App -destination 'id={udid}' \
  -parallel-testing-enabled NO -collect-test-diagnostics never
```

One Android job and two iOS jobs fill the pool. Other builds and jobs waiting for a device also occupy build slots. With five build slots, all four devices could be in use at once. Calling a device wrapper directly bypasses the shared build limit. Idle devices can stay booted after a job finishes.

### Can I limit Java to one of five build slots?

BuildMarshal has no independent quota per language or build target. With `BUILD_SLOTS=1 build-slot ./gradlew test`, the Java job waits until **all five slots are free**, even if the only running job is an iOS build. Once Java starts, other jobs using the five-slot limit can still join it.

For a project-wide setting, run `buildmarshal setup --apply --slots 2` at the project root. This writes `.buildmarshal/slots`. Like `BUILD_SLOTS`, it counts all active jobs in the [shared build pool](#share-a-build-pool).

## Monitor load and tune slot counts

Run `buildmarshal status` during a busy period to see which slots are occupied, how long jobs have waited and whether device jobs are queued, booting or testing. Use `buildmarshal status --json` for periodic sampling. Check CPU usage and memory pressure alongside these snapshots in Activity Monitor on macOS or your runner's monitoring tools.

For a daily summary of completed builds, run this on the runner. The raw log includes command lines, so keep it private. This prints only job counts and average times in seconds.

```sh
awk '$1 ~ /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/ && $3 == "waited" && $5 == "ran" && $7 == "status" {
  jobs[$1]++
  wait_s[$1] += $4
  run_s[$1] += $6
}
END {
  for (day in jobs)
    printf "%s  jobs=%d  wait=%.1fs  run=%.1fs\n", day, jobs[day], wait_s[day]/jobs[day], run_s[day]/jobs[day]
}' "${BUILD_SLOT_DIR:-/tmp/build-slots}.log" | sort
```

Compare similar workloads before and after changing one limit by one slot. Aim to reduce **wait time plus run time** while keeping the machine responsive.

| What you see repeatedly | What to try |
| --- | --- |
| Builds queue with free CPU and low memory pressure | Raise the build limit by one. Check the effective limit first if slots look idle. |
| Run times climb as slots fill and the machine starts swapping | Lower the build limit or reduce workers per build. |
| Jobs wait for one device platform while the host has spare capacity | Add a slot for that platform. For combined jobs, device wait and boot time already count toward build run time. |

## Sample prompts for Codex and Claude Code

Choose an installation prompt based on whether you already have a checkout. Use the remaining prompts from the project you want to build.

**Install the CLI from GitHub**

> Clone the BuildMarshal repository at tag `v0.1.0` into a fresh directory. Verify HEAD matches the tag and VERSION contains `0.1.0`. Install the CLI under `$HOME/.local/opt/buildmarshal/<commit>` using the full commit hash. Preserve existing installations and pool settings. Run `buildmarshal doctor` from the new installation and show me the PATH change for my shell.

**Install the CLI from a local checkout**

> Install BuildMarshal from this checkout into a user-local directory named for the current commit. Read the version from VERSION. Preserve existing installations and pool settings. Verify the command paths, run `buildmarshal doctor` and try `build-slot printf 'OK\n'`. Show me how to use this version in a new shell and how to roll back.

**Add [agent guidance](#add-project-guidance-for-codex-and-claude-code) to a project**

> Preview the BuildMarshal guidance for Codex and Claude Code in this project using install-agents.py from my pinned checkout. Flag any existing instructions that would double-wrap builds or acquire a device first. Show me the proposed changes before writing files.

**Manage a busy runner**

> Why is my build waiting? Check BuildMarshal’s health and live status. Show the effective limit, active jobs, wait times and device phases. Identify what needs to finish before my job can start. Leave running jobs and devices alone.

**Configure shared limits**

> Plan a runner configuration for up to three jobs total, three iOS simulators and one Android emulator. Check the existing pool paths and project overrides. Find any jobs that bypass the shared limit. Show the exact settings, wrapper order and verification steps before applying changes.

**Analyse load over time**

> Summarise the last seven days of local BuildMarshal logs by day. Show job counts, median and 95th-percentile wait and run times, and failure counts. Compare busy periods with any available CPU, memory and device queue history. Flag missing data. Keep raw logs and command lines private.

**Recommend a change**

> Based on that analysis, should we keep the current settings, change a slot limit or reduce workers per build? Explain the evidence. If a change looks worthwhile, propose one trial with a baseline, a success measure and a rollback rule. Leave the configuration unchanged.

## Verify the import

The imported commands are in `bin/` and their test suites are in `tests/`. Run the repository copies directly, without installing them. The imported suites now default to the matching repository command. The `BUILD_SLOT_SCRIPT` and `SIM_SLOT_SCRIPT` overrides still work. The simulator fixture uses generic File Provider names. No runtime files are included.

From the checkout, run the build baseline with a temporary home and no installed wrapper on `PATH`.

```sh
repo=$PWD
work=$(mktemp -d)
(
  cd "$work"
  env -i HOME="$work" TMPDIR="$work" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    bash "$repo/tests/build-slot-test.sh"
)
rm -rf "$work"
```

The build baseline passed 12/12 checks on macOS. Run the separate simulator suite on macOS with `lockf`, `plutil` and a standalone `python3` on `PATH` that exposes `stat.SF_DATALESS` for the File Provider scenario. Run the executable directly so its launcher can start with a clean shell environment. The suite sets up its own temporary home, device inventory, pool registry and restricted `PATH` containing a fake `xcrun simctl`.

```sh
./tests/sim-slot-test.sh
```

By default, `sim-slot` records each device it creates by UDID in `/tmp/sim-slots`. Set `SIM_SLOT_DIR` to use another directory for the registry, locks and session markers. Existing devices with matching names but no registry entry, including devices from older releases, are kept outside the pool.

If creation is interrupted, the next normal lease checks the slot’s `.pending` file against the simulator inventory. It recovers only the new UDID returned by that create attempt. If verification fails, pause leases and inspect the file and inventory before moving the file aside to allow a fresh attempt. Leave any unverified device alone. Diagnostics and idle shutdown never register pending devices.

## Lease an Android emulator

`bin/emulator-slot` is an optional repository command for macOS and Linux with Python 3.9 or newer. Set `ANDROID_HOME` to an SDK with Platform-Tools, Emulator, `cmdline-tools/latest/bin/avdmanager` with its JDK, and the image you want to use. The command uses installed packages and reports missing dependencies. Choose the image tag and ABI that your runner supports.

```sh
export ANDROID_HOME=/path/to/android-sdk
export EMULATOR_SLOT_IMAGE='system-images;android-35;google_apis;arm64-v8a'
/path/to/BuildMarshal/bin/emulator-slot "$ANDROID_HOME/platform-tools/adb" -s '{serial}' shell getprop sys.boot_completed
/path/to/BuildMarshal/bin/emulator-slot ./gradlew connectedAndroidTest
/path/to/BuildMarshal/bin/emulator-slot --shutdown
```

The command substitutes `{serial}` in each argument and sets `ANDROID_SERIAL` for the payload. Android Gradle Plugin connected tests use this environment variable to select the device. [Android Gradle Plugin source](https://android.googlesource.com/platform/tools/base/+/studio-master-dev/build-system/gradle-core/src/main/java/com/android/build/gradle/internal/testing/ConnectedDeviceProvider.java)

| Setting | Default and behavior |
| --- | --- |
| `EMULATOR_SLOT_DIR` | `$HOME/.cache/buildmarshal/emulator-slots`. Use a private absolute directory shared by jobs under the same OS account. Use a separate directory for each SDK or image. |
| `EMULATOR_SLOTS` | `1`. Extra jobs wait for a slot. |
| `EMULATOR_SLOT_BOOT_TIMEOUT` | `180` seconds for launch and Android readiness. |

The pool creates its own AVDs in that directory. Existing AVDs, attached hardware and developer emulators stay outside the pool. `CLAUDE_CODE_SESSION_ID` takes precedence over `CODEX_THREAD_ID` for session reuse. A different or anonymous session starts with wiped guest data. Pool AVDs have removable SD card storage disabled. `--shutdown` stops idle pool emulators and preserves their AVDs for later use. A slot with unresolved emulator ownership keeps its `slot-*/runtime.json` and refuses new launches. Recovery requires separately confirming that the previous emulator has stopped.

Run the isolated checks with `python3 tests/emulator-slot-test.py -v`. The suite uses fake Android and Gradle programs, temporary state and loopback sockets. Live support requires separate verification on a disposable AVD, including readiness, cancellation, state reset and instrumentation while another device is visible.

## Share a build pool

```sh
/path/to/BuildMarshal/bin/build-slot npm test -- --runInBand
/path/to/BuildMarshal/bin/buildmarshal status
/path/to/BuildMarshal/bin/buildmarshal status --json
```

Every job needs write access to the same `BUILD_SLOT_DIR` (default `/tmp/build-slots`). See [Configure slots](#configure-slots) to set the host limit.

A command starts when the number of active jobs in the pool falls below the smallest of the host limit, `BUILD_SLOTS` when set, and the nearest `.buildmarshal/slots` found in the current directory or its ancestors. Each value accepts a positive integer of up to nine digits without leading zeroes. Only the host limit file can raise capacity above the default of 3. A nested call to the same pool runs inside its parent's lease and deadline.

Status is read-only and shows capacity, the effective limit, holder slot numbers and wrapper PIDs, and elapsed run or wait time. The JSON form has `capacity`, `effective_limit`, `holders` and `waiters`. Holder entries include their configured timeout in seconds and whether they are stopping. An older holder may report `null` for its timeout. `build-slot --status` displays the same human-readable status. Status and wait notices use lease metadata. The separate legacy completed-command log still records command lines and should stay on the runner.

The wrapper passes arguments, input, output and exit status through. It forwards INT, TERM and HUP to the command group. The timeout defaults to 3600 seconds (`BUILD_SLOT_TIMEOUT`), with a 30-second grace before KILL (`BUILD_SLOT_GRACE`). A lease covers the payload's process group, including children that outlive the wrapper or the command leader. Commands that intentionally create a detached process group are outside that lease. Pool metadata and logs belong on the runner.

Run the shared-pool and command regressions with Python 3.9 or newer.

```sh
python3 tests/build-capacity-test.py -v
```

## Share build and device capacity

For a dedicated installation, install core and copy the optional wrappers from the same pinned checkout into a fresh prefix. Each wrapper can also run directly from the checkout. The installer only manages its own commands. Remove the two copies separately on rollback.

```sh
prefix=$(mktemp -d)
python3 install.py --prefix "$prefix" --version 0.1.0
install -m 755 bin/sim-slot bin/emulator-slot "$prefix/bin/"
export PATH="$prefix/bin:$PATH"
```

All repositories on the same host should share the same pool directories and device limits. Set `SIM_SLOTS` and `EMULATOR_SLOTS` independently. Neither changes the build limit. For a command that needs both resources, acquire the build slot first and then one device. The device wrappers reject a second device lease, and `build-slot` rejects a build inside a device lease. This avoids circular waits.

```sh
build-slot emulator-slot ./gradlew connectedAndroidTest
build-slot sim-slot xcodebuild test -scheme App -destination 'id={udid}'
```

Combined commands hold build capacity during the device queue, boot and tests. When the runner supports separate phases, let the build wrapper exit first. This frees capacity for a Gradle or web build while the tests use just the simulator. Keep both phases in the same project with the same build settings and job-specific output directory.

```sh
build-slot xcodebuild build-for-testing -scheme App -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath "$JOB_DERIVED_DATA" &&
sim-slot xcodebuild test-without-building -scheme App -destination 'id={udid}' \
  -derivedDataPath "$JOB_DERIVED_DATA"
```

Cancel a combined job by sending TERM to `build-slot`, which signals the payload group. For standalone `sim-slot`, cancel the entire job group so the lock holder and its payload receive the signal. For standalone `emulator-slot`, send TERM to the wrapper.

`buildmarshal status` and `buildmarshal status --json` read local metadata without invoking either SDK. Build waiters show queue time and holders show build-slot occupancy in `elapsed_seconds`. When there are device requests, the additional `devices` array reports platform, wrapper PID, pool slot (null while waiting), current phase and `queue_seconds`, `boot_seconds` and `test_seconds`. Boot includes provisioning and readiness. Test covers the device payload. For combined jobs these times overlap the build slot's occupancy. Identify waiting commands by PID so arguments and session IDs stay private. If a wrapper is killed outright, status shows its surviving lease worker’s PID until that worker exits. The slot locks govern admission. To cancel a job, send TERM to its process group so the iOS worker and payload receive it together and the Android wrapper can forward cancellation to its worker and payload group. Killing only the wrapper can leave work running.

On macOS, run `python3 tests/emulator-slot-test.py ContentionTest -v` for the two-repository, one-build-slot checks with a closed PATH, fake SDKs and local loopback sockets.

## Reuse Xcode compilations across worktrees

The installed `buildmarshal xcode-cache-config` prints an optional xcconfig.
Run this from each project or package directory, substituting its scheme.
Use a fresh DerivedData directory per checkout and the same absolute cache
path on the runner.

```sh
work=$(mktemp -d)
buildmarshal xcode-cache-config > "$work/CompilationCache.xcconfig" &&
build-slot xcodebuild -scheme Sample -configuration Debug \
  -destination 'generic/platform=macOS' -derivedDataPath "$work/DerivedData" \
  -xcconfig "$work/CompilationCache.xcconfig" \
  COMPILATION_CACHE_CAS_PATH="$HOME/Library/Caches/BuildMarshal/CompilationCache.noindex" \
  COMPILATION_CACHE_ENABLE_DIAGNOSTIC_REMARKS=YES build
```

The override applies to all targets, including package dependencies. Swift and
Clang prefix mapping normalizes SDK, toolchain, project, product, intermediate
and workspace paths in cache keys. **Paths in binaries can change.** Swift's
`#filePath` and `#file` can name virtual files like `/^src/main.swift`.
Load fixtures as bundle resources (SwiftPM's `Bundle.module`) or pass an
explicit fixture root. To opt out, run your ordinary build without the
xcconfig and cache arguments. Plain `swift build` doesn't read this file.

Verified with Xcode 27.0 (27A266a), arm64 macOS. Other toolchains are
unverified. Check for `Replay cache hit` on your target before relying on
reuse. In a single trial with two identical checkouts, separate empty caches
per sample and fresh DerivedData for each build, Swift compilation and module
emission both missed cold, hit in checkout B, then missed after changing
`main.swift` in B. Both executables printed the edited value. Ordinary
xcodebuild runs without BuildMarshal printed real paths again.

| Sample | Cold A | Warm B | Edited B | Ordinary B |
| --- | ---: | ---: | ---: | ---: |
| Xcode command-line project | 2.55 s | 2.53 s | 2.42 s | 2.64 s |
| Swift executable package | 2.98 s | 2.88 s | 2.55 s | 3.16 s |

## Run targeted web checks

From the directory containing the project's `package.json`, wrap its existing
test script with the installed `build-slot`. Use the same `BUILD_SLOT_DIR` as
other builds on the runner. A web check waits for a slot when the pool is full.
The runner's worker setting controls parallelism within that slot.

After installing the project's web dependencies, run this example from the
package directory and substitute your test file and name. [Vitest CLI](https://vitest.dev/guide/cli)

```sh
build-slot npm test -- tests/unit/draft.test.ts --project=unit --maxWorkers=1 \
  -t 'saves a draft'
```

With npm, put runner arguments after `--` and quote names or patterns containing
spaces or shell metacharacters. The wrapper returns the runner's exit status,
including Vitest's failure when no test files match. Ctrl-C requests
cancellation of the wrapped command group.

Use the same pattern with a package script that runs Jest (`--runInBand` for
serial execution) or Playwright (`--workers=1`). [Jest CLI](https://jestjs.io/docs/cli),
[Playwright CLI](https://playwright.dev/docs/test-cli)

```sh
build-slot npm test -- --runInBand --runTestsByPath tests/example.test.js -t 'saves a draft'
build-slot npm run test:browser -- tests/browser/theme.spec.ts --workers=1
```

Run the installed-command fixture with Python 3.9 or newer, Node.js and npm.

```sh
python3 tests/web-workflow-test.py -v
```

## Install a pinned release

If you already have a reviewed checkout of `v0.1.0`, skip the clone and run the installer from its root. Otherwise, set `BUILDMARSHAL_URL` to the repository URL and clone the release into a new directory.

```sh
git clone --branch v0.1.0 "${BUILDMARSHAL_URL:?Set the BuildMarshal repository URL}" BuildMarshal &&
  cd BuildMarshal
```

Once the checkout succeeds, run the following commands. The installer uses Python 3.9 or newer and checks that `--version` matches the checkout's `VERSION` file. The installed build commands use Bash and standard Unix tools.

```sh
python3 install.py --prefix "$HOME/.local" --version 0.1.0
export PATH="$HOME/.local/bin:$PATH"
buildmarshal --version
build-slot --version
buildmarshal doctor
build-slot printf '%s\n' 'BuildMarshal works'
```

The installer prints the command paths. Repeating it keeps the same version active. To switch versions, run it from the checkout for the desired version. If a command path already contains a different tool, select a separate prefix. Remove the managed commands and their installed releases with `python3 install.py --prefix "$HOME/.local" --remove`.

For unattended CI, check out a specific reviewed Git commit, install into a job-local prefix, and keep the pool path shared across jobs on the runner.

```sh
# BUILDMARSHAL_SOURCE is the checkout at the pinned commit.
# JOB_TOOLS is a job-local installation prefix.
# BUILD_SLOT_DIR is set by the runner to the same pool path for all jobs.
python3 "$BUILDMARSHAL_SOURCE/install.py" --prefix "$JOB_TOOLS" --version 0.1.0
"$JOB_TOOLS/bin/buildmarshal" doctor
"$JOB_TOOLS/bin/build-slot" ./run-tests
```

## Set up GitHub Actions

On macOS or Linux with Bash, Python 3.9+ and standard Unix tools, use
[the setup action](action.yml) before the first build. Replace `OWNER/BuildMarshal` with
the repository path and `FULL_COMMIT_SHA` with the reviewed release commit hash.

```yaml
steps:
  - uses: actions/checkout@de0fac2e4500dabe0009e67214ff5f5447ce83dd
    with:
      persist-credentials: false
  - uses: OWNER/BuildMarshal@FULL_COMMIT_SHA
  - run: build-slot ./run-tests
```

On a self-hosted runner without cross-repository Actions access, provision
the same revision once as the runner account. From a trusted BuildMarshal
clone with `BM_REV` set to the reviewed full commit hash, run:

```bash
(
  set -euo pipefail
  test "$(git rev-parse --verify "${BM_REV}^{commit}")" = "$BM_REV"
  root="$HOME/.local/opt/buildmarshal/ci/$BM_REV"
  mkdir -p "$(dirname "$root")"
  mkdir "$root"
  git archive "$BM_REV" setup-ci.sh install.py VERSION bin | tar -xf - -C "$root"
)
```

Replace the `uses: OWNER/BuildMarshal@…` step with
`- run: bash "$HOME/.local/opt/buildmarshal/ci/FULL_COMMIT_SHA/setup-ci.sh"`.
Both paths install all six commands under `RUNNER_TEMP`, run `buildmarshal
doctor` and add the verified bin directory to `GITHUB_PATH` for later
steps. Use command names so a hardcoded legacy path cannot bypass setup.
The job still needs the SDKs for the commands it runs.

Jobs on one host share the same pool when they use the same OS account
and absolute `BUILD_SLOT_DIR` (default `/tmp/build-slots`). Keep any host
limit file outside the job. Set `SIM_SLOT_DIR` to the same registry as
interactive callers for simulator work. Separate hosted VMs have independent
pools. To roll back, restore the previous workflow and its pinned revision.
No change to the runner service or login shell is needed.

## Preview repository settings

From a repository, `buildmarshal setup` detects JavaScript, Swift and Gradle manifests at the Git root. In a directory outside Git it checks the current directory. The preview shows the detected types and proposed files under `.buildmarshal/`. Use `buildmarshal setup --apply` to record the detected project types, or `buildmarshal setup --apply --slots 2` to record a project limit too. Existing slot settings are kept when `--slots` is omitted.

`buildmarshal doctor` prints the installed versions and paths, detected project types, required tools and build-pool status. Exit codes are 0 for a usable installation, 1 for a problem to fix and 64 for incorrect command usage. Set test targets, schemes and commands in the project or CI job.

```sh
python3 tests/buildmarshal-test.py -v
```

## Verify a fresh machine

To test side-by-side installation, follow the [bootstrap and rollback rehearsal](docs/bootstrap.md).

Check out the exact reviewed release commit before running the installer. On a new machine without the platform toolchains, use a temporary prefix first:

```sh
(
  set -e
  repo=$PWD
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  mkdir "$work/home" "$work/project"
  printf '{}\n' > "$work/project/package.json"
  python3 "$repo/install.py" --prefix "$work/tools" --version 0.1.0
  (
    cd "$work/project"
    export HOME="$work/home" BUILD_SLOT_DIR="$work/pool"
    export PATH="$work/tools/bin:/usr/bin:/bin"
    buildmarshal setup
    buildmarshal setup --apply --slots 1
    buildmarshal doctor
    build-slot printf '%s\n' 'BuildMarshal works'
    buildmarshal status --json
  )
  python3 "$repo/install.py" --prefix "$work/tools" --remove
)
```

The `Core CLI` workflow runs the install and capacity checks on macOS 26 and Ubuntu 24.04 and records the actual OS, Bash and Python versions in its logs. The fresh-install test constructs its own minimal Unix PATH and verifies two independent projects share a one-slot pool while installed commands run setup, doctor, status and removal. The core workflow needs Git, Bash, Python 3.9 or newer and standard Unix tools. Xcode, Android tools, simulated devices and coding-agent clients are optional for the core.

| Symptom | Check |
| --- | --- |
| The shell still runs a legacy command | Use `command -v build-slot` and check prefix order on `PATH`. |
| The installer reports an existing command | Choose a separate user prefix. Drain the pool before switching callers on a shared runner. |
| A job waits or the limit looks wrong | Run `buildmarshal status --json` and check the common `BUILD_SLOT_DIR` and adjacent runner limit file. |
| Diagnosis reports a dependency or path problem | Run `buildmarshal doctor` from the affected checkout using the same environment as CI. |

## Route Gradle checks

After installing core in a dedicated prefix, copy the optional Python 3.9+ command from the same checkout. Include `emulator-slot` only for instrumentation and configure its SDK and image as described above.

```sh
install -m 755 bin/buildmarshal-gradle "$prefix/bin/"
install -m 755 bin/emulator-slot "$prefix/bin/"
export PATH="$prefix/bin:$PATH"
```

From the Gradle project root, substitute your module and one fully qualified class or method.

```sh
buildmarshal-gradle unit :lib:core com.example.library.DraftTest
buildmarshal-gradle instrumentation :app 'com.example.app.DraftScreenTest#opensDraft'
```

- `unit` runs the module's `testDebugUnitTest --tests package.Class.method` through `build-slot ./gradlew`. Use this for JVM and Robolectric tests. Android compilation may require an SDK. No emulator lease is requested.
- `instrumentation` runs `connectedDebugAndroidTest` with the AndroidJUnitRunner class filter through `build-slot emulator-slot ./gradlew`. The lease sets `ANDROID_SERIAL`. Use a runner that honors this selection. Keep unrelated devices disconnected.
- For a test known to require hardware, use `physical` in place of `instrumentation`. This reports the requirement and exits before acquiring capacity. The caller supplies the classification.

Use a separate checkout per concurrent job, standard module directories and the default debug XML reports under `build/test-results/testDebugUnitTest` or `build/outputs/androidTest-results/connected/debug`. The wrapper must support Gradle's task-level `--rerun`. Missing, stale, skipped-only and unmatched reports fail the check. For parameterized methods with decorated names select the class. Send TERM to the command to cancel.

Build slots limit concurrent builds. For a job-specific worker limit and build cache, set `GRADLE_USER_HOME` to a job directory and put `org.gradle.workers.max=2` and `org.gradle.caching=true` on separate lines in its `gradle.properties`. Budget test forks separately. Dependencies and compilation outputs can still be reused while the selected test task reruns. The command leaves global defaults alone.

Run `python3 tests/gradle-routing-test.py -v` for the SDK-free route checks.

## Route targeted Swift tests

Run the installed `buildmarshal-swift` from the directory containing a trusted
`.buildmarshal/swift.json`. Use exact method IDs from `swift test list`. Set
`package` to the Swift package directory (defaults to the current directory).

```json
{
  "package": "Packages/Library",
  "routes": {
    "LibraryTests.Check/testA": "native",
    "LibraryTests.Proof/abc()": "native",
    "LibraryTests.Layout/size()": "standalone",
    "AppTests.Login/open()": "hosted",
    "AppTests.Graphics/render()": "device"
  },
  "runners": {
    "standalone": "./Scripts/ios-tests",
    "hosted": "./Scripts/host-tests",
    "device": "./Scripts/device-tests"
  }
}
```

```sh
buildmarshal-swift --preview LibraryTests.Check/testA 'LibraryTests.Layout/size()'
buildmarshal-swift --native-only LibraryTests.Check/testA 'LibraryTests.Proof/abc()'
buildmarshal-swift 'LibraryTests.Layout/size()'
buildmarshal-swift --hosted 'AppTests.Login/open()'
buildmarshal-swift --device 'AppTests.Graphics/render()'
```

Preview reads only configuration. Revalidate eligibility after dependency,
test or toolchain changes. Unknown methods and unsupported modes stop the
selection. Each route runs once under the installed sibling `build-slot`,
reusing an enclosing slot in the same pool. The first failure stops the run.
Native uses host SwiftPM's incremental `swift test` with an anchored filter.
Identity checks use Apple XCTest pass lines and Swift Testing xUnit reports
(verified on macOS with Swift 6.4). Missing, extra or skipped methods fail.
This checks methods only, without checking individual parameter values.

The optional iOS runners are project executables. Each receives three arguments
in order, the route, comma-separated methods, and a fresh output XML path.
For example, the standalone runner gets
`standalone 'LibraryTests.Layout/size()' /…/results.xml`. It must build for
the configured runtime and run without booting a device. Hosted runners supply
the required host app. Device runners acquire and release the project's lease.
Return nonzero on any failure, including unavailable destinations. On success
write xUnit cases with exact IDs, for example
`<testsuite><testcase classname="LibraryTests.Layout" name="size()"/></testsuite>`.
Report observed results, never echo the request as proof. BuildMarshal has no
automatic fallback. See the [standalone pilot steps](docs/pilot.md#standalone-ios).
Hosted and device checks used fakes.

Run `python3 tests/swift-routing-test.py -v` for the installed routing checks.
The native fixtures require macOS and Swift 6.

## Add project guidance for Codex and Claude Code

Install the pinned CLI on PATH first. From the unrelated project root run
the optional installer from the same reviewed checkout (Python 3.9+).

```sh
python3 "$BUILDMARSHAL_SOURCE/install-agents.py"          # preview both
python3 "$BUILDMARSHAL_SOURCE/install-agents.py" --apply
python3 "$BUILDMARSHAL_SOURCE/install-agents.py" --remove # preview removal
python3 "$BUILDMARSHAL_SOURCE/install-agents.py" --remove --apply
```

Append `--client codex` for AGENTS.md and .agents/skills/buildmarshal
or `--client claude` for CLAUDE.md and .claude/skills/buildmarshal.
Restart the client in the project and ask it to use the buildmarshal
skill. Both copy [one skill](skills/buildmarshal/SKILL.md). Repeat the
preview and apply from a new checkout to update. Keep local instructions
outside the generated marker and leave the copied skill unchanged.
Review the diff before committing. Removal leaves empty directories and
keeps the CLI installed.

Run `python3 tests/agents-test.py -v` for offline installation and prompt
checks. These exercise each instruction path and example CLI responses.
For live evaluation start fresh sessions in a disposable project for each
client, send the sample prompts in the test and compare transcripts to the
expected actions, including a single lease and observed counts. Offline
checks cannot establish model compliance.

## License

BuildMarshal is available under the [MIT License](LICENSE).
