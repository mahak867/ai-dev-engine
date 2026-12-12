#!/bin/sh
# APEX portable launcher for Linux: ./start-apex.sh  (or: sh start-apex.sh)
cd "$(dirname "$0")" || exit 1
case "$(uname -m)" in aarch64|arm64) PLAT=linux-arm64 ;; *) PLAT=linux-x64 ;; esac
chmod +x "runtime/$PLAT/python/bin/"* 2>/dev/null || true
find "runtime/$PLAT/llama" -name 'llama-server' -exec chmod +x {} + 2>/dev/null || true
PY="runtime/$PLAT/python/bin/python3"
if [ ! -e "$PY" ]; then
  echo "This stick has no $PLAT runtime yet. On a machine with internet run:"
  echo "  python3 portable/prepare.py --dest \"$(pwd)\" --platforms $PLAT"
  exit 2
fi
exec "$PY" app/launch.py "$@"
