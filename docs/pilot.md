# Pilot in disposable checkouts

Compare an existing test command with its BuildMarshal equivalent before
migrating a job. Use the same checkout revision, toolchain and exact test
selection for both runs. Compare exit status and the observed test identities
and counts in fresh reports or logs. Record skips and failures. Separate cold
and incremental measurements when comparing timings.

## Set up an isolated pilot

From the reviewed BuildMarshal checkout, install into a fresh prefix and use
a one-slot pool outside the test checkouts. Provision each checkout's
dependencies and toolchain separately. Preserve its existing lint and other
required checks.

```sh
work=$(mktemp -d)
python3 install.py --prefix "$work/tools" --version "$(cat VERSION)"
install -m 755 bin/buildmarshal-gradle "$work/tools/bin/"
export PATH="$work/tools/bin:$PATH"
export BUILD_SLOT_DIR="$work/pool"
printf '1\n' > "$BUILD_SLOT_DIR.limit"
```

## SwiftPM

Run from the root of a disposable Swift package checkout. Substitute an exact
method ID from `swift test list`. This example assumes the package manifest
and the routing file are in the same checkout.

```sh
swift test --filter '^LibraryTests\.Drafts/save\(\)(/|$)' \
  --xunit-output "$work/direct.xml"

mkdir -p .buildmarshal
cat > .buildmarshal/swift.json <<'JSON'
{
  "routes": {
    "LibraryTests.Drafts/save()": "native"
  }
}
JSON
buildmarshal-swift --native-only 'LibraryTests.Drafts/save()'
```

Compare the direct test result with the router's reported selection. If your
job requires explicit SwiftPM flags that the router does not set, keep the
direct command with those flags and prefix it with `build-slot`.

## Standalone iOS

Use a compatible installed iOS runtime and a project runner that can execute
the selected method without booting a simulator. Compare the direct runner and
the [configured standalone route](../README.md#route-targeted-swift-tests) on
the same runtime. Have the adapter write xUnit from observed results and keep
one build lease. Disable any inner build lease in the adapter if the existing
runner acquires its own. If a rehearsal substitutes runtime discovery, validate
normal discovery separately before rollout.

## Gradle and web

Run the Gradle example from the directory containing `gradlew`. Substitute
your module and test method. Inspect the fresh JUnit XML after each command.

```sh
method=com.example.library.DraftTest.savesDraft
./gradlew :lib:core:testDebugUnitTest --tests "$method" --rerun
buildmarshal-gradle unit :lib:core "$method"
```

Run the Vitest example from the directory containing `package.json`.
Substitute your file and test name and compare the reported selection.

```sh
npm test -- tests/unit/draft.test.ts --project=unit --maxWorkers=1 -t 'saves a draft'
build-slot npm test -- tests/unit/draft.test.ts --project=unit --maxWorkers=1 -t 'saves a draft'
```

## Verify the shared budget and roll back

Set `FIRST_CHECKOUT` and `SECOND_CHECKOUT` to two absolute checkout paths in the
same pilot shell. Start a second payload while the first holds the only slot.

```sh
(cd "$FIRST_CHECKOUT" && build-slot sleep 15) &
holder=$!
sleep 1
(cd "$SECOND_CHECKOUT" && build-slot printf '%s\n' 'Second payload started') &
waiter=$!
sleep 2
buildmarshal status --json
wait "$holder"
wait "$waiter"
buildmarshal status --json
```

Look for one holder and one waiter before the first payload exits, then
confirm both lists empty and both jobs succeed. Migrate each job separately
after verifying its test selection. To roll back, restore the direct commands
and original job environment, remove any pilot routing files, and drain the
pilot pool before removing its dedicated prefix or changing its limit.
