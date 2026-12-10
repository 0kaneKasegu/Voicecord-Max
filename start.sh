#!/bin/sh
# Starts Voicecord Max on macOS and Linux. The first run sets everything up and asks for your
# settings. Any arguments are passed on: ./start.sh --setup
cd "$(dirname "$0")" || exit 1
for python in python3 python; do
    if command -v "$python" >/dev/null 2>&1; then
        exec "$python" run.py "$@"
    fi
done
echo "Python 3.11 or newer is needed: https://www.python.org/downloads/" >&2
exit 1
