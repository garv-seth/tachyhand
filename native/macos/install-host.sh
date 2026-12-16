#!/bin/bash
# Installs the stable TCC host app (once) and refreshes the worker library (every build).
# Grant Accessibility to "Tachyhand" once; rebuilding the library keeps the grant.
set -euo pipefail
cd "$(dirname "$0")"
APP="$HOME/Applications/Tachyhand.app"
SUPPORT="$HOME/Library/Application Support/Tachyhand"
swift build -c release >/tmp/odbuild.log 2>&1 || { cat /tmp/odbuild.log; exit 1; }
mkdir -p "$SUPPORT"
cp .build/release/libTachyKit.dylib "$SUPPORT/libTachyKit.dylib.tmp"
mv -f "$SUPPORT/libTachyKit.dylib.tmp" "$SUPPORT/libTachyKit.dylib"
if [[ ! -x "$APP/Contents/MacOS/tachyhost" || "${1:-}" == "--reinstall-host" ]]; then
  mkdir -p "$APP/Contents/MacOS"
  cp .build/release/tachyhost "$APP/Contents/MacOS/tachyhost"
  cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>dev.tachyhand.host</string>
  <key>CFBundleName</key><string>Tachyhand</string>
  <key>CFBundleExecutable</key><string>tachyhost</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>LSUIElement</key><true/>
  <key>NSAccessibilityUsageDescription</key><string>Tachyhand reads and operates app UI for computer-use tasks you start.</string>
  <key>NSMicrophoneUsageDescription</key><string>Tachyhand listens for your spoken commands, transcribed on this Mac.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Tachyhand turns your speech into commands on-device.</string>
</dict></plist>
PLIST
  codesign --force --sign - --identifier dev.tachyhand.host "$APP"
  echo "installed host: $APP (grant it Accessibility once)"
fi
echo "kit: $SUPPORT/libTachyKit.dylib"
