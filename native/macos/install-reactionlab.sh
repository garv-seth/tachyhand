#!/bin/bash
# Builds ReactionLab.app (a local benchmark fixture app; no network, no data access).
set -euo pipefail
cd "$(dirname "$0")"
swift build -c release --product reactionlab >/tmp/odrl.log 2>&1 || { cat /tmp/odrl.log; exit 1; }
APP="$HOME/Applications/ReactionLab.app"
mkdir -p "$APP/Contents/MacOS"
cp .build/release/reactionlab "$APP/Contents/MacOS/reactionlab"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>dev.tachyhand.reactionlab</string>
  <key>CFBundleName</key><string>ReactionLab</string>
  <key>CFBundleExecutable</key><string>reactionlab</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
PLIST
codesign --force --sign - "$APP" 2>/dev/null
echo "$APP"
