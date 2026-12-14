#!/bin/sh
# Starts APEX online on 0.0.0.0:7860. The secrets come from the Space settings.
set -eu
if [ -z "${APEX_API_TOKEN:-}" ]; then
  echo "APEX_API_TOKEN is not set. Add it as a secret of this Space (see docs/online.md);" >&2
  echo "the online version will not start without a login token." >&2
  exit 1
fi
if [ -z "${GROQ_API_KEY:-}" ]; then
  echo "Warning: GROQ_API_KEY is not set, so APEX has no cloud model to use. Add it as a secret of this Space." >&2
fi
exec python -m apex serve --host 0.0.0.0 --port 7860
