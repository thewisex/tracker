#!/usr/bin/env python3
import json
import os
import queue
import signal
import subprocess
import threading
import time
import tkinter as tk
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import urlparse


APP_DIR = Path(os.environ.get(
    "KALI_USAGE_TRACKER_DATA_DIR",
    Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "kali-usage-tracker",
)).expanduser()
LOG_FILE = APP_DIR / "activity.jsonl"
SETTINGS_FILE = APP_DIR / "settings.json"
GNOME_FOCUS_FILE = APP_DIR / "focused-app.json"
APP_RUNNING_FILE = APP_DIR / "tracker-running.json"
API_HOST = "127.0.0.1"
API_PORT = 38942
SHELL_CLASSES = {
    "gnome-shell", "gnome-shell-extension-prefs", "xfce4-panel", "xfwm4",
    "xfdesktop", "xfce4-session", "ksmserver", "plasmashell",
}
BROWSER_CLASSES = {
    "brave", "brave-browser", "chromium", "chromium-browser", "chrome",
    "google-chrome", "google-chrome-stable", "firefox", "navigator",
}
DEFAULT_SETTINGS = {"app_tracking": True, "app_blocks": [], "site_blocks": []}
LOG_LOCK = threading.Lock()


def ensure_data_dir():
    APP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    APP_DIR.chmod(0o700)


def load_settings():
    ensure_data_dir()
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("settings must be a JSON object")
    except FileNotFoundError:
        data = {}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"Could not read tracker settings at {SETTINGS_FILE}: {exc}") from exc
    settings = dict(DEFAULT_SETTINGS)
    settings.update(data)
    return settings


def save_settings(settings):
    ensure_data_dir()
    temporary = SETTINGS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(SETTINGS_FILE)


def read_events():
    ensure_data_dir()
    if not LOG_FILE.exists():
        return []
    events = []
    with LOG_LOCK, LOG_FILE.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


def append_event(event):
    ensure_data_dir()
    with LOG_LOCK, LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=True) + "\n")
    LOG_FILE.chmod(0o600)


def set_tracker_running(running):
    ensure_data_dir()
    if not running:
        APP_RUNNING_FILE.unlink(missing_ok=True)
        return
    temporary = APP_RUNNING_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"updated_at": int(time.time())}), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(APP_RUNNING_FILE)


def set_event_feedback(event_id, feedback):
    with LOG_LOCK:
        events = []
        if LOG_FILE.exists():
            with LOG_FILE.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if event.get("id") == event_id:
                        event["feedback"] = feedback
                    events.append(event)
        temporary = LOG_FILE.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=True) + "\n")
        temporary.chmod(0o600)
        temporary.replace(LOG_FILE)


def normalized_host(value):
    raw = str(value or "").strip().lower().rstrip(".")
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or len(host) > 253 or any(not part or len(part) > 63 for part in host.split(".")):
        return ""
    if any(not (part[0].isalnum() and part[-1].isalnum()) or any(not (char.isalnum() or char == "-") for char in part) for part in host.split(".")):
        return ""
    return host


def browser_origin_allowed(origin):
    parsed = urlparse(origin or "")
    return parsed.scheme in {"chrome-extension", "moz-extension"} and bool(parsed.netloc) and not parsed.path and not parsed.query and not parsed.fragment


def _is_future_timestamp(value, now):
    try:
        return int(value) > now
    except (TypeError, ValueError):
        return False


