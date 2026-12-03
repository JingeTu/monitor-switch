#!/bin/sh
set -eu
cd "$(dirname "$0")"

APP=MonitorSwitch.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"

clang -fobjc-arc -fblocks -framework AppKit -framework Foundation \
    MonitorSwitch.m -o "$APP/Contents/MacOS/MonitorSwitch"
clang -framework ApplicationServices displaylayout.c -o displaylayout
cp Info.plist "$APP/Contents/Info.plist"

codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true

echo "Built $APP and displaylayout"
