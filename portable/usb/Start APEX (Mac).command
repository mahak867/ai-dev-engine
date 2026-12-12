#!/bin/bash
# APEX portable launcher for macOS. Double-click in Finder; no install needed.
cd "$(dirname "$0")" || exit 1
case "$(uname -m)" in arm64) PLAT=mac-arm64 ;; *) PLAT=mac-x64 ;; esac
# Files copied from the internet can carry Gatekeeper's quarantine flag; clear it
# on this stick's own runtime only, so the bundled Python and llama-server can run.
xattr -dr com.apple.quarantine "runtime/$PLAT" 2>/dev/null || true
chmod +x "runtime/$PLAT/python/bin/"* 2>/dev/null || true
find "runtime/$PLAT/llama" -name 'llama-server' -exec chmod +x {} + 2>/dev/null || true
PY="runtime/$PLAT/python/bin/python3"
if [ ! -e "$PY" ]; then
  echo "This stick has no $PLAT runtime yet. On a Mac with internet run:"
  echo "  python3 portable/prepare.py --dest \"$(pwd)\" --platforms $PLAT"
  exit 2
fi
exec "$PY" app/launch.py "$@"
