#!/usr/bin/env bash
# Double-click this in Finder to open the release desk on a Mac (docs/32-updates.md, "The release desk"). A
# Terminal window opens and shows what it is doing; the desk opens in your browser. Closing that window, or the
# desk's own Close button, stops it. (The first time, macOS may ask whether to open it: Control-click it, choose
# Open, then Open again.)
cd "$(dirname "$0")"
PYTHON=python3
for candidate in /Library/Frameworks/Python.framework/Versions/Current/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if [ -x "$candidate" ]; then PYTHON="$candidate"; break; fi
done
# gh from Homebrew, when Finder starts this without Homebrew's folders on the PATH
export PATH="$HOME/.companion-tools/bin:$PATH:/opt/homebrew/bin:/usr/local/bin"
"$PYTHON" desk.py "$@"
status=$?
if [ $status -ne 0 ]; then
  echo
  echo "The release desk stopped with a problem (shown above). Press Return to close this window."
  read -r _
fi
exit $status
