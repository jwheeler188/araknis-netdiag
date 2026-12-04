#!/bin/bash
# Double-click this file to install (first time) and start the Araknis Network Diagnostic.
cd "$(dirname "$0")" || exit 1
clear
PY=""
for c in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /usr/bin/python3; do
  p="$(command -v "$c" 2>/dev/null)" || continue
  # /usr/bin/python3 is only a placeholder until Apple's Command Line Tools are installed
  if [ "$p" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then continue; fi
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3 isn't installed on this Mac (version 3.8 or newer is needed)."
  echo
  echo "1. Download the macOS installer from https://www.python.org/downloads/macos/"
  echo "2. Install it, then double-click this file again."
  echo
  open "https://www.python.org/downloads/macos/" 2>/dev/null
  read -r -p "Press Enter to close ..."
  exit 1
fi
"$PY" installer/bootstrap.py "$@"
echo
read -r -p "Press Enter to close this window ..."
