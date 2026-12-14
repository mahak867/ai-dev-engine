#!/bin/bash
# APEX for macOS without keeping a Terminal window open: starts in the background, then this
# window can be closed. Close the APEX panel to stop it. Messages go to data/logs/launcher.log.
cd "$(dirname "$0")" || exit 1
case "$(uname -m)" in arm64) PLAT=mac-arm64 ;; *) PLAT=mac-x64 ;; esac
xattr -dr com.apple.quarantine "runtime/$PLAT" 2>/dev/null || true
chmod +x "runtime/$PLAT/python/bin/"* 2>/dev/null || true
find "runtime/$PLAT/llama" -name 'llama-server' -exec chmod +x {} + 2>/dev/null || true
PY="runtime/$PLAT/python/bin/python3"
if [ ! -e "$PY" ]; then
  echo "This stick has no $PLAT runtime yet. On a Mac with internet run:"
  echo "  python3 portable/prepare.py --dest \"$(pwd)\" --platforms $PLAT"
  exit 2
fi
nohup "$PY" app/launch.py --no-console "$@" >/dev/null 2>&1 &
echo "APEX is starting in the background. You can close this window."
