import GLib from "gi://GLib";
import Meta from "gi://Meta";
import { Extension } from "resource:///org/gnome/shell/extensions/extension.js";

const TRACKER_DIR = "kali-usage-tracker";
const PROTECTED_CLASSES = new Set([
  "gnome-shell",
  "gnome-shell-extension-prefs",
  "xfce4-panel",
  "xfwm4",
  "xfdesktop",
  "xfce4-session",
  "ksmserver",
  "plasmashell",
]);

export default class KaliUsageTrackerExtension extends Extension {
  enable() {
    this._trackerDir = GLib.build_filenamev([GLib.get_user_state_dir(), TRACKER_DIR]);
    GLib.mkdir_with_parents(this._trackerDir, 0o700);
    this._focusPath = GLib.build_filenamev([this._trackerDir, "focused-app.json"]);
    this._settingsPath = GLib.build_filenamev([this._trackerDir, "settings.json"]);
    this._lastError = "";
    this._refresh();
    this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 1, () => {
      this._refresh();
      return GLib.SOURCE_CONTINUE;
    });
  }

  disable() {
    if (this._timer) {
      GLib.source_remove(this._timer);
      this._timer = 0;
    }
  }

  _appClass(window) {
    if (!window)
      return "";
    const appClass = window.get_wm_class();
    return typeof appClass === "string" ? appClass.trim() : "";
  }

  _activeBlocks() {
    const runningPath = GLib.build_filenamev([this._trackerDir, "tracker-running.json"]);
    if (!GLib.file_test(runningPath, GLib.FileTest.EXISTS))
      return [];
    const [, runningContents] = GLib.file_get_contents(runningPath);
    const running = JSON.parse(new TextDecoder().decode(runningContents));
    if (Date.now() / 1000 - Number(running.updated_at) > 5)
      return [];
    if (!GLib.file_test(this._settingsPath, GLib.FileTest.EXISTS))
      return [];
    const [, contents] = GLib.file_get_contents(this._settingsPath);
    const settings = JSON.parse(new TextDecoder().decode(contents));
    if (!Array.isArray(settings.app_blocks))
      return [];
    const now = Date.now() / 1000;
    return settings.app_blocks.filter((block) =>
      block && typeof block.app_class === "string" &&
      !PROTECTED_CLASSES.has(block.app_class.toLowerCase()) &&
      Number(block.blocked_until) > now
    );
  }

  _enforceBlocks(blocks) {
    if (!blocks.length)
      return;
    const blockedClasses = new Set(blocks.map((block) => block.app_class));
    const windows = global.display.get_tab_list(Meta.TabList.NORMAL_ALL, null);
    for (const window of windows) {
      const appClass = this._appClass(window);
      if (appClass && blockedClasses.has(appClass))
        window.delete(global.get_current_time());
    }
  }

  _refresh() {
    try {
      const appClass = this._appClass(global.display.focus_window);
      const status = JSON.stringify({ app_class: appClass, updated_at: Math.floor(Date.now() / 1000) });
      const written = GLib.file_set_contents(this._focusPath, status);
      if (!written)
        throw new Error("Could not write focused application status");
      this._enforceBlocks(this._activeBlocks());
      this._lastError = "";
    } catch (error) {
      const message = String(error);
      if (message !== this._lastError) {
        console.error(`Kali Usage Tracker: ${message}`);
        this._lastError = message;
      }
    }
  }
}
