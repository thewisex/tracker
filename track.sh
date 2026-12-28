#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TRACKER_GUI="${SCRIPT_DIR}/tracker_gui.py"

if [[ ! -f "$TRACKER_GUI" ]]; then
  printf 'Error: tracker GUI not found: %s\n' "$TRACKER_GUI" >&2
  exit 1
fi

exec python3 "$TRACKER_GUI" "$@"
