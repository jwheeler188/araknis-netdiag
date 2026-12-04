#!/bin/bash
# Run:  bash start-linux.sh   (installs the first time, then starts the Araknis Network Diagnostic)
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
  echo "Python 3.8 or newer is needed. On Ubuntu/Debian:  sudo apt install python3 python3-venv python3-pip"
  exit 1
fi
python3 installer/bootstrap.py "$@"
