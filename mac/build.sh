#!/bin/sh
# Build the menu bar app. Signing and notarization run only when the operator
# supplies an identity; this script never contains one.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
out="$root/mac/build/Airlie Device.app"
rm -rf "$out"
mkdir -p "$out/Contents/MacOS"
swiftc -O -o "$out/Contents/MacOS/AirlieDevice" "$root/mac/AirlieDevice/main.swift" -framework AppKit
cp "$root/mac/Info.plist" "$out/Contents/Info.plist"
if [ -n "${AIRLIE_SIGN_IDENTITY:-}" ]; then
  codesign --force --options runtime --sign "$AIRLIE_SIGN_IDENTITY" "$out"
fi
if [ -n "${AIRLIE_NOTARY_PROFILE:-}" ]; then
  ditto -c -k --keepParent "$out" "$root/mac/build/AirlieDevice.zip"
  xcrun notarytool submit "$root/mac/build/AirlieDevice.zip" --keychain-profile "$AIRLIE_NOTARY_PROFILE" --wait
  xcrun stapler staple "$out"
fi
echo "$out"
