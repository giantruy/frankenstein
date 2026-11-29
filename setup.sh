#!/usr/bin/env sh
# Frankenstein setup guide for macOS, Linux and Raspberry Pi OS:  ./setup.sh   (options are passed on,
# e.g. ./setup.sh --answers setup-answers.json)
cd "$(dirname "$0")"
for p in python3 python; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
    exec "$p" setup.py "$@"
  fi
done
echo "Python 3.9+ is needed:"
echo "  macOS:              brew install python   (or https://www.python.org/downloads/)"
echo "  Debian / Ubuntu / Pi: sudo apt install -y python3 python3-venv"
exit 1
