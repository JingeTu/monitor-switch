#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p build
clang -fobjc-arc -O2 -Wall -Wextra \
    -o build/h-workspace-swipe main.m \
    -framework Foundation \
    -framework CoreGraphics \
    -framework ApplicationServices \
    -ldl
codesign --force --sign - build/h-workspace-swipe
echo "built $(pwd)/build/h-workspace-swipe"
