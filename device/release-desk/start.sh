#!/bin/sh
# Opens the release desk on Linux (docs/32-updates.md, "The release desk"): run it, or double-click it in a file
# manager that runs scripts. The desk opens in your browser; Ctrl+C here, or its own Close button, stops it.
cd "$(dirname "$0")" || exit 1
exec python3 desk.py "$@"
