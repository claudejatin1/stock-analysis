#!/usr/bin/env bash
# Starts MarketLab.  ./start.sh --demo  uses labelled sample data. See start.py for what it does.
cd "$(dirname "$0")" || exit 1
for c in python3.13 python3.12 python3.14 python3.11 python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(not (3, 11) <= sys.version_info[:2] <= (3, 14))' 2>/dev/null; then
        exec "$c" start.py "$@"
    fi
done
echo "MarketLab needs Python 3.11, 3.12, 3.13 or 3.14. Install one from https://www.python.org/downloads/"
exit 1
