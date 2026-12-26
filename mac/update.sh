#!/bin/sh
# Replace the installed menu bar app only when the download is signed by the
# same identity as the copy already installed. An unsigned update is refused.
set -eu
installed=${1:-"/Applications/Airlie Device.app"}
download=${2:-}
if [ -z "$download" ] || [ ! -d "$download" ]; then
  echo "usage: mac/update.sh [installed.app] downloaded.app" >&2
  exit 2
fi
if ! codesign --verify --deep --strict "$download"; then
  echo "refusing an update that is not signed" >&2
  exit 1
fi
if [ -d "$installed" ]; then
  codesign --verify --deep --strict "$installed"
  want=$(codesign -dv "$installed" 2>&1 | sed -n 's/^Authority=//p' | head -1)
  got=$(codesign -dv "$download" 2>&1 | sed -n 's/^Authority=//p' | head -1)
  if [ -z "$want" ] || [ "$want" != "$got" ]; then
    echo "refusing an update signed by a different identity" >&2
    exit 1
  fi
fi
rm -rf "$installed"
ditto "$download" "$installed"
