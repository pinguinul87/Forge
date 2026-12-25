#!/usr/bin/env bash
# Install the agent into a local virtual environment, then configure it.
# Safe to run again. Options are passed on, for example: ./setup.sh --yes --client codex
set -euo pipefail
cd "$(dirname "$0")"

supported='import sys; sys.exit(not (3, 11) <= sys.version_info[:2])'

python=""
for candidate in python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$candidate" >/dev/null && "$candidate" -c "$supported" 2>/dev/null; then
    python="$candidate"
    break
  fi
done
if [ -z "$python" ]; then
  echo "Python 3.11 or newer is required. See https://www.python.org/downloads/" >&2
  exit 1
fi

if ! .venv/bin/python -c "$supported" 2>/dev/null; then
  echo "Creating .venv with $("$python" --version)"
  "$python" -m venv --clear .venv
fi

echo "Installing pinned dependencies"
pip=(.venv/bin/python -m pip --disable-pip-version-check --quiet)
"${pip[@]}" install --require-hashes --requirement requirements.lock
"${pip[@]}" install --no-deps --no-build-isolation --editable .

exec .venv/bin/platform-agent setup "$@"
