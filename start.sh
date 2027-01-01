#!/usr/bin/env bash
# Installs the bot on first run, asks for the Discord token, then starts it.
# Run it again at any time: after an update, it also refreshes the dependencies.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 13))' 2>/dev/null; then
  echo "Python 3.13 or newer is required." >&2
  exit 1
fi

if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  echo "Creating the Python environment..."
  python3 -m venv --clear .venv || { echo "On Debian or Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
fi
echo "Checking the dependencies..."
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

if [ ! -f secrets.json ]; then
  read -rsp "Discord bot token (hidden while you type): " token
  echo
  [ -n "$token" ] || { echo "No token given." >&2; exit 1; }
  # Only the current user may read the file; the token goes through stdin, never a command line.
  (umask 077; printf '%s' "$token" | .venv/bin/python -c \
    'import json, sys; json.dump({"discord_bot_token": sys.stdin.read().strip()}, open("secrets.json", "w"))')
  echo "Token saved in secrets.json."
fi

exec .venv/bin/python commande_ai.py
