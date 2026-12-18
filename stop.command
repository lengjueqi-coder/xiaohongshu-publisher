#!/bin/zsh
set -eu
cd "$(dirname "$0")"
exec "$PWD/.venv/bin/python" -B app/lifecycle.py stop
