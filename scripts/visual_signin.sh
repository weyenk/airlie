#!/bin/sh
# Sign an agent-browser session into a running `airlie serve` without typing the key by hand.
#
# The web app reads its key from localStorage under `airlie.key` (web/src/api/index.ts), so a session
# that holds that key is signed in. This puts it there from the environment or bridge.env, and never
# prints the key: the shell tool's output is captured, and a key in stdout is a key in the transcript.
#
#   scripts/visual_signin.sh --session airlie-check [--url http://127.0.0.1:8090]
#
# Run it once per named session, after `agent-browser --session NAME open <url>` and before the checks.
# Exits 1 when agent-browser is absent or the serve is not answering, so a caller cannot report a
# verification it did not run.
set -eu

SESSION=""
URL="${AIRLIE_SERVE_URL:-http://127.0.0.1:8090}"

while [ $# -gt 0 ]; do
  case "$1" in
    --session) SESSION="${2:-}"; shift 2 ;;
    --url)     URL="${2:-}";     shift 2 ;;
    *)         echo "visual_signin: unknown argument '$1'" >&2; exit 2 ;;
  esac
done

if [ -z "$SESSION" ]; then
  echo "usage: visual_signin.sh --session NAME [--url URL]" >&2
  exit 2
fi

if ! command -v agent-browser >/dev/null 2>&1; then
  echo "visual_signin: agent-browser is not installed; cannot verify in a browser" >&2
  exit 1
fi

# The key: the environment first, then the file `airlie serve` writes on every start.
KEY="${AIRLIE_SERVE_API_KEY:-}"
if [ -z "$KEY" ]; then
  BRIDGE="${AIRLIE_BRIDGE_ENV:-$HOME/.config/airlie/bridge.env}"
  if [ -f "$BRIDGE" ]; then
    KEY=$(sed -n 's/^AIRLIE_SERVE_API_KEY=//p' "$BRIDGE" | head -1)
  fi
fi
if [ -z "$KEY" ]; then
  echo "visual_signin: no key found. Set AIRLIE_SERVE_API_KEY or write $HOME/.config/airlie/bridge.env" >&2
  exit 1
fi

# The serve must answer before a session is signed into it: a sign-in against a dead port produces a
# signed-out page, and the checks that follow would fail for a reason that looks like a bug in the app.
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$URL/v1/agents" -H "Authorization: Bearer $KEY" || echo 000)
case "$CODE" in
  200) ;;
  401) echo "visual_signin: $URL answered 401; the key is not the one this serve runs with" >&2; exit 1 ;;
  *)   echo "visual_signin: $URL/v1/agents answered $CODE; is 'task serve' running?" >&2; exit 1 ;;
esac

agent-browser --session "$SESSION" storage local set airlie.key "$KEY" >/dev/null
agent-browser --session "$SESSION" open "$URL" >/dev/null

echo "visual_signin: session '$SESSION' is signed in to $URL (key not printed)"