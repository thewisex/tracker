#!/usr/bin/env bash
set -euo pipefail

AUTOSTART_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
GNOME_EXTENSION_UUID="kali-usage-tracker@local"
GNOME_EXTENSION_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/gnome-shell/extensions/${GNOME_EXTENSION_UUID}"

rm -f -- "${AUTOSTART_DIR}/kali-usage-tracker.desktop"
rm -f -- "${APPLICATIONS_DIR}/kali-usage-tracker.desktop"
if [[ -d "$GNOME_EXTENSION_DIR" ]]; then
  if command -v gnome-extensions >/dev/null 2>&1 &&
    gnome-extensions list --enabled | grep -Fxq "$GNOME_EXTENSION_UUID"; then
    gnome-extensions disable "$GNOME_EXTENSION_UUID"
  fi
  if command -v gsettings >/dev/null 2>&1; then
    enabled_extensions="$(gsettings get org.gnome.shell enabled-extensions)"
    updated_extensions="$(python3 -c '
import ast
import sys
extensions = ast.literal_eval(sys.argv[1])
if not isinstance(extensions, list) or not all(isinstance(item, str) for item in extensions):
    raise SystemExit("GNOME enabled-extensions setting is not a string array")
extensions = [item for item in extensions if item != sys.argv[2]]
print("[" + ", ".join(repr(item) for item in extensions) + "]")
' "$enabled_extensions" "$GNOME_EXTENSION_UUID")"
    gsettings set org.gnome.shell enabled-extensions "$updated_extensions"
  fi
  rm -rf -- "$GNOME_EXTENSION_DIR"
fi
printf 'Removed the Kali Usage Tracker launchers and GNOME extension. Activity data was not deleted.\n'
