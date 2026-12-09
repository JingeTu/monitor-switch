# State machine and test paths

This document describes the states Monitor Switch reconciles and the operation
paths that were tested. The central rule is:

> **The monitor input is the source of truth. The state file only records it.**
> Whenever the input is readable, the layout is forced to match it.

## State variables

| Variable | Values | Meaning |
|---|---|---|
| `I` | `L` / `M` / `U` | Actual monitor input: Linux, macOS, or unknown |
| `Y` | `MX` / `MM` / `M?` | Mac layout: extended, mirrored, or external inactive |
| `P` | `A` / `S` | Linux host: awake/SSH-ready, or asleep/unreachable |

`U` is used when neither the Linux DDC read nor the Mac `m1ddc` read succeeds.
In that case the last state file is shown with `stale: true`; no layout is
changed blindly.

## Invariants

1. **`I = L` and `P = A`**
   - Mac layout should be `MM` (mirrored) so the menu bar toggle stays on the
     built-in display.
   - The bounded `caffeinate` is stopped.
   - The Linux `~/.no-auto-sleep` marker is present, if configured.
   - Synergy may be on.

2. **`I = M`**
   - Mac layout should be `MX` (extended, external main).
   - A bounded `caffeinate` (1 minute) is present right after an explicit
     switch only; the reconcile leaves air's panel to macOS's own timer.
   - The Linux marker is removed.
   - Synergy is off.

3. **`I = U`**
   - No layout or state change. Report `stale: true`.

4. **`P = S` and `I` cannot be read**
   - If `Y = MM` and Linux is unreachable, the monitor has almost certainly
     auto-scanned to macOS. This is the recovery case: treat it as `I = M`.
   - If `Y = MX`, do not re-mirror on a stale Linux DDC value. A later explicit
     `mac` action or a readable input decides.

## The failure this fixes

Before the fix, a mirrored external display reported `active=0`, and the
restore helper used stale CoreGraphics display IDs from the saved layout.
The helper still returned success because it only checked the final
`CGCompleteDisplayConfiguration` call. Result:

```text
L + MM + Linux sleeps
  -> monitor auto-scans to M
  -> Mac is still MM (mirrored, 1440x900)
  -> restore returns "success" but unmirror failed
  -> state file is written as M
  -> status sees M and never repairs it
```

The new helper uses the **current** display IDs, checks every configuration
step, waits for the external display when needed, and verifies the final
`mirrored` state. The CGI now reads that state back instead of trusting the
exit code.

## Operation paths

| # | Start state | Operation | Expected result |
|---|---|---|---|
| 1 | `L + MX`, Linux awake | `status` | Reports `L`; no layout side effect |
| 2 | `L + MM`, Linux awake | `status` | Reports `L`; no layout side effect |
| 3 | `L + MX`, Linux awake | `action=linux` | Input stays `L`; Mac becomes `MM`; state `L` |
| 4 | `L + MM`, Linux awake | `action=mac` | Input becomes `M`; layout becomes `MX`; state `M` |
| 5 | `L + MM`, Linux asleep | `action=mac` | Linux DDC unavailable, Mac is mirrored: infer `M`, restore `MX`, state `M` |
| 6 | `L + MM`, Linux sleeps while displayed | Monitor auto-scans to `M` | Reconcile infers `M`, restores `MX`, state `M` |
| 7 | `L + MM`, Linux powers off | Same as 6 | Same as 6 |
| 8 | `L + MM`, Linux powers off, monitor does not auto-scan | Reconcile sees `L` but Linux is down | Does **not** re-mirror; state `L`; an explicit `mac` action switches the input |
| 9 | `M + MX`, Linux asleep | `status` | Reports `M`, `stale: false` |
| 10 | `M + MM`, Linux asleep | `action=reconcile` | Restores `MX`, state `M` |
| 11 | `M + MM`, Linux asleep | Menu bar "Repair Display Layout" | Same as 10 |
| 12 | `M + MM`, Linux asleep | Page "Repair display layout" | Same as 10 |
| 13 | `M + MM`, Linux asleep | Cron `monitor-reconcile` | Same as 10 |
| 14 | `M + MX`, Linux asleep | `action=linux` | Wakes Linux, mirrors Mac, switches input `L` |
| 15 | `M + MX`, Linux wake | `status` | Stays `M`; does not switch input automatically |
| 16 | Any | Two switches at once | Lock: one succeeds, the other returns "busy"; next reconcile repairs |
| 17 | Any | Mac reboot, layout file missing | Restore uses current mode/bounds; layout still returns to extended |
| 18 | `L + MM`, Linux awake | Mac display sleeps | Layout remains `MM`; state `L`; no forced wake |

## Why `action=mac` accepts a mirror without a DDC read

`m1ddc` needs an active external display. A mirrored external display reports
`ext_active=0`, so `m1ddc` fails with "Could not find a suitable external
display". If the Linux host is unreachable and the Mac is mirrored, the monitor
has no other live input; the only sensible interpretation is that it
auto-scanned to macOS. The CGI accepts that state and restores the extended
layout.

The same inference is used in:

- `status`
- `action=mac`
- `action=reconcile`
- the 2-minute cron watchdog
- the menu bar app's launch/screen-change reconcile
- optional sleep/poweroff helper hooks on the router

## Test evidence (live hardware)

- Mirror with a deliberately corrupted saved display ID (99): the new helper
  ignored the stale ID, unmirrored, applied 5120x2880, and returned 0.
- Switch to Linux, then `systemctl suspend` on Linux: monitor auto-scanned to
  macOS, Mac was still mirrored; `reconcile` restored extended and wrote
  `mac 0x12`.
- `action=mac` in the same mirrored/offline-Linux state returned success and
  restored extended.
- Menu bar app: mirroring the display triggered `action reconcile` and restored
  extended.
- Router cron: `monitor-switch: action=reconcile` every 2 minutes.
- sleep helper hook: the reconcile log appeared about 6 seconds after suspend.
