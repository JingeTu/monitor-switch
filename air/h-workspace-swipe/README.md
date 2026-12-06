# h-workspace-swipe

Three-finger vertical swipes on the Mac trackpad, routed by the active
Synergy/Deskflow screen:

- **H active**: swipe up → H workspace up (`Ctrl+Alt+Up`), swipe down → H
  workspace down (`Ctrl+Alt+Down`), injected through Synergy.
- **air active**: swipe up → Mission Control (`Ctrl+Up`), swipe down →
  App Exposé (`Ctrl+Down`), matching the old native gesture.

The active screen is read from `/tmp/synergy-server.out`: after the most
recent `starting core`, the last `switch from "A" to "B"` decides. No switch
since start means the Mac is active. If the log is missing or unparseable the
tool falls back to air and never switches H by accident.

The tool reads trackpad contacts through `MultitouchSupport.framework`
(no permission needed) and posts key events with a HID-system event source.
Posting events requires **Accessibility** permission for the binary.

## Build

```sh
./build.sh
```

## Install

```sh
BIN="$HOME/.local/bin/h-workspace-swipe"
mkdir -p "$(dirname "$BIN")"
cp build/h-workspace-swipe "$BIN"
codesign --force --sign - "$BIN"
sed -e "s#__BIN__#$BIN#g" -e "s#__HOME__#$HOME#g" \
    com.tujinge.hworkspaceswipe.plist > "$HOME/Library/LaunchAgents/com.tujinge.hworkspaceswipe.plist"
launchctl bootout gui/$(id -u)/com.tujinge.hworkspaceswipe 2>/dev/null || true
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.tujinge.hworkspaceswipe.plist"
launchctl kickstart -k gui/$(id -u)/com.tujinge.hworkspaceswipe
```

Grant Accessibility to `$BIN` in System Settings → Privacy & Security →
Accessibility (use `⌘⇧G` in the file picker to enter the path).

Disable the native three-finger vertical gesture, otherwise it also fires
Mission Control while H is active:

```sh
defaults write com.apple.AppleMultitouchTrackpad TrackpadThreeFingerVertSwipeGesture -int 0
```

## Check

```sh
tail -f /tmp/h-workspace-swipe.log
"$HOME/.local/bin/h-workspace-swipe" --status
```

Log lines look like:

```
[...] starting air=MacBookAir.lan devices=1 trusted=1
[...] gesture active=H dy=+0.380 dx=+0.097 dur=0.34 action=workspace-up
[...] gesture active=air dy=+0.31 dx=+0.02 dur=0.20 action=mission-control
```

## Rollback

```sh
launchctl bootout gui/$(id -u)/com.tujinge.hworkspaceswipe
rm -f "$HOME/Library/LaunchAgents/com.tujinge.hworkspaceswipe.plist"
defaults write com.apple.AppleMultitouchTrackpad TrackpadThreeFingerVertSwipeGesture -int 2
```