def read_gnome_focus(now=None):
    try:
        payload = json.loads(GNOME_FOCUS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read GNOME focus status: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("GNOME focus status must be a JSON object")
    app_class = payload.get("app_class", "")
    updated_at = payload.get("updated_at")
    if not isinstance(app_class, str) or len(app_class) > 120 or any(ord(char) < 32 for char in app_class):
        raise ValueError("GNOME focus status contains an invalid application name")
    try:
        updated_at = int(updated_at)
    except (TypeError, ValueError) as exc:
        raise ValueError("GNOME focus status contains an invalid timestamp") from exc
    current_time = time.time() if now is None else now
    if updated_at < current_time - 5 or updated_at > current_time + 5:
        return None
    return app_class.strip()


class TrackerState:
    def __init__(self):
        self.lock = threading.RLock()
        self.settings = load_settings()
        self.feedback_queue = queue.Queue()
        self.current_browser = None

    def config(self):
        with self.lock:
            now = int(time.time())
            blocks = self.settings.get("site_blocks", [])
            if not isinstance(blocks, list):
                blocks = []
            return {
                "site_blocks": [
                    dict(item) for item in blocks if isinstance(item, dict)
                    and str(item.get("host") or "")
                    and _is_future_timestamp(item.get("blocked_until"), now)
                ]
            }

    def app_blocks(self):
        with self.lock:
            now = int(time.time())
            blocks = self.settings.get("app_blocks", [])
            if not isinstance(blocks, list):
                blocks = []
            active = [
                dict(item) for item in blocks if isinstance(item, dict)
                and str(item.get("app_class") or "")
                and _is_future_timestamp(item.get("blocked_until"), now)
            ]
            if active != blocks:
                self.settings["app_blocks"] = active
                save_settings(self.settings)
            return active

    def set_app_block(self, app_class, minutes=30):
        app_class = str(app_class or "").strip()
        if not app_class or len(app_class) > 120 or any(ord(char) < 32 for char in app_class):
            raise ValueError("Invalid application name")
        if app_class.lower() in SHELL_CLASSES:
            raise ValueError("Desktop shell applications cannot be blocked")
        with self.lock:
            blocks = [dict(item) for item in self.settings.get("app_blocks", []) if item.get("app_class") != app_class]
            blocks.append({"app_class": app_class, "blocked_until": int(time.time()) + minutes * 60})
            self.settings["app_blocks"] = blocks
            save_settings(self.settings)

    def remove_app_block(self, app_class):
        with self.lock:
            self.settings["app_blocks"] = [dict(item) for item in self.settings.get("app_blocks", []) if item.get("app_class") != app_class]
            save_settings(self.settings)

    def set_site_block(self, host, minutes=30):
        host = normalized_host(host)
        if not host:
            raise ValueError("Enter a valid website hostname")
        with self.lock:
            blocks = [dict(item) for item in self.settings.get("site_blocks", []) if item.get("host") != host]
            blocks.append({"host": host, "blocked_until": int(time.time()) + minutes * 60})
            self.settings["site_blocks"] = blocks
            save_settings(self.settings)

    def remove_site_block(self, host):
        with self.lock:
            self.settings["site_blocks"] = [dict(item) for item in self.settings.get("site_blocks", []) if item.get("host") != host]
            save_settings(self.settings)


STATE = TrackerState()


def event_record(activity_type, name, started_at, seconds, reason):
    event = {
        "id": str(uuid.uuid4()),
        "type": activity_type,
        "name": name,
        "started_at": started_at,
        "ended_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": max(1, int(seconds)),
        "reason": reason,
        "feedback": "pending",
    }
    append_event(event)
    STATE.feedback_queue.put(event)


class AppMonitor:
    def __init__(self):
        self.stop_event = threading.Event()
        self.status_lock = threading.Lock()
        self.status = "Checking X11 application tracking"
        self.cpu_percent = 0
        self.memory_percent = 0
        self.network_rate = (0, 0)
        self.disk_rate = (0, 0)
        self.thread = threading.Thread(target=self.run, name="usage-monitor", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=4)

    def snapshot(self):
        with self.status_lock:
            return self.status, self.cpu_percent, self.memory_percent, self.network_rate, self.disk_rate

    @staticmethod
    def read_io_counters():
        network = [0, 0]
        for line in Path("/proc/net/dev").read_text().splitlines()[2:]:
            interface, values = line.split(":", 1)
            if interface.strip() == "lo":
                continue
            fields = [int(value) for value in values.split()]
            network[0] += fields[0]
            network[1] += fields[8]

        disk = [0, 0]
        for line in Path("/proc/diskstats").read_text().splitlines():
            fields = line.split()
            name = fields[2]
            if name.startswith(("loop", "ram")):
                continue
            disk[0] += int(fields[5]) * 512
            disk[1] += int(fields[9]) * 512
        return tuple(network), tuple(disk)

    @staticmethod
    def window_class(window_id):
        try:
            result = subprocess.run(
                ["xdotool", "getwindowclassname", window_id],
                capture_output=True, text=True, timeout=2, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        return result.stdout.strip() if result.returncode == 0 else ""

    def sample_resources(self, previous_cpu):
        try:
            cpu_line = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
            cpu_values = [int(value) for value in cpu_line]
            idle = cpu_values[3] + (cpu_values[4] if len(cpu_values) > 4 else 0)
            total = sum(cpu_values)
            mem = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, value = line.split(":", 1)
                mem[key] = int(value.strip().split()[0])
            memory = 100 * (1 - mem["MemAvailable"] / mem["MemTotal"])
        except (OSError, ValueError, KeyError, IndexError):
            return previous_cpu, None, None
        if previous_cpu is None:
            cpu_percent = 0
        else:
            old_total, old_idle = previous_cpu
            delta_total = total - old_total
            cpu_percent = 100 * (1 - (idle - old_idle) / delta_total) if delta_total > 0 else 0
        return (total, idle), max(0, min(100, cpu_percent)), max(0, min(100, memory))

    def enforce_app_blocks(self):
        if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
            return
        blocks = STATE.app_blocks()
        if not blocks:
            return
        try:
            result = subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--class", ".*"],
                capture_output=True, text=True, timeout=3, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return
        for window_id in result.stdout.splitlines():
            app_class = self.window_class(window_id)
            if not app_class:
                continue
            if any(item["app_class"] == app_class for item in blocks):
                try:
                    pid_result = subprocess.run(
                        ["xdotool", "getwindowpid", window_id],
                        capture_output=True, text=True, timeout=2, check=False,
                    )
                    pid_text = pid_result.stdout.strip()
                    if not pid_text.isdigit() or int(pid_text) <= 1:
                        continue
                    pid = int(pid_text)
                    if os.stat(f"/proc/{pid}").st_uid == os.getuid() and pid != os.getpid():
                        os.kill(pid, signal.SIGTERM)
                except (OSError, subprocess.TimeoutExpired):
                    continue

    def run(self):
        session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        is_wayland = session_type == "wayland" or (
            not session_type and bool(os.environ.get("WAYLAND_DISPLAY"))
        )
        is_gnome = "gnome" in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if is_wayland and not is_gnome:
            with self.status_lock:
                self.status = "App tracking on Wayland requires the GNOME desktop extension"
            return
        if not is_wayland:
            try:
                subprocess.run(["xdotool", "--version"], check=True, capture_output=True, timeout=2)
            except FileNotFoundError:
                with self.status_lock:
                    self.status = "App tracking unavailable: install xdotool"
                return
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                with self.status_lock:
                    self.status = "Could not start xdotool app monitor"
                return

        active = None
        previous_tick = time.monotonic()
        previous_cpu = None
        previous_io = None
        last_block_check = 0
        with self.status_lock:
            self.status = (
                "Waiting for the GNOME Wayland extension"
                if is_wayland else "Tracking focused application names"
            )
        while not self.stop_event.wait(1):
            now = time.monotonic()
            delta = max(0, int(now - previous_tick))
            previous_tick = now
            try:
                set_tracker_running(True)
            except OSError as exc:
                with self.status_lock:
                    self.status = f"Could not update tracker status: {exc}"
            if is_wayland:
                focus_error = None
                try:
                    app_class = read_gnome_focus()
                except ValueError as exc:
                    app_class = None
                    focus_error = str(exc)
                if focus_error:
                    with self.status_lock:
                        self.status = focus_error
                    app_class = ""
                elif app_class is None:
                    with self.status_lock:
                        self.status = "GNOME Wayland extension not connected; run install.sh"
                    app_class = ""
                else:
                    with self.status_lock:
                        self.status = "Tracking focused application names (GNOME Wayland)"
            else:
                try:
                    focus = subprocess.run(
                        ["xdotool", "getwindowfocus"], capture_output=True, text=True, timeout=2, check=False,
                    )
                except subprocess.TimeoutExpired:
                    continue
                window_id = focus.stdout.strip() if focus.returncode == 0 else ""
                app_class = self.window_class(window_id) if window_id.isdigit() else ""
                if app_class is None:
                    continue
            if not STATE.settings.get("app_tracking", True):
                app_class = ""
            if app_class.lower() in BROWSER_CLASSES or app_class.lower() in SHELL_CLASSES:
                app_class = ""
            if active and active["app_class"] != app_class:
                try:
                    event_record("app", active["app_class"], active["started_at"], active["seconds"], "focus-changed")
                except OSError as exc:
                    with self.status_lock:
                        self.status = f"Could not save app session: {exc}"
                active = None
            if app_class:
                if active is None:
                    active = {
                        "app_class": app_class,
                        "started_at": datetime.now(timezone.utc).isoformat(),
                        "seconds": 0,
                    }
                active["seconds"] += delta
            previous_cpu, cpu, memory = self.sample_resources(previous_cpu)
            try:
                network, disk = self.read_io_counters()
            except (OSError, ValueError, IndexError):
                network, disk = None, None
            if cpu is not None:
                with self.status_lock:
                    self.cpu_percent = cpu
                    self.memory_percent = memory
            if network is not None and disk is not None:
                if previous_io is not None and delta > 0:
                    old_network, old_disk = previous_io
                    with self.status_lock:
                        self.network_rate = (
                            max(0, network[0] - old_network[0]) / delta,
                            max(0, network[1] - old_network[1]) / delta,
                        )
                        self.disk_rate = (
                            max(0, disk[0] - old_disk[0]) / delta,
                            max(0, disk[1] - old_disk[1]) / delta,
                        )
                previous_io = (network, disk)
            if not is_wayland and now - last_block_check >= 5:
                self.enforce_app_blocks()
                last_block_check = now
        if active and active["seconds"] > 0:
            event_record("app", active["app_class"], active["started_at"], active["seconds"], "tracker-stopped")
        try:
            set_tracker_running(False)
        except OSError as exc:
            with self.status_lock:
                self.status = f"Could not clear tracker status: {exc}"


class ApiHandler(BaseHTTPRequestHandler):
    def send_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        origin = self.headers.get("Origin", "")
        if browser_origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self.headers.get("Origin", "")
        if origin and not browser_origin_allowed(origin):
            self.send_json({"error": "Origin not permitted"}, 403)
            return
        self.send_json({"ok": True})

    def do_GET(self):
        if self.path == "/api/config":
            self.send_json(STATE.config())
        else:
            self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        if self.path != "/api/events":
            self.send_json({"error": "Not found"}, 404)
            return
        origin = self.headers.get("Origin", "")
        if not browser_origin_allowed(origin):
            self.send_json({"error": "Only the installed browser extension may submit activity"}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16384:
                raise ValueError("Invalid request size")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Activity payload must be an object")
            host = normalized_host(payload.get("host"))
            seconds = int(payload.get("duration_seconds", 0))
            if payload.get("type") != "website" or not host or seconds <= 0:
                raise ValueError("Invalid activity event")
            event_record(
                "website", host,
                str(payload.get("started_at") or datetime.now(timezone.utc).isoformat()),
                seconds,
                str(payload.get("reason") or "browser-site-ended")[:80],
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        self.send_json({"ok": True})

    def log_message(self, _format, *_args):
        return


class LocalApi:
    def __init__(self):
        self.server = ThreadingHTTPServer((API_HOST, API_PORT), ApiHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name="local-usage-api", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def format_duration(value):
    seconds = max(0, int(value or 0))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def format_rate(value):
    value = float(value or 0)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024 or unit == "GB/s":
            return f"{value:.0f} {unit}"
        value /= 1024


class TrackerGui:
    def __init__(self, root):
        self.root = root
        self.root.title("Kali Usage Tracker")
        self.root.geometry("980x680")
        self.monitor = AppMonitor()
        self.api = LocalApi()
        self.api.start()
        self.monitor.start()
        self.settings = STATE.settings
        self.app_tracking_var = tk.BooleanVar(value=bool(self.settings.get("app_tracking", True)))
        self.status_var = tk.StringVar()
        self.resources_var = tk.StringVar()
        self.feedback_busy = False
        self.build_ui()
        self.refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def build_ui(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        header = ttk.Frame(self.root, padding=12)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Kali Usage Tracker", font=("TkDefaultFont", 17, "bold")).grid(
            row=0, column=0, sticky="w",
        )
        ttk.Checkbutton(
            header, text="Track focused apps", variable=self.app_tracking_var,
            command=self.toggle_app_tracking,
        ).grid(row=0, column=1, sticky="e")
        ttk.Label(header, textvariable=self.resources_var).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 0),
        )
        ttk.Label(header, textvariable=self.status_var).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 0),
        )

        body = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        body.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        left = ttk.Frame(body, padding=8)
        right = ttk.Frame(body, padding=8)
        body.add(left, weight=3)
        body.add(right, weight=2)
        left.rowconfigure(1, weight=1)
        left.columnconfigure(0, weight=1)
        ttk.Label(left, text="Recent activity (app names and website domains only)", font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, sticky="w")
        self.events_tree = ttk.Treeview(left, columns=("time", "type", "name", "duration", "feedback"), show="headings")
        for col, label, width in (
            ("time", "Ended", 145), ("type", "Type", 80), ("name", "App / domain", 200),
            ("duration", "Time", 90), ("feedback", "Feedback", 100),
        ):
            self.events_tree.heading(col, text=label)
            self.events_tree.column(col, width=width, anchor="w")
        self.events_tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.events_tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.events_tree.configure(yscrollcommand=scroll.set)
        ttk.Button(left, text="Refresh", command=self.refresh).grid(row=2, column=0, sticky="w", pady=(8, 0))

        right.columnconfigure(0, weight=1)
        ttk.Label(right, text="Active app blocks (30 minutes)", font=("TkDefaultFont", 11, "bold")).grid(row=0, column=0, sticky="w")
        self.app_blocks_tree = ttk.Treeview(right, columns=("name", "until"), show="headings", height=6)
        self.app_blocks_tree.heading("name", text="Application")
        self.app_blocks_tree.heading("until", text="Expires")
        self.app_blocks_tree.column("name", width=160, anchor="w")
        self.app_blocks_tree.column("until", width=135, anchor="w")
        self.app_blocks_tree.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        ttk.Button(right, text="Unblock selected app", command=self.unblock_app).grid(row=2, column=0, sticky="w", pady=(5, 14))

        ttk.Label(right, text="Active website blocks (30 minutes)", font=("TkDefaultFont", 11, "bold")).grid(row=3, column=0, sticky="w")
        self.site_blocks_tree = ttk.Treeview(right, columns=("host", "until"), show="headings", height=6)
        self.site_blocks_tree.heading("host", text="Domain")
        self.site_blocks_tree.heading("until", text="Expires")
        self.site_blocks_tree.column("host", width=160, anchor="w")
        self.site_blocks_tree.column("until", width=135, anchor="w")
        self.site_blocks_tree.grid(row=4, column=0, sticky="ew", pady=(5, 0))
        ttk.Button(right, text="Unblock selected website", command=self.unblock_site).grid(row=5, column=0, sticky="w", pady=(5, 14))

        ttk.Label(right, text="Today:").grid(row=6, column=0, sticky="w")
        self.totals = tk.Listbox(right, height=10)
        self.totals.grid(row=7, column=0, sticky="nsew", pady=(4, 0))
        right.rowconfigure(7, weight=1)

    def toggle_app_tracking(self):
        self.settings["app_tracking"] = bool(self.app_tracking_var.get())
        save_settings(self.settings)

    def selected_item(self, tree):
        selection = tree.selection()
        return tree.item(selection[0], "values") if selection else ()

    def unblock_app(self):
        values = self.selected_item(self.app_blocks_tree)
        if values:
            STATE.remove_app_block(values[0])
            self.refresh()

    def unblock_site(self):
        values = self.selected_item(self.site_blocks_tree)
        if values:
            STATE.remove_site_block(values[0])
            self.refresh()

    def review_feedback(self):
        if self.feedback_busy:
            return
        pending = next((event for event in read_events() if event.get("feedback") == "pending"), None)
        if not pending:
            return
        self.feedback_busy = True
        name = pending.get("name", "unknown")
        kind = "application" if pending.get("type") == "app" else "website"
        try:
            productive = messagebox.askyesno(
                "Usage feedback", f"Was this {kind} productive?\n\n{name}", parent=self.root,
            )
            feedback = "productive" if productive else "unproductive"
            if not productive:
                if messagebox.askyesno(
                    "Temporary block",
                    f"Block only {name} for 30 minutes?\n\nApp blocks close matching windows while the tracker is running. Website blocks require this tracker's browser extension.",
                    parent=self.root,
                ):
                    try:
                        if pending.get("type") == "app":
                            STATE.set_app_block(name)
                        else:
                            STATE.set_site_block(name)
                    except (OSError, ValueError) as exc:
                        messagebox.showerror("Kali Usage Tracker", f"Could not apply block:\n{exc}", parent=self.root)
            set_event_feedback(pending["id"], feedback)
        except OSError as exc:
            messagebox.showerror("Kali Usage Tracker", f"Could not save feedback:\n{exc}", parent=self.root)
        finally:
            self.feedback_busy = False

    def refresh(self):
        if not self.root.winfo_exists():
            return
        status, cpu, memory, network, disk = self.monitor.snapshot()
        self.status_var.set(status)
        self.resources_var.set(
            f"CPU {cpu:.0f}% | RAM {memory:.0f}% | "
            f"Network ↓{format_rate(network[0])} ↑{format_rate(network[1])} | "
            f"Disk read {format_rate(disk[0])} write {format_rate(disk[1])}"
        )
        events = read_events()
        for item in self.events_tree.get_children():
            self.events_tree.delete(item)
        for event in reversed(events[-250:]):
            ended = event.get("ended_at", "")
            try:
                ended = datetime.fromisoformat(ended.replace("Z", "+00:00")).astimezone().strftime("%m-%d %H:%M:%S")
            except ValueError:
                pass
            self.events_tree.insert("", "end", values=(
                ended, "App" if event.get("type") == "app" else "Website",
                event.get("name", ""), format_duration(event.get("duration_seconds")),
                event.get("feedback", "pending").title(),
            ))
        for tree in (self.app_blocks_tree, self.site_blocks_tree):
            for item in tree.get_children():
                tree.delete(item)
        for block in STATE.app_blocks():
            self.app_blocks_tree.insert("", "end", values=(
                block["app_class"], datetime.fromtimestamp(int(block["blocked_until"])).strftime("%H:%M:%S"),
            ))
        for block in STATE.config()["site_blocks"]:
            self.site_blocks_tree.insert("", "end", values=(
                block["host"], datetime.fromtimestamp(int(block["blocked_until"])).strftime("%H:%M:%S"),
            ))
        today = datetime.now().date()
        totals = defaultdict(int)
        for event in events:
            try:
                started = datetime.fromisoformat(event["started_at"].replace("Z", "+00:00")).astimezone()
            except (KeyError, ValueError):
                continue
            if started.date() == today:
                totals[(event.get("type", "activity"), event.get("name", "unknown"))] += int(event.get("duration_seconds", 0))
        self.totals.delete(0, tk.END)
        for (kind, name), seconds in sorted(totals.items(), key=lambda item: item[1], reverse=True)[:20]:
            self.totals.insert(tk.END, f"{kind.title()}: {name} — {format_duration(seconds)}")
        self.review_feedback()
        self.root.after(2000, self.refresh)

    def close(self):
        self.monitor.stop()
        self.api.stop()
        self.root.destroy()


def main():
    ensure_data_dir()
    try:
        settings = load_settings()
        STATE.settings = settings
        root = tk.Tk()
        TrackerGui(root)
        root.mainloop()
    except OSError as exc:
        raise SystemExit(f"Could not start Kali Usage Tracker: {exc}") from exc


if __name__ == "__main__":
    main()
