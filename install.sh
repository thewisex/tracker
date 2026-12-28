#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TRACK_SCRIPT="${SCRIPT_DIR}/track.sh"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/autostart"
APPLICATIONS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
GNOME_EXTENSION_UUID="kali-usage-tracker@local"
GNOME_EXTENSION_SOURCE="${SCRIPT_DIR}/gnome-extension"
GNOME_EXTENSION_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/gnome-shell/extensions/${GNOME_EXTENSION_UUID}"

install_launcher() {
  local destination="$1"
  local name="$2"
  local autostart="$3"
  mkdir -p -- "$(dirname -- "$destination")"
  cat > "$destination" <<EOF
[Desktop Entry]
Type=Application
Name=${name}
Comment=Track focused applications and browser domains locally
Exec="${TRACK_SCRIPT}"
Terminal=false
Categories=Utility;
EOF
  if [[ "$autostart" == "yes" ]]; then
    printf 'X-GNOME-Autostart-enabled=true\n' >> "$destination"
  fi
  chmod 644 "$destination"
}

install_launcher "${AUTOSTART_DIR}/kali-usage-tracker.desktop" "Kali Usage Tracker" yes
install_launcher "${APPLICATIONS_DIR}/kali-usage-tracker.desktop" "Kali Usage Tracker" no
chmod 755 "$TRACK_SCRIPT"

printf 'Installed login autostart and app-menu launchers.\n'
if [[ "${XDG_CURRENT_DESKTOP:-}" == *GNOME* ]]; then
  if command -v gnome-extensions >/dev/null 2>&1; then
    bundle_dir="$(mktemp -d)"
    cleanup_bundle() {
      rm -f -- "${bundle_dir}/${GNOME_EXTENSION_UUID}.shell-extension.zip"
      rmdir -- "$bundle_dir"
    }
    trap cleanup_bundle EXIT
    gnome-extensions pack --force --out-dir="$bundle_dir" "$GNOME_EXTENSION_SOURCE"
    bundle="${bundle_dir}/${GNOME_EXTENSION_UUID}.shell-extension.zip"
    if [[ ! -f "$bundle" ]]; then
      printf 'Error: GNOME did not create the extension bundle: %s\n' "$bundle" >&2
      exit 1
    fi
    gnome-extensions install --force "$bundle"
    cleanup_bundle
    trap - EXIT
    if enable_output="$(gnome-extensions enable "$GNOME_EXTENSION_UUID" 2>&1)"; then
      printf 'Installed and enabled the GNOME Wayland app-tracking extension.\n'
    elif [[ "$enable_output" == *"does not exist"* ]] && command -v gsettings >/dev/null 2>&1; then
      enabled_extensions="$(gsettings get org.gnome.shell enabled-extensions)"
      updated_extensions="$(python3 -c '
import ast
import sys
extensions = ast.literal_eval(sys.argv[1])
if not isinstance(extensions, list) or not all(isinstance(item, str) for item in extensions):
    raise SystemExit("GNOME enabled-extensions setting is not a string array")
if sys.argv[2] not in extensions:
    extensions.append(sys.argv[2])
print("[" + ", ".join(repr(item) for item in extensions) + "]")
' "$enabled_extensions" "$GNOME_EXTENSION_UUID")"
      gsettings set org.gnome.shell enabled-extensions "$updated_extensions"
      printf 'Installed the extension and enabled it for your next GNOME login. Log out and back in to start app tracking.\n'
    else
      printf 'Could not enable GNOME extension: %s\n' "$enable_output" >&2
      exit 1
    fi
  else
    install -d -m 755 "$GNOME_EXTENSION_DIR"
    install -m 644 "${GNOME_EXTENSION_SOURCE}/metadata.json" "${GNOME_EXTENSION_DIR}/metadata.json"
    install -m 644 "${GNOME_EXTENSION_SOURCE}/extension.js" "${GNOME_EXTENSION_DIR}/extension.js"
    printf 'Installed the GNOME extension. Enable "%s" in the GNOME Extensions app.\n' "$GNOME_EXTENSION_UUID"
  fi
else
  printf 'GNOME Wayland extension was not installed (current desktop: %s).\n' "${XDG_CURRENT_DESKTOP:-unknown}"
fi
printf 'To remove them, run: %s/uninstall.sh\n' "$SCRIPT_DIR"
