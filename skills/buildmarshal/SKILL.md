---
name: buildmarshal
description: Set up BuildMarshal, build a project, run targeted tests, diagnose failures, optimise shared builds or check tool health with doctor.
---

Use the project's trusted developer or CI commands and the installed CLI.

- **Setup** — Run `buildmarshal setup` at the repository root to preview.
  Apply approved settings with `buildmarshal setup --apply --slots 2` (example
  limit). Keep the runner's shared absolute BUILD_SLOT_DIR.
- **Doctor** — Check `command -v buildmarshal build-slot`, run
  `buildmarshal doctor` and check the project's runner separately. For missing
  tools, stop the affected work, name the dependency and suggest restoring
  the pinned installation or PATH. Never silently bypass the wrapper.
- **Build** — Wrap a plain command once, e.g. `build-slot swift build`.
  Never nest leases. Use already wrapped scripts directly. Inside an existing
  lease run the plain payload. For a self-leasing workflow start outside
  the lease or stop and explain the conflict.
- **Test** — Keep filters grouped in one command. With a trusted
  `.buildmarshal/swift.json`, run
  `buildmarshal-swift --preview 'Lib.Check/testA' 'Lib.Check/testB'`
  then `buildmarshal-swift --native-only 'Lib.Check/testA' 'Lib.Check/testB'`
  for confirmed host methods. Substitute exact requested IDs. This CLI
  acquires its own slot. For Vitest use e.g.
  `build-slot npm test -- a.test.ts b.test.ts --maxWorkers=1`.
  For unsupported platforms or routes, stop and report the gap. Never
  broaden filters, switch destinations or start devices as a fallback.
- **Diagnose** — Run `buildmarshal status --json`. Conflicting limits use
  the minimum of the host limit, BUILD_SLOTS and .buildmarshal/slots.
  Inspect holders and waiters before retrying. Keep command logs private.
- **Optimise** — Reduce runner workers under contention. For compatible
  Xcode builds preview `buildmarshal xcode-cache-config`, use a shared
  compilation cache and separate DerivedData per checkout. Check for
  cache hits and changed source paths before adopting.

Report the command, exit status, actual passed/executed test counts from
runner output, failures, skips and coverage gaps. If counts are unavailable
say so. Requested filters, zero matches and previews never prove a pass.
