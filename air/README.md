# Air-side Deskflow 1.27 server

The CGI's optional Synergy integration expects a LaunchAgent on the Mac that
starts a keyboard/mouse sharing server on port 24800, and starts `synergyc`
on the Linux host. This directory contains a tested server setup built on
**Deskflow 1.27**, the maintained Synergy 1.x fork.

## Why Deskflow 1.27

- Homebrew's `synergy-core` formula is deprecated and pinned at 1.22.2
  (Deskflow 1.26).
- Deskflow 1.27 fixes the key-repeat protocol bug that breaks Synergy 1.8.8
  clients (protocol 1.6). Servers up to 1.26 send
  `DKRP%2i%2i%2i%2i%s` (four integers plus a language string); 1.8.8 parses
  only `DKRP%2i%2i%2i%2i`, so the leftover string desynchronizes the stream
  and the client disconnects. Holding a key therefore kicked control back to
  the Mac. Deskflow 1.27 sends the language-less form to 1.1–1.7 clients.
- The 1.27 config schema differs from 1.22: screens are declared in the
  settings file as `computer_<name>/name` groups, the text config keeps only
  `section: links`, and `protocol = synergy` must be set explicitly (the
  default is `barrier`).

## Files

| File | Purpose |
|---|---|
| `Deskflow.conf.example` | Core settings (QSettings INI) |
| `deskflow-server.conf.example` | Link/layout text config |
| `com.example.monitorswitch.synergy-server.plist.example` | LaunchAgent template (`__HOME__` placeholder) |

## Install

1. Install Deskflow 1.27.0 (macOS DMG from the Deskflow releases) into
   `/Applications`.
2. Choose the Mac and Linux screen names; they must match in both config files.
3. Create `~/Library/Deskflow/Deskflow.conf` from `Deskflow.conf.example`,
   replacing `__HOME__`, `__MAC_NAME__`, and `__LINUX_NAME__` everywhere
   (including the `[computer_...]` groups).
4. Create `~/Library/Deskflow/deskflow-server.conf` from
   `deskflow-server.conf.example`, replacing the same placeholders.
5. Create
   `~/Library/LaunchAgents/com.example.monitorswitch.synergy-server.plist`
   from the plist example, replacing `__HOME__`. The label and plist path must
   match the CGI; if your CGI uses another label (the deployed example uses
   `com.monitor.synergy-server`), keep both sides in sync.
6. Load and start it:

   ```sh
   launchctl bootout gui/$(id -u)/com.example.monitorswitch.synergy-server 2>/dev/null
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.monitorswitch.synergy-server.plist
   launchctl kickstart -k gui/$(id -u)/com.example.monitorswitch.synergy-server
   ```

7. Grant **Accessibility** to **Deskflow.app** in System Settings → Privacy &
   Security → Accessibility.

   On macOS 26 a launchd-started `deskflow-core` is attributed to the app
   bundle (`org.deskflow.deskflow`), not to the inner executable. Adding only
   `Deskflow.app/Contents/MacOS/deskflow-core` does not work for the launchd
   job. Running the core from a terminal can appear to work because it
   inherits the terminal's Accessibility grant, which makes this easy to
   misdiagnose.

## Layout

The text config is a plain Synergy link table. Intervals are percentages of
an edge and map the source edge to the destination edge:

```text
section: links
	Mac:
		right = Linux
	Linux:
		left = Mac
end
```

For a vertical layout with left edges aligned (Mac 1440 px wide, Linux
3840 px wide):

```text
section: links
	Mac:
		up(0,100) = Linux(0,37.5)
	Linux:
		down(0,37.5) = Mac(0,100)
end
```

This maps the Mac's full top edge onto the left 1440 px of Linux's bottom
edge; x is preserved. A source interval can also be restricted, e.g.
`up(0,75) = Linux(0,28.125)` blocks the right 25% of the Mac's top edge (handy
for a corner hot zone), while `down(0,37.5) = Mac(0,100)` keeps the return
path.

## Known issue: macOS TIS concurrency abort

Deskflow 1.27 can abort (`SIGABRT`) when a screen switch coincides with an
input-source change: `OSXKeyState::pollActiveGroup()` calls TIS from the
event thread while AppKit calls TIS on the main thread. Upstream:
[deskflow#10136](https://github.com/deskflow/deskflow/issues/10136),
[deskflow#10327](https://github.com/deskflow/deskflow/pull/10327) (unmerged as
of 1.27.0). The plist example sets `KeepAlive` with `SuccessfulExit=false`, so
launchd restarts the core after an abort; the Linux client reconnects within
seconds.

## Optional: three-finger workspace swipe

`h-workspace-swipe/` is a small Objective-C tool that detects three-finger
vertical swipes on the Mac trackpad and routes them by the active screen:

- **Linux active**: workspace up/down (`Ctrl+Alt+Up/Down`) via the Deskflow
  server.
- **Mac active**: Mission Control / App Exposé (`Ctrl+Up` / `Ctrl+Down`),
  matching the native gesture.

The active screen is read from the Deskflow server log; if it cannot be
determined, the tool never sends workspace keys to the Linux host. The native
three-finger vertical gesture is disabled so the two behaviors cannot fire at
once. See [`h-workspace-swipe/README.md`](h-workspace-swipe/README.md) for the
build, install, Accessibility permission, and rollback steps.

## Verify

```sh
launchctl print gui/$(id -u)/com.example.monitorswitch.synergy-server | grep -E 'state|pid'
netstat -an | grep '24800.*LISTEN'
# on the Linux host:
pgrep -x synergyc
```
