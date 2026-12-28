# Kali Usage Tracker

A standalone local desktop app to review foreground application usage,
browser-domain usage, feedback, and temporary blocks. It does not use or
modify the separate older project under `../extesnios/browser-activity-tracker/`.

## Install and autostart

```bash
cd tracker
bash install.sh
```

The installer adds a menu launcher and a user-session login autostart entry.
Start it immediately with `./track.sh`. Remove the launchers with
`bash uninstall.sh`; this leaves activity and settings intact.

The GUI requires Python's Tkinter package. On X11, focused-app tracking needs
`xdotool`:

```bash
sudo apt install python3-tk xdotool
```

On GNOME Wayland, `bash install.sh` also installs and enables the included
GNOME Shell extension, which provides focused application names and enforces
confirmed temporary app blocks while the tracker is running. If the installer
says it is enabled for your next GNOME login, log out and back in before
launching the tracker.
Other Wayland desktops do not expose focused-app tracking to this tracker.
Resource indicators read CPU and available-memory counters from `/proc`; they
show current system percentages and do not save process-level resource history.

## Browser domains

Load the unpacked extension in `extension/` in Brave, Chromium, Chrome, or
Firefox. Browser integration is optional; when installed, the extension sends
only the active site hostname and time to `127.0.0.1`. It does not send a full
URL, page title, or page content.

## Feedback and blocks

The GUI asks if each completed app or browser-domain session was productive.
If you say it was not, you may confirm a 30-minute block:

- App blocks close matching app windows while the tracker is running.
- Website blocks are enforced by this tracker's browser extension.

The GUI lists active blocks and allows early unblocking. No activity is blocked
without confirmation. Files are never blocked.

## Local data and limits

The tracker stores `activity.jsonl` and `settings.json` under
`~/.local/state/kali-usage-tracker/` (or `$XDG_STATE_HOME`). Files are
user-readable only. It does not record keystrokes, screenshots, passwords,
file names or contents, or browser paths/query strings. “Track everything”
cannot literally include every system action; this implementation deliberately
limits itself to foreground app names, browser domains, and live CPU/memory
totals.
