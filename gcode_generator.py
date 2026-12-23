#!/usr/bin/env python3
"""
JD CNC G-code Generator - Main Extension File
Creates a comprehensive CNC cutter control dialog for Inkscape.
"""
import time
_T0 = time.perf_counter()
_PROFILE = []


def _prof(label):
    """Records a startup timing mark (written out when JD_CNC_PROFILE=1 is set)."""
    _PROFILE.append((label, time.perf_counter() - _T0))


def _write_profile():
    import os as _os
    if not _os.environ.get("JD_CNC_PROFILE"):
        return
    try:
        with open(_os.path.join(_os.path.expanduser("~"), "jd_cnc_startup.txt"), "w") as f:
            try:  # how long the Python process had already been alive when this script began
                with open("/proc/self/stat") as st:
                    ticks = int(st.read().rsplit(")", 1)[1].split()[19])
                with open("/proc/uptime") as up:
                    age = float(up.read().split()[0]) - ticks / _os.sysconf("SC_CLK_TCK")
                f.write(f"python started {age - _PROFILE[0][1]:.2f}s before the script's first line\n")
            except Exception:
                pass
            for label, t in _PROFILE:
                f.write(f"{t:6.2f}s  {label}\n")
    except OSError:
        pass


import warnings
# PyGObject's asyncio glue (gi/events.py) triggers DeprecationWarnings on Python 3.14+.
# They come from the library, not this extension, so silence them before importing gi.
warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"gi(\.|$)")

import os
# Makes GtkFileChooserNative use the desktop's own dialog (KDE's on Plasma) via xdg-desktop-portal.
os.environ["GTK_USE_PORTAL"] = "1"

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GdkPixbuf, Pango
from gi.repository import GLib, Gio
import inkex
import removable_drive
import shutil
import subprocess
from config_manager import ConfigManager
from svg_parser import SVGParser
from gcode_logic import GCodeLogic
_prof("imports done (gi, inkex, local modules)")
import re
import threading
import traceback
import os
import logging

# Define a script version for easier debugging
SCRIPT_VERSION = "1.7.1"

APP_ID = "jd-cnc-gcode-generator"
APP_NAME = "JD CNC G-code Generator"


def _setup_app_identity():
    """Gives the window its logo and a stable app id so KDE shows the logo in the taskbar.

    - Window icon: shown in the title bar (top-left) and as the default for every window.
    - Program name: becomes the Wayland app_id / X11 WM_CLASS, which Plasma matches
      against a .desktop file to pick the taskbar icon and name.
    - Desktop entry: written once to ~/.local/share/applications (hidden from menus).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    icon_dir = os.path.join(here, "icons")
    icon_file = os.path.join(icon_dir, "jd-cnc-256.png")

    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)

    if os.path.exists(icon_file):
        try:
            Gtk.Window.set_default_icon_list([
                GdkPixbuf.Pixbuf.new_from_file(os.path.join(icon_dir, f"jd-cnc-{s}.png"))
                for s in (48, 64, 128, 256)
                if os.path.exists(os.path.join(icon_dir, f"jd-cnc-{s}.png"))
            ])
        except Exception as e:
            logging.warning(f"Could not load window icon: {e}")

        entry = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={APP_NAME}\n"
            "Comment=Inkscape extension that generates CNC G-code\n"
            "Exec=inkscape\n"
            f"Icon={icon_file}\n"
            "NoDisplay=true\n"
            f"StartupWMClass={APP_ID}\n"
        )
        try:
            apps_dir = os.path.join(os.path.expanduser("~"), ".local", "share", "applications")
            desktop_path = os.path.join(apps_dir, f"{APP_ID}.desktop")
            existing = None
            if os.path.exists(desktop_path):
                with open(desktop_path) as f:
                    existing = f.read()
            if existing != entry:
                os.makedirs(apps_dir, exist_ok=True)
                with open(desktop_path, "w") as f:
                    f.write(entry)
        except OSError as e:
            logging.warning(f"Could not write desktop entry for the taskbar icon: {e}")

ACCENT = "#ffb000"  # matches the logo

# Each rule is loaded on its own so one unsupported property can never discard the whole theme.
_THEME_RULES = [
    # tabs
    "notebook > header.top > tabs > tab { padding: 9px 20px; min-height: 0; }",
    f"notebook > header.top > tabs > tab:checked {{ box-shadow: inset 0 -3px {ACCENT}; }}",
    # buttons
    "button { border-radius: 8px; padding: 6px 16px; min-height: 24px; }",
    f"button.suggested-action {{ background-image: none; background-color: {ACCENT}; color: #1b1405; "
    "border-color: #d99500; font-weight: 600; text-shadow: none; }",
    "button.suggested-action:hover { background-color: #ffc233; }",
    "button.suggested-action:active { background-color: #e69d00; }",
    "button.suggested-action:disabled { background-image: none; background-color: rgba(128, 128, 128, 0.20); "
    "color: rgba(128, 128, 128, 0.75); border-color: rgba(128, 128, 128, 0.30); }",
    f"button.stale {{ box-shadow: inset 0 0 0 2px {ACCENT}; }}",
    "button.copy-btn { padding: 4px 6px; min-height: 0; min-width: 0; background-image: none; "
    "background-color: rgba(128, 128, 128, 0.18); border-radius: 6px; }",
    "button.copy-btn:hover { background-color: rgba(128, 128, 128, 0.35); }",
    # inputs
    "entry { border-radius: 6px; padding: 5px 9px; min-height: 22px; }",
    f"entry:focus {{ box-shadow: inset 0 0 0 2px alpha({ACCENT}, 0.75); }}",
    "entry.error { box-shadow: inset 0 0 0 2px #e5484d; }",
    # cards around the preview and text panels
    "box.card { border: 1px solid rgba(128, 128, 128, 0.35); border-radius: 8px; }",
    # in-app notifications (toasts)
    "box.toast { background-color: rgba(30, 34, 42, 0.97); border: 1px solid rgba(255, 255, 255, 0.10); "
    "border-radius: 10px; padding: 9px 8px 9px 14px; }",
    "box.toast label { color: #e6eaf0; }",
    "box.toast-success { box-shadow: inset 4px 0 0 #3dd13a; }",
    "box.toast-error { box-shadow: inset 4px 0 0 #ff5c5c; }",
    "box.toast-warning { box-shadow: inset 4px 0 0 #e8a317; }",
    "box.toast-info { box-shadow: inset 4px 0 0 #5aa9ff; }",
    "box.toast-success image { color: #3dd13a; }",
    "box.toast-error image { color: #ff6b6b; }",
    "box.toast-warning image { color: #f0b429; }",
    "box.toast-info image { color: #5aa9ff; }",
    "box.toast button { background-image: none; background-color: transparent; border-color: transparent; "
    "box-shadow: none; text-shadow: none; min-height: 0; min-width: 0; }",
    "box.toast button.toast-action { background-color: rgba(255, 176, 0, 0.16); color: #ffc233; "
    "border-radius: 6px; padding: 4px 10px; font-weight: 600; }",
    "box.toast button.toast-action:hover { background-color: rgba(255, 176, 0, 0.30); }",
    "box.toast button.toast-action:disabled { background-color: rgba(255, 255, 255, 0.06); color: rgba(255, 255, 255, 0.4); }",
    "box.toast button.toast-close { color: #9aa3b2; padding: 3px; border-radius: 6px; }",
    "box.toast button.toast-close:hover { color: #ffffff; background-color: rgba(255, 255, 255, 0.12); }",
    # G-code template editors: a visible bordered well so each field reads as its own box
    "scrolledwindow.well { border: 1px solid rgba(128, 128, 128, 0.5); border-radius: 8px; }",
    "textview.template text { background-color: rgba(128, 128, 128, 0.12); }",
    "textview.template { font-family: 'JetBrains Mono', 'Noto Sans Mono', 'DejaVu Sans Mono', monospace; font-size: 9.5pt; }",
    # text panels
    "textview.gcode { font-family: 'JetBrains Mono', 'Noto Sans Mono', 'DejaVu Sans Mono', monospace; font-size: 9.5pt; }",
    "textview.logview { font-family: 'JetBrains Mono', 'Noto Sans Mono', 'DejaVu Sans Mono', monospace; font-size: 9pt; }",
]


def _selection_rules(dark):
    """Replaces the theme's blue selection/hover highlight with the amber accent."""
    sel_fg = "#ffffff" if dark else "#1b1405"
    rules = [f"{sel} {{ background-color: rgba(255, 176, 0, 0.45); color: {sel_fg}; }}"
             for sel in ("entry selection", "spinbutton selection", "textview.logview text selection",
                         "label selection")]
    # Code panels: only a translucent wash behind the text, no text color override, so every
    # syntax color shows through the selection unchanged.
    wash = "rgba(255, 255, 255, 0.20)" if dark else "rgba(0, 0, 0, 0.14)"
    rules += [f"textview.{cls} text selection {{ background-color: {wash}; background-image: none; }}"
              for cls in ("gcode", "template")]
    rules += [
        "menuitem:hover { background-color: rgba(255, 176, 0, 0.28); }",
        "row:selected { background-color: rgba(255, 176, 0, 0.35); }",
        "treeview.view:selected { background-color: rgba(255, 176, 0, 0.35); }",
    ]
    return rules


def _control_rules():
    """Amber radio buttons and checkboxes (the theme draws them blue). Each rule is independent."""
    dot = "#1b1405"
    return [
        f"radio:checked {{ background-image: radial-gradient(circle closest-side, {dot} 0%, {dot} 36%, "
        f"rgba(0, 0, 0, 0) 42%); background-color: {ACCENT}; border-color: #d99500; }}",
        "radio:checked { -gtk-icon-source: none; }",
        f"radio:hover {{ border-color: {ACCENT}; }}",
        f"check:checked, check:indeterminate {{ background-image: none; background-color: {ACCENT}; "
        f"border-color: #d99500; color: {dot}; }}",
        "check:checked { -gtk-icon-source: -gtk-icontheme('object-select-symbolic'); }",
        f"check:hover {{ border-color: {ACCENT}; }}",
        f"radio:focus, check:focus {{ outline-color: alpha({ACCENT}, 0.6); }}",
        f"switch:checked {{ background-image: none; background-color: {ACCENT}; }}",
    ]


def _apply_theme(dark=True):
    """Applies the extension's look (accent color, rounded controls, tabs). Never fatal."""
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    rules = _THEME_RULES + _selection_rules(dark) + _control_rules()
    # Fast path: one provider for everything (each extra provider costs startup time)
    errors = []
    try:
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda prov, section, err: errors.append(str(err)))
        provider.load_from_data("\n".join(rules).encode("utf-8"))
        if not errors:
            Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            return
    except Exception as e:
        errors.append(str(e))
    logging.debug(f"Combined CSS had problems ({errors[:3]}); loading rule by rule")
    # Slow path: so one rule this GTK version doesn't understand can't discard the whole theme
    for rule in rules:
        try:
            provider = Gtk.CssProvider()
            provider.load_from_data(rule.encode("utf-8"))
            Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        except Exception as e:
            logging.debug(f"Skipped CSS rule ({e}): {rule}")


def _rounded_rect(cr, x, y, w, h, r):
    """Adds a rounded rectangle path to a cairo context."""
    import math
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _rounded_rect_corners(cr, x, y, w, h, r, top=True, bottom=True):
    """Rounded rectangle path where the top and/or bottom corners can be left square."""
    import math
    rt = r if top else 0
    rb = r if bottom else 0
    cr.new_sub_path()
    if rt:
        cr.arc(x + w - rt, y + rt, rt, -math.pi / 2, 0)
    else:
        cr.move_to(x + w, y)
    if rb:
        cr.arc(x + w - rb, y + h - rb, rb, 0, math.pi / 2)
    else:
        cr.line_to(x + w, y + h)
    if rb:
        cr.arc(x + rb, y + h - rb, rb, math.pi / 2, math.pi)
    else:
        cr.line_to(x, y + h)
    if rt:
        cr.arc(x + rt, y + rt, rt, math.pi, 3 * math.pi / 2)
    else:
        cr.line_to(x, y)
    cr.close_path()


class _Toast:
    """One in-app notification: icon, message, optional action buttons, an X, auto-dismiss.

    The countdown pauses while the mouse is over the toast or while an action is running.
    """
    ICONS = {"success": "emblem-ok-symbolic", "error": "dialog-error-symbolic",
             "warning": "dialog-warning-symbolic", "info": "dialog-information-symbolic"}

    def __init__(self, stack, message, level, actions, timeout, on_gone):
        self.timeout = timeout
        self.on_gone = on_gone
        self.gone = False
        self.by_user = False
        self._timer = None
        self._hover = False
        self._busy = False

        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.revealer.set_transition_duration(180)
        self.event_box = Gtk.EventBox()
        self.event_box.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.event_box.connect("enter-notify-event", self._on_enter)
        self.event_box.connect("leave-notify-event", self._on_leave)

        self.box = Gtk.Box(spacing=10)
        ctx = self.box.get_style_context()
        ctx.add_class("toast")
        self.icon = Gtk.Image()
        self.box.pack_start(self.icon, False, False, 0)
        self.label = Gtk.Label(xalign=0, wrap=True)
        self.label.set_max_width_chars(46)
        self.label.set_valign(Gtk.Align.CENTER)
        self.box.pack_start(self.label, True, True, 0)
        self.action_box = Gtk.Box(spacing=6)
        self.box.pack_start(self.action_box, False, False, 0)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_valign(Gtk.Align.CENTER)
        close.set_tooltip_text("Dismiss")
        close.get_style_context().add_class("toast-close")
        close.connect("clicked", lambda _b: self.dismiss(by_user=True))
        self.box.pack_start(close, False, False, 0)

        self.event_box.add(self.box)
        self.revealer.add(self.event_box)
        self.level = None
        self.update(message, level)
        self.set_actions(actions)
        stack.pack_start(self.revealer, False, False, 0)
        self.revealer.show_all()
        GLib.idle_add(self._reveal)
        self.restart()

    def _reveal(self):
        if not self.gone:
            self.revealer.set_reveal_child(True)
        return False

    def update(self, message, level=None):
        if level and level != self.level:
            ctx = self.box.get_style_context()
            if self.level:
                ctx.remove_class(f"toast-{self.level}")
            ctx.add_class(f"toast-{level}")
            self.level = level
            self.icon.set_from_icon_name(self.ICONS.get(level, self.ICONS["info"]), Gtk.IconSize.LARGE_TOOLBAR)
        self.label.set_text(message)

    def set_actions(self, actions):
        for child in self.action_box.get_children():
            self.action_box.remove(child)
        for text, callback in actions:
            btn = Gtk.Button(label=text)
            btn.get_style_context().add_class("toast-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda b, cb=callback: cb(self, b))
            self.action_box.pack_start(btn, False, False, 0)
        self.action_box.show_all()

    # -- countdown
    def restart(self):
        self._stop_timer()
        if self.timeout and not self._hover and not self._busy and not self.gone:
            self._timer = GLib.timeout_add(int(self.timeout * 1000), self.dismiss)

    def _stop_timer(self):
        if self._timer is not None:
            GLib.source_remove(self._timer)
            self._timer = None

    def set_busy(self, busy):
        """While busy (e.g. ejecting) the toast stays on screen."""
        self._busy = busy
        if busy:
            self._stop_timer()
        else:
            self.restart()

    def _on_enter(self, *_):
        self._hover = True
        self._stop_timer()
        return False

    def _on_leave(self, widget, event):
        # Moving onto a child button also fires leave; only react when the pointer really left
        if event.detail == Gdk.NotifyType.INFERIOR:
            return False
        self._hover = False
        self.restart()
        return False

    def dismiss(self, *_, by_user=False, instant=False):
        if self.gone:
            return False
        self.gone = True
        self.by_user = by_user
        if instant:
            self.revealer.set_transition_duration(0)
        self._timer = None  # the firing timer (if any) ends by returning False
        self._stop_timer()
        self.revealer.set_reveal_child(False)
        GLib.timeout_add(260, self._destroy)
        if self.on_gone:
            self.on_gone(self)
        return False

    def _destroy(self):
        self.revealer.destroy()
        return False


class CNCDialog(Gtk.Dialog):
    def _initial_setup(self):
        """Runs once the window is up: reads the selected design in a worker thread (large drawings can
        take a while), then centers it and generates the first G-code."""
        self._set_stats('<span alpha="60%">Loading design...</span>')
        config = self.get_config_from_ui()

        def work():
            try:
                cut, score = self.svg_parser.get_paths_by_color()
                if cut or score:
                    cut, score = self.center_paths_on_bed(
                        cut, score, float(config.get("bed_width", 300)), float(config.get("bed_height", 200)),
                        float(config.get("safety_margin", 5)))
                GLib.idle_add(self._finish_initial_setup, cut, score, None)
            except Exception as e:
                GLib.idle_add(self._finish_initial_setup, None, None, e)
        threading.Thread(target=work, daemon=True).start()

    def _finish_initial_setup(self, cut, score, error):
        _prof("design read + centered")
        self._set_stats("")
        if error is not None:
            logging.error(f"Could not read the selected objects: {error}")
            return False
        if not cut and not score:
            logging.warning("No selectable objects found in the SVG.")
            return False
        self.generated_cut_paths = cut
        self.generated_score_paths = score
        self.gcode_generated = True
        self.gcode_preview_zoom = 1.0
        self.gcode_preview_offset = [0, 0]
        self._sync_position_fields()
        self.gcode_preview.queue_draw()
        self._generate_gcode_from_current_paths()
        return False

    """Main CNC Cutter Control Dialog class."""

    def __init__(self, effect):
        # CORRECTED: Use modern keyword arguments instead of deprecated 'flags'
        _setup_app_identity()
        # The version in the title also shows in the taskbar entry
        super().__init__(title=f"{APP_NAME} v{SCRIPT_VERSION}", modal=True, destroy_with_parent=True)
        _apply_theme(self._theme_is_dark())
        self.effect = effect
        self._valid_cache = {}   # last valid value of fields that must stay numeric for drawing
        self._stale = False      # True when settings changed after the last Generate

        # Initialize backend components
        self.config_manager = ConfigManager("JD_CNC_Gcode_Generator")
        self.svg_parser = SVGParser(effect.svg)
        self.gcode_logic = GCodeLogic()
        
        # Load last-used configuration
        self.config = self.config_manager.load_config()
        
        self.set_default_size(1320, 860)
        self.set_resizable(True)
        self.set_position(Gtk.WindowPosition.CENTER)

        # Main layout
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        main_box.set_border_width(14)
        # Notebook for tabbed interface
        self.notebook = Gtk.Notebook()
        self.notebook.set_hexpand(True)
        main_box.pack_start(self.notebook, True, True, 0)
        self.get_content_area().add(main_box)

        # Create and add all the tabs from your outline
        self.create_home_tab()
        self.create_bed_config_tab()
        self.create_tool_options_tab()
        self.create_speeds_and_limits_tab()
        self.create_gcode_templates_tab()
        # Create bottom button panel
        button_box = self.create_button_panel()
        button_box.show_all()
        main_box.pack_start(button_box, False, False, 0)
        # Populate UI with loaded config
        self.load_config_to_ui()
        self.connect("destroy", self.on_dialog_close)
        self.show_all()
        self.queue_resize()
        self.queue_draw()
        self.notebook.set_current_page(0)
        # Don't auto-select the first field's text when a tab opens or the window appears:
        # GTK selects-all on focus by default, and focus lands on the first entry of a page.
        settings = Gtk.Settings.get_default()
        if settings is not None:
            try:
                settings.set_property("gtk-entry-select-on-focus", False)
            except Exception:
                pass
        self.notebook.connect("switch-page", lambda nb, page, num: GLib.idle_add(self._clear_page_focus))
        GLib.idle_add(self._clear_page_focus)
        self.auto_save_enabled = True
        self.connect_auto_save()
        self._apply_tooltips()
        self.connect("key-press-event", self.on_global_key_press)

        # Initialize generated paths and G-code state
        self.generated_cut_paths = None
        self.generated_score_paths = None
        self.gcode_generated = False

        # Dragging state for the object itself
        self.is_object_dragging = False
        self.drag_last_mouse_x = 0
        self.drag_last_mouse_y = 0

        # Preview state for zoom and pan
        self.gcode_preview_zoom = 1.0 # Initial zoom level
        self.GCODE_PREVIEW_MIN_ZOOM = 1.0  # Minimum allowed zoom (regular size)
        self.gcode_preview_offset = [0, 0] # Initial pan offset
        self.gcode_preview_drag = False # For view panning (middle click)
        self.gcode_preview_last = (0, 0) # For view panning

        # Set up logging to the log panel
        self._setup_logging()

        # Initial setup: auto-center and then generate G-code
        GLib.idle_add(self._initial_setup)
        _prof("window built")
        self.connect("map-event", lambda *_: _prof("window on screen") and False)


    def _setup_logging(self):
        """
        Sets up the logging system to direct messages to the Gtk.TextView log panel.
        Creates Gtk.TextTag objects for coloring messages.
        """
        class GtkLogHandler(logging.Handler):
            def __init__(self, dialog):
                super().__init__()
                self.dialog = dialog
                self._last_info = None

            def emit(self, record):
                # Only problems are shown (as a short notice under the preview); info chatter is dropped
                if record.levelno < logging.WARNING:
                    return
                msg = record.getMessage()
                if msg.startswith("Traceback"):
                    return
                # Ensure the notice is shown on the main GTK thread
                GLib.idle_add(self.dialog.log_message, msg.splitlines()[0], record.levelname.lower())

        # Configure root logger to use our custom handler
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        # Clear existing handlers to prevent duplicate messages if run multiple times
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
        
        handler = GtkLogHandler(self)
        handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
        root_logger.addHandler(handler)

        # Redirect warnings to our logging system
        import warnings
        here = os.path.dirname(os.path.abspath(__file__))

        def warning_to_log(message, category, filename, lineno, file=None, line=None):
            # Deprecation notices from libraries (e.g. PyGObject's asyncio glue) are not actionable
            # for the user; only show ones raised by this extension's own code.
            if issubclass(category, (DeprecationWarning, PendingDeprecationWarning)) \
                    and not os.path.abspath(str(filename)).startswith(here):
                return
            logging.warning(f'{category.__name__}: {message} ({filename}:{lineno})')
        warnings.showwarning = warning_to_log


    def connect_auto_save(self):
        """Connects all relevant UI fields to auto-save handler."""
        def auto_save(*args):
            if self.auto_save_enabled:
                self._validate_ui()
                current_config = self.get_config_from_ui()
                self.config_manager.save_config(current_config)
                self._sync_position_fields()
                self._mark_stale()
        # Entry fields
        def entry_commit_handler(entry, *args):
            pass  # No undo/redo, so nothing needed here
        for entry in [self.bed_width_entry, self.bed_height_entry,
                      self.servo_score_entry, self.servo_cut_entry, self.servo_travel_entry,
                      self.servo_delay_entry, self.tool_offset_x_entry, self.tool_offset_y_entry,
                      self.tool_diameter_entry, self.travel_speed_entry, self.z_plunge_speed_entry, self.z_raise_speed_entry, self.cutting_speed_entry, self.scoring_speed_entry,
                      self.safety_margin_entry,
                      self.z_stepper_cut_entry, self.z_stepper_score_entry, self.z_stepper_travel_entry]:
            entry.connect("changed", auto_save)
            entry.connect("focus-out-event", entry_commit_handler)
            entry.connect("activate", entry_commit_handler)
        # Radio buttons (origin)
        for btn in [self.origin_front_left, self.origin_front_right, self.origin_center, self.origin_back_left, self.origin_back_right]:
            btn.connect("toggled", lambda b, *a: auto_save() if b.get_active() else None)
        self.z_mode_combo.connect("changed", auto_save)
        # Text buffers
        self.start_gcode_buffer.connect("changed", auto_save)
        self.end_gcode_buffer.connect("changed", auto_save)

    def _clear_page_focus(self):
        """Puts focus on the tab strip instead of the first text field, with nothing highlighted."""
        try:
            self.notebook.grab_focus()
        except Exception:
            pass
        return False

    def create_frame(self, label, margin=18):
        """Helper to create a borderless, roomy container for a settings tab."""
        frame = Gtk.Frame()
        frame.set_shadow_type(Gtk.ShadowType.NONE)
        grid = Gtk.Grid(row_spacing=12, column_spacing=14, margin=margin)
        frame.add(grid)
        return frame, grid

    def create_bed_config_tab(self):
        """Creates the Bed & Origin tab with a single grid and section headers, no extra frames."""
        frame, grid = self.create_frame("")
        row = 0
        # Bed Size Section Header
        bed_label = Gtk.Label()
        bed_label.set_markup('<b>Bed Size</b>')
        bed_label.set_halign(Gtk.Align.START)
        grid.attach(bed_label, 0, row, 3, 1)
        row += 1
        grid.attach(Gtk.Label(label="Bed Width (X)"), 0, row, 1, 1)
        self.bed_width_entry = Gtk.Entry()
        self.bed_width_entry.set_width_chars(8)
        grid.attach(self.bed_width_entry, 1, row, 1, 1)
        mm_label1 = Gtk.Label(label="mm")
        mm_label1.set_halign(Gtk.Align.START)
        mm_label1.set_margin_start(4)
        grid.attach(mm_label1, 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Bed Height (Y)"), 0, row, 1, 1)
        self.bed_height_entry = Gtk.Entry()
        self.bed_height_entry.set_width_chars(8)
        grid.attach(self.bed_height_entry, 1, row, 1, 1)
        mm_label2 = Gtk.Label(label="mm")
        mm_label2.set_halign(Gtk.Align.START)
        mm_label2.set_margin_start(4)
        grid.attach(mm_label2, 2, row, 1, 1)
        row += 1
        # Origin Section Header
        origin_label = Gtk.Label()
        origin_label.set_markup('<b>Origin Point</b>')
        origin_label.set_halign(Gtk.Align.START)
        grid.attach(origin_label, 0, row, 3, 1)
        row += 1
        # Origin radio buttons
        self.origin_front_left = Gtk.RadioButton.new_with_label(None, "Front Left")
        self.origin_front_right = Gtk.RadioButton.new_with_label_from_widget(self.origin_front_left, "Front Right")
        self.origin_center = Gtk.RadioButton.new_with_label_from_widget(self.origin_front_left, "Center")
        self.origin_back_left = Gtk.RadioButton.new_with_label_from_widget(self.origin_front_left, "Back Left")
        self.origin_back_right = Gtk.RadioButton.new_with_label_from_widget(self.origin_front_left, "Back Right")
        grid.attach(self.origin_front_left, 0, row, 1, 1)
        grid.attach(self.origin_front_right, 1, row, 1, 1)
        row += 1
        grid.attach(self.origin_center, 0, row, 1, 1)
        grid.attach(self.origin_back_left, 1, row, 1, 1)
        grid.attach(self.origin_back_right, 2, row, 1, 1)
        row += 1
        # Bed preview drawing area
        self.bed_preview = Gtk.DrawingArea()
        self.bed_preview.set_size_request(300, 200)
        self.bed_preview.set_hexpand(True)
        self.bed_preview.set_vexpand(True)
        self.bed_preview.connect("draw", self.on_bed_preview_draw)
        self.bed_width_entry.connect("changed", lambda w: self.bed_preview.queue_draw())
        self.bed_height_entry.connect("changed", lambda w: self.bed_preview.queue_draw())
        self.origin_front_left.connect("toggled", lambda w: self.bed_preview.queue_draw())
        self.origin_front_right.connect("toggled", lambda w: self.bed_preview.queue_draw())
        self.origin_center.connect("toggled", lambda w: self.bed_preview.queue_draw())
        self.origin_back_left.connect("toggled", lambda w: self.bed_preview.queue_draw())
        self.origin_back_right.connect("toggled", lambda w: self.bed_preview.queue_draw())
        # Add grid and preview to a vbox
        main_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        main_vbox.pack_start(frame, False, False, 0)
        main_vbox.pack_start(self.bed_preview, True, True, 0)
        self.notebook.append_page(main_vbox, Gtk.Label(label="Bed & Origin"))

    def on_bed_preview_draw(self, widget, cr):
        """Draws a fast, responsive 2D preview of the bed, origin, and cutter head with responsive X/Y arrows."""
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        # Get bed size from entries, fallback to defaults
        try:
            bed_w = float(self.bed_width_entry.get_text())
        except ValueError:
            bed_w = 300
        try:
            bed_h = float(self.bed_height_entry.get_text())
        except ValueError:
            bed_h = 200
        # Calculate scale to fit preview area
        scale = min(width / bed_w, height / bed_h) * 0.9
        offset_x = (width - bed_w * scale) / 2
        offset_y = (height - bed_h * scale) / 2
        # Draw bed rectangle (same palette as the Home preview)
        cr.set_source_rgb(*self.PV_BED)
        cr.rectangle(offset_x, offset_y, bed_w * scale, bed_h * scale)
        cr.fill_preserve()
        cr.set_source_rgb(*self.PV_BED_EDGE)
        cr.set_line_width(2)
        cr.stroke()
        cr.set_source_rgb(*self.PV_GRID)
        cr.set_line_width(1)
        step = 50
        for x in range(step, int(bed_w), step):
            cr.move_to(offset_x + x * scale, offset_y)
            cr.line_to(offset_x + x * scale, offset_y + bed_h * scale)
        for y in range(step, int(bed_h), step):
            cr.move_to(offset_x, offset_y + y * scale)
            cr.line_to(offset_x + bed_w * scale, offset_y + y * scale)
        cr.stroke()
        # Draw origin/cutter head marker (accent)
        cr.set_source_rgb(*self.PV_ACCENT)
        cr.set_line_width(3)
        # Map UI to preview: front = bottom, back = top
        if self.origin_front_left.get_active():
            ox, oy = offset_x, offset_y + bed_h * scale
            x_dir, y_dir = 1, -1
        elif self.origin_front_right.get_active():
            ox, oy = offset_x + bed_w * scale, offset_y + bed_h * scale
            x_dir, y_dir = -1, -1
        elif self.origin_center.get_active():
            ox, oy = offset_x + (bed_w * scale) / 2, offset_y + (bed_h * scale) / 2
            x_dir, y_dir = 1, -1
        elif self.origin_back_left.get_active():
            ox, oy = offset_x, offset_y
            x_dir, y_dir = 1, 1
        elif self.origin_back_right.get_active():
            ox, oy = offset_x + bed_w * scale, offset_y
            x_dir, y_dir = -1, 1
        else:
            ox, oy = offset_x, offset_y + bed_h * scale
            x_dir, y_dir = 1, -1
        # Draw cutter head circle
        cr.arc(ox, oy, 8, 0, 2 * 3.1416)
        cr.fill_preserve()
        cr.set_source_rgb(*self.PV_OUTLINE)
        cr.set_line_width(1.5)
        cr.stroke()
        # Crosshairs
        cr.set_source_rgb(*self.PV_CUT)
        cr.move_to(ox - 12, oy)
        cr.line_to(ox + 12, oy)
        cr.move_to(ox, oy - 12)
        cr.line_to(ox, oy + 12)
        cr.stroke()
        # Draw X (red) and Y (green) arrows responsively
        arrow_len = 40
        # X arrow (red)
        cr.set_source_rgb(*self.PV_X_ARROW)
        cr.set_line_width(3)
        cr.move_to(ox, oy)
        cr.line_to(ox + arrow_len * x_dir, oy)
        cr.stroke()
        cr.move_to(ox + arrow_len * x_dir, oy)
        cr.line_to(ox + (arrow_len - 10) * x_dir, oy - 7)
        cr.move_to(ox + arrow_len * x_dir, oy)
        cr.line_to(ox + (arrow_len - 10) * x_dir, oy + 7)
        cr.stroke()
        # Y arrow (green)
        cr.set_source_rgb(*self.PV_Y_ARROW)
        cr.set_line_width(3)
        cr.move_to(ox, oy)
        cr.line_to(ox, oy + arrow_len * y_dir)
        cr.stroke()
        cr.move_to(ox, oy + arrow_len * y_dir)
        cr.line_to(ox - 7, oy + (arrow_len - 10) * y_dir)
        cr.move_to(ox, oy + arrow_len * y_dir)
        cr.line_to(ox + 7, oy + (arrow_len - 10) * y_dir)
        cr.stroke()

    def create_tool_options_tab(self):
        """Creates a combined Tool Options tab with Z Axis, Spindle, and Tool Offset sections, using a single grid layout with section headers and unit labels."""
        frame, grid = self.create_frame("")
        row = 0
        # Z Axis Section Header
        z_label = Gtk.Label()
        z_label.set_markup('<b>Z Axis</b>')
        z_label.set_halign(Gtk.Align.START)
        grid.attach(z_label, 0, row, 3, 1)
        row += 1
        # Z Axis Type Selector
        z_type_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        z_type_label = Gtk.Label(label="Z Axis Type:")
        z_type_label.set_halign(Gtk.Align.START)
        self.z_mode_combo = Gtk.ComboBoxText()
        self.z_mode_combo.append_text("Servo")
        self.z_mode_combo.append_text("Stepper")
        z_type_box.pack_start(z_type_label, False, False, 0)
        z_type_box.pack_start(self.z_mode_combo, False, False, 0)
        grid.attach(z_type_box, 0, row, 3, 1)
        row += 1
        # Container for dynamic fields
        self.z_fields_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        grid.attach(self.z_fields_stack, 0, row, 3, 1)
        row += 1
        # Servo fields group
        self.servo_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        # Servo Score Position
        servo_score_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        servo_score_row.pack_start(Gtk.Label(label="Servo Score Position"), False, False, 0)
        self.servo_score_entry = Gtk.Entry()
        servo_score_row.pack_start(self.servo_score_entry, True, True, 0)
        servo_score_row.pack_start(Gtk.Label(label="°"), False, False, 0)
        self.servo_box.pack_start(servo_score_row, False, False, 0)
        # Servo Cut Position
        servo_cut_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        servo_cut_row.pack_start(Gtk.Label(label="Servo Cut Position"), False, False, 0)
        self.servo_cut_entry = Gtk.Entry()
        servo_cut_row.pack_start(self.servo_cut_entry, True, True, 0)
        servo_cut_row.pack_start(Gtk.Label(label="°"), False, False, 0)
        self.servo_box.pack_start(servo_cut_row, False, False, 0)
        # Servo Travel Position
        servo_travel_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        servo_travel_row.pack_start(Gtk.Label(label="Servo Travel Position"), False, False, 0)
        self.servo_travel_entry = Gtk.Entry()
        servo_travel_row.pack_start(self.servo_travel_entry, True, True, 0)
        servo_travel_row.pack_start(Gtk.Label(label="°"), False, False, 0)
        self.servo_box.pack_start(servo_travel_row, False, False, 0)
        # Servo Delay
        self.servo_delay_entry = Gtk.Entry()
        servo_delay_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        servo_delay_row.pack_start(Gtk.Label(label="Servo Delay (ms)"), False, False, 0)
        servo_delay_row.pack_start(self.servo_delay_entry, True, True, 0)
        servo_delay_row.pack_start(Gtk.Label(label="ms"), False, False, 0)
        self.servo_box.pack_start(servo_delay_row, False, False, 0)
        # Stepper fields group
        self.stepper_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        # Stepper Cut Height
        stepper_cut_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        stepper_cut_row.pack_start(Gtk.Label(label="Stepper Cut Height"), False, False, 0)
        self.z_stepper_cut_entry = Gtk.Entry()
        stepper_cut_row.pack_start(self.z_stepper_cut_entry, True, True, 0)
        stepper_cut_row.pack_start(Gtk.Label(label="mm"), False, False, 0)
        self.stepper_box.pack_start(stepper_cut_row, False, False, 0)
        # Stepper Score Height
        self.z_stepper_score_entry = Gtk.Entry()
        stepper_score_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        stepper_score_row.pack_start(Gtk.Label(label="Stepper Score Height"), False, False, 0)
        stepper_score_row.pack_start(self.z_stepper_score_entry, True, True, 0)
        stepper_score_row.pack_start(Gtk.Label(label="mm"), False, False, 0)
        self.stepper_box.pack_start(stepper_score_row, False, False, 0)
        # Stepper Travel Height
        stepper_travel_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        stepper_travel_row.pack_start(Gtk.Label(label="Stepper Travel Height"), False, False, 0)
        self.z_stepper_travel_entry = Gtk.Entry()
        stepper_travel_row.pack_start(self.z_stepper_travel_entry, True, True, 0)
        stepper_travel_row.pack_start(Gtk.Label(label="mm"), False, False, 0)
        self.stepper_box.pack_start(stepper_travel_row, False, False, 0)
        # Show/hide logic
        def update_z_fields_visibility(combo):
            for child in self.z_fields_stack.get_children():
                self.z_fields_stack.remove(child)
            mode_text = self.z_mode_combo.get_active_text()
            mode = mode_text.lower() if mode_text else "servo"
            if mode == "servo":
                self.z_fields_stack.pack_start(self.servo_box, False, False, 0)
            else:
                self.z_fields_stack.pack_start(self.stepper_box, False, False, 0)
            self.z_fields_stack.show_all()
        self.z_mode_combo.connect("changed", update_z_fields_visibility)
        update_z_fields_visibility(self.z_mode_combo)
        # Tool Offset Section Header
        tool_label = Gtk.Label()
        tool_label.set_markup('<b>Tool Offset</b>')
        tool_label.set_halign(Gtk.Align.START)
        grid.attach(tool_label, 0, row, 3, 1)
        row += 1
        # Tool Offset fields
        grid.attach(Gtk.Label(label="X-axis Offset"), 0, row, 1, 1)
        self.tool_offset_x_entry = Gtk.Entry()
        grid.attach(self.tool_offset_x_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Y-axis Offset"), 0, row, 1, 1)
        self.tool_offset_y_entry = Gtk.Entry()
        grid.attach(self.tool_offset_y_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Tool Diameter"), 0, row, 1, 1)
        self.tool_diameter_entry = Gtk.Entry()
        grid.attach(self.tool_diameter_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm"), 2, row, 1, 1)
        row += 1

        self.notebook.append_page(frame, Gtk.Label(label="Tool Options"))

    def create_speeds_and_limits_tab(self):
        """Creates the Speeds & Limits tab: feed speeds plus the safety margin."""
        frame, grid = self.create_frame("")
        row = 1
        # Speeds Section Header
        speeds_label = Gtk.Label()
        speeds_label.set_markup('<b>Speeds</b>')
        speeds_label.set_halign(Gtk.Align.START)
        grid.attach(speeds_label, 0, 0, 3, 1) # changed parameter 3 from row to 0
        # Speeds (all in mm/s)
        grid.attach(Gtk.Label(label="Travel Speed (Cutter Up)"), 0, row, 1, 1)
        self.travel_speed_entry = Gtk.Entry()
        grid.attach(self.travel_speed_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm/s"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Cutting Speed (Black Lines)"), 0, row, 1, 1)
        self.cutting_speed_entry = Gtk.Entry()
        grid.attach(self.cutting_speed_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm/s"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Scoring Speed (Red Lines)"), 0, row, 1, 1)
        self.scoring_speed_entry = Gtk.Entry()
        grid.attach(self.scoring_speed_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm/s"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Z Plunge Speed (Down)"), 0, row, 1, 1)
        self.z_plunge_speed_entry = Gtk.Entry()
        grid.attach(self.z_plunge_speed_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm/s"), 2, row, 1, 1)
        row += 1
        grid.attach(Gtk.Label(label="Z Raise Speed (Up)"), 0, row, 1, 1)
        self.z_raise_speed_entry = Gtk.Entry()
        grid.attach(self.z_raise_speed_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm/s"), 2, row, 1, 1)
        row += 1
        # Safety Section Header
        safety_label = Gtk.Label()
        safety_label.set_markup('<b>Safety</b>')
        safety_label.set_halign(Gtk.Align.START)
        grid.attach(safety_label, 0, row, 3, 1)
        row += 1
        # Safety Margin
        grid.attach(Gtk.Label(label="Safety Margin"), 0, row, 1, 1)
        self.safety_margin_entry = Gtk.Entry()
        grid.attach(self.safety_margin_entry, 1, row, 1, 1)
        grid.attach(Gtk.Label(label="mm"), 2, row, 1, 1)
        self.notebook.append_page(frame, Gtk.Label(label="Speeds & Limits"))

    def create_gcode_templates_tab(self):
        """Creates the G-code Templates tab: two clearly separated editors with a placeholder hint."""
        main_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_vbox.set_border_width(18)

        hint = Gtk.Label(xalign=0, wrap=True)
        hint.set_markup(
            '<span alpha="70%">Runs at the start and end of every job. Use settings as placeholders, '
            'e.g. <tt>{servo_travel}</tt> or <tt>{servo_delay}</tt>; they are filled in when you generate.</span>')
        main_vbox.pack_start(hint, False, False, 0)

        def editor(title):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.set_margin_top(10)
            heading = Gtk.Label(xalign=0)
            heading.set_markup(f"<b>{title}</b>")
            box.pack_start(heading, False, False, 0)
            buf = Gtk.TextBuffer()
            view = Gtk.TextView(buffer=buf, monospace=True)
            view.get_style_context().add_class("template")
            view.set_left_margin(10)
            view.set_right_margin(10)
            view.set_top_margin(8)
            view.set_bottom_margin(8)
            scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
            scroll.set_shadow_type(Gtk.ShadowType.NONE)
            scroll.get_style_context().add_class("well")
            scroll.set_min_content_height(120)
            scroll.add(view)
            box.pack_start(scroll, True, True, 0)
            return box, buf, view

        box_start, self.start_gcode_buffer, self.start_gcode_view = editor("Start G-code")
        box_end, self.end_gcode_buffer, self.end_gcode_view = editor("End G-code")
        main_vbox.pack_start(box_start, True, True, 0)
        main_vbox.pack_start(box_end, True, True, 0)
        self.notebook.append_page(main_vbox, Gtk.Label(label="G-code Templates"))

    def create_home_tab(self):
        """Creates the Home tab with a 2D G-code preview, generated G-code panel, and log panel."""
        # Main vertical container
        main_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        # Horizontal container for preview and right panel
        top_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        top_hbox.set_hexpand(True)
        top_hbox.set_vexpand(True)
        top_hbox.set_border_width(12)

        # --- 2D G-code preview (left) ---
        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        preview_box.get_style_context().add_class("card")
        preview_box.set_hexpand(True)
        preview_box.set_vexpand(True)
        preview_frame = preview_box

        self.gcode_preview = Gtk.DrawingArea()
        self.gcode_preview.set_size_request(500, 400)
        self.gcode_preview.set_hexpand(True)
        self.gcode_preview.set_vexpand(True)
        self.gcode_preview.connect("draw", self.on_gcode_preview_draw)
        # The preview area should always be shown, even if empty
        self.gcode_preview.show() 
        self.gcode_preview.add_events(
            Gdk.EventMask.SCROLL_MASK | 
            Gdk.EventMask.BUTTON_PRESS_MASK | 
            Gdk.EventMask.BUTTON_RELEASE_MASK | 
            Gdk.EventMask.POINTER_MOTION_MASK
        )
        self.gcode_preview.connect("scroll-event", self.on_gcode_preview_scroll)
        self.gcode_preview.connect("button-press-event", self.on_gcode_preview_button_press)
        self.gcode_preview.connect("button-release-event", self.on_gcode_preview_button_release)
        self.gcode_preview.connect("motion-notify-event", self.on_gcode_preview_motion)
        self.legend_strip = Gtk.DrawingArea()
        self.legend_strip.set_size_request(-1, 36)
        self.legend_strip.connect("draw", self.on_legend_draw)
        preview_box.pack_start(self.legend_strip, False, False, 0)
        preview_overlay = Gtk.Overlay()
        preview_overlay.add(self.gcode_preview)
        # Notifications stack up in the bottom-right corner of the preview
        self.toast_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.toast_stack.set_halign(Gtk.Align.END)
        self.toast_stack.set_valign(Gtk.Align.END)
        self.toast_stack.set_margin_end(14)
        self.toast_stack.set_margin_bottom(14)
        preview_overlay.add_overlay(self.toast_stack)
        preview_overlay.set_overlay_pass_through(self.toast_stack, True)
        self._toasts = {}
        preview_box.pack_start(preview_overlay, True, True, 0)

        # Summary line under the preview: design size, path counts, length and estimated time
        self.stats_label = Gtk.Label(xalign=0)
        self.stats_label.set_line_wrap(True)
        self.stats_label.set_margin_start(12)
        self.stats_label.set_margin_end(12)
        self.stats_label.set_margin_top(8)
        self.stats_label.set_margin_bottom(10)
        self.stats_label.set_valign(Gtk.Align.START)
        self.stats_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.stats_label.set_lines(2)
        # Constant height: the text swaps between "Settings changed" and the stats, and a
        # one- vs two-line difference used to resize the preview (the flash on Generate).
        self.stats_label.set_size_request(-1, 44)
        preview_box.pack_start(self._build_position_bar(), False, False, 0)
        preview_box.pack_start(self.stats_label, False, False, 0)
        top_hbox.pack_start(preview_frame, True, True, 0)

        # --- Right panel: G-code and log ---
        right_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        right_vbox.set_hexpand(True)

        # G-code panel
        gcode_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        gcode_card.get_style_context().add_class("card")
        self.gcode_text_buffer = Gtk.TextBuffer()
        self.gcode_text_view = Gtk.TextView(buffer=self.gcode_text_buffer)
        self.gcode_text_view.set_editable(True)
        self.gcode_text_view.set_cursor_visible(True)
        self.gcode_text_view.set_monospace(True)
        self.gcode_text_view.get_style_context().add_class("gcode")
        self.gcode_text_view.set_left_margin(12)
        self.gcode_text_view.set_right_margin(12)
        self.gcode_text_view.set_top_margin(10)
        self.gcode_text_view.set_bottom_margin(10)
        self._create_gcode_tags()
        self._skip_highlight = False
        self._highlight_timer = None
        self.gcode_text_buffer.connect("changed", self._on_gcode_buffer_changed)
        gcode_scroll = Gtk.ScrolledWindow()
        gcode_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        gcode_scroll.set_hexpand(True)
        gcode_scroll.set_vexpand(True)
        gcode_scroll.set_min_content_height(500)
        gcode_scroll.add(self.gcode_text_view)

        # Copy-to-clipboard button floating in the top-right corner of the G-code panel
        gcode_overlay = Gtk.Overlay()
        gcode_overlay.add(gcode_scroll)
        self.copy_button = Gtk.Button()
        self.copy_button.set_image(Gtk.Image.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON))
        self.copy_button.set_always_show_image(True)
        self.copy_button.set_relief(Gtk.ReliefStyle.NONE)
        self.copy_button.get_style_context().add_class("copy-btn")
        self.copy_button.set_tooltip_text("Copy G-code to clipboard")
        self.copy_button.set_halign(Gtk.Align.END)
        self.copy_button.set_valign(Gtk.Align.START)
        self.copy_button.set_margin_top(8)
        self.copy_button.set_margin_end(18)
        self.copy_button.connect("clicked", self.on_copy_clicked)
        gcode_overlay.add_overlay(self.copy_button)
        gcode_card.pack_start(gcode_overlay, True, True, 0)
        right_vbox.pack_start(gcode_card, True, True, 0)

        top_hbox.pack_start(right_vbox, True, True, 0)
        main_vbox.pack_start(top_hbox, True, True, 0)

        self.notebook.insert_page(main_vbox, Gtk.Label(label="Home"), 0)

    def create_button_panel(self):
        """Creates the bottom row with Auto Center, Generate and Export G-code buttons."""
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        button_box.set_halign(Gtk.Align.FILL)
        button_box.set_margin_top(2)

        # --- Export G-code button (primary action, far right) ---
        export_button = Gtk.Button(label="Export G-code")
        export_button.get_style_context().add_class("suggested-action")
        export_button.connect("clicked", self.on_export_clicked)
        self.export_button = export_button
        button_box.pack_end(export_button, False, False, 0)

        # --- Generate G-code button with overlay ---
        self.generate_button = Gtk.Button(label="Generate G-code")
        self.generate_button.connect("clicked", self.on_generate_clicked)
        self.generate_button_overlay = Gtk.Overlay()
        self.generate_button_overlay.add(self.generate_button)
        # Progress haze overlay
        self.progress_haze = Gtk.DrawingArea()
        self.progress_haze.set_no_show_all(True)
        self.progress_haze.set_opacity(0.5)
        self.progress_haze.connect("draw", self.on_progress_haze_draw)
        self.generate_button_overlay.add_overlay(self.progress_haze)
        self.progress_fraction = 0.0
        self.progress_animating = False
        self.progress_haze.hide()  # Ensure haze is hidden at startup
        # Pack this before export button
        button_box.pack_end(self.generate_button_overlay, False, False, 0)

        # --- Auto Center button ---
        # View tools sit on the left, actions on the right
        self.fit_view_button = Gtk.Button(label="Fit View")
        self.fit_view_button.set_tooltip_text("Reset zoom and pan (Ctrl+0)")
        self.fit_view_button.connect("clicked", self.on_fit_view_clicked)
        button_box.pack_start(self.fit_view_button, False, False, 0)

        self.auto_center_button = Gtk.Button(label="Auto Center")
        self.auto_center_button.connect("clicked", self.on_auto_center_clicked)
        button_box.pack_start(self.auto_center_button, False, False, 0)

        return button_box

    def on_progress_haze_draw(self, widget, cr):
        alloc = widget.get_allocation()
        width = alloc.width
        height = alloc.height
        # Draw accent-colored haze from left to progress_fraction
        cr.set_source_rgba(1.0, 0.69, 0.0, 0.45)
        cr.rectangle(0, 0, width * self.progress_fraction, height)
        cr.fill()

    def start_progress(self):
        self.progress_fraction = 0.0
        self.progress_animating = True
        self.progress_haze.show()
        self.generate_button.set_sensitive(False)
        self._update_export_state()
        # Disable auto center button during generation
        self.auto_center_button.set_sensitive(False) 
        self._progress_tick()

    def stop_progress(self):
        self.progress_animating = False
        self.progress_haze.hide()
        self.generate_button.set_sensitive(True)
        self._update_export_state()
        # Re-enable auto center button after generation
        self.auto_center_button.set_sensitive(True) 
        self.progress_fraction = 0.0
        self.progress_haze.queue_draw()

    def _progress_tick(self):
        if not self.progress_animating:
            return False
        self.progress_fraction += 0.04
        if self.progress_fraction > 1.0:
            self.progress_fraction = 1.0
        self.progress_haze.queue_draw()
        if self.progress_fraction < 1.0:
            # Continue animation
            GLib.timeout_add(30, self._progress_tick)
        return False

    def on_generate_clicked(self, widget):
        """Handler for the 'Generate G-code' button."""
        self._generate_gcode_from_current_paths()

    def on_auto_center_clicked(self, widget):
        """Handler for the 'Auto Center' button."""
        # Always re-center the objects on the bed, not just reset the view
        try:
            current_config = self.get_config_from_ui()
            cut_paths, score_paths = self.svg_parser.get_paths_by_color()
            bed_w = float(current_config.get("bed_width", 300))
            bed_h = float(current_config.get("bed_height", 200))
            margin = float(current_config.get("safety_margin", 5))
            centered_cut_paths, centered_score_paths = self.center_paths_on_bed(cut_paths, score_paths, bed_w, bed_h, margin)
            self.generated_cut_paths = centered_cut_paths
            self.generated_score_paths = centered_score_paths
            self.gcode_generated = True
            self.gcode_preview_zoom = 1.0
            self.gcode_preview_offset = [0, 0]
            self._sync_position_fields()
            self._mark_stale()
            GLib.idle_add(self.gcode_preview.queue_draw)
            logging.info("Objects centered on bed.")
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            logging.error(f"Error during auto-centering: {e}")
            logging.error(tb)
            GLib.idle_add(self.gcode_preview.queue_draw)
    def _generate_gcode_from_current_paths(self):
        """
        Generates G-code from the current internal paths (self.generated_cut_paths, self.generated_score_paths).
        Triggers progress indicator.
        """
        if self.progress_animating:
            return  # a generation is already running

        # Read and validate the UI on the main thread (GTK widgets are not thread-safe)
        errors = self._validate_ui()
        if errors:
            for err in errors:
                logging.error(err)
            return
        current_config = self.get_config_from_ui()

        self.start_progress() # Show progress indicator

        def generate_gcode_bg():
            try:

                if not self.generated_cut_paths and not self.generated_score_paths:
                    GLib.idle_add(self.stop_progress)
                    msg = "No paths available to generate G-code. Please select objects and/or auto-center first."
                    logging.warning(msg) # Log as warning, will be displayed as info
                    return

                bed_w = float(current_config.get("bed_width", 300))
                bed_h = float(current_config.get("bed_height", 200))
                margin = float(current_config.get("safety_margin", 5))

                # Perform boundary check
                all_points_for_check = []
                for path_list in [self.generated_cut_paths, self.generated_score_paths]:
                    if path_list: # Ensure path_list is not None or empty
                        for path in path_list:
                            for subpath in path:
                                all_points_for_check.extend(subpath)

                out_of_bounds = False
                if all_points_for_check:
                    for x, y in all_points_for_check:
                        # Check if any point is outside the safe area
                        if not (margin <= x <= bed_w - margin and margin <= y <= bed_h - margin):
                            out_of_bounds = True
                            break
                
                if out_of_bounds:
                    # The red preview and its single notice already say so; just don't generate
                    GLib.idle_add(self.stop_progress)
                    return

                # Generate G-code using the already prepared (e.g., centered) paths
                gcode, stats = self.gcode_logic.generate(current_config, self.generated_cut_paths, self.generated_score_paths)

                GLib.idle_add(self.set_gcode_text, gcode, stats, self.generated_cut_paths, self.generated_score_paths)
                GLib.idle_add(self.stop_progress)
                logging.info("G-code generated.")

            except Exception as e:
                GLib.idle_add(self.stop_progress)
                import traceback
                tb = traceback.format_exc()
                logging.error(f"Error during G-code generation: {e}") # Log as error
                if not isinstance(e, ValueError):
                    logging.error(tb) # Log traceback only for unexpected errors

        threading.Thread(target=generate_gcode_bg, daemon=True).start()


    def show_toast(self, message, level="info", actions=(), timeout=5.0, key=None):
        """Shows a dismissible notification in the corner of the preview. Returns the toast."""
        key = key or (level, message)
        existing = self._toasts.get(key)
        if existing is not None and not existing.gone:
            existing.restart()
            return existing
        while len(self._toasts) >= 4:   # keep the stack short
            oldest = next(iter(self._toasts.values()))
            oldest.dismiss()
        toast = _Toast(self.toast_stack, message, level, actions, timeout,
                       lambda t, k=key: self._toast_gone(k, t))
        self._toasts[key] = toast
        return toast

    def _toast_gone(self, key, toast):
        self._toasts.pop(key, None)
        if key == "oob" and toast.by_user:
            self._oob_dismissed = True   # the user closed it; stay quiet until the design is back inside

    def _sync_oob_notice(self):
        """The one and only out-of-bounds notice: shown while the design is outside the cutting area,
        gone the moment it is back inside."""
        bad = getattr(self, "_preview_oob", False)
        toast = self._toasts.get("oob")
        if bad:
            if toast is None and not getattr(self, "_oob_dismissed", False):
                self.show_toast("Outside the cutting area. Move the design inside the dashed line.",
                                "error", timeout=0, key="oob")
        else:
            self._oob_dismissed = False
            if toast is not None:
                toast.dismiss(instant=True)
        return False

    def log_message(self, msg, level="info"):
        """Problems pop up as toasts; info messages are ignored."""
        if level in ("error", "critical"):
            self.show_toast(msg, "error", timeout=9)
        elif level == "warning":
            self.show_toast(msg, "warning", timeout=7)
        return False

    def _set_stats(self, markup):
        """Sets the summary line under the preview."""
        self._stats_markup = markup
        self.stats_label.set_markup(markup)

    def on_export_clicked(self, widget):
        """Handler for the 'Export G-code' button."""
        # 1. Get current config from UI
        current_config = self.get_config_from_ui()
        
        gcode_to_export = ""
        if hasattr(self, 'gcode_text_buffer'):
            gcode_to_export = self.gcode_text_buffer.get_text(
                self.gcode_text_buffer.get_start_iter(),
                self.gcode_text_buffer.get_end_iter(),
                False
            )
        
        if not gcode_to_export.strip():
            logging.error("No G-code to export.") # Log as error
            return

        if self._stale:
            logging.warning("Settings or the design changed since the last Generate - press Generate before exporting.")
            return
        self.show_export_dialog(gcode_to_export, None) # Stats are not directly used in show_export_dialog

    # ------------------------------------------------------------------ export
    @staticmethod
    def _dbus_name_available(name):
        """True if a D-Bus service is running or can be started on demand."""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

            def call(method, params, reply_type):
                return bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                     method, params, GLib.VariantType(reply_type),
                                     Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]
            return bool(call("NameHasOwner", GLib.Variant("(s)", (name,)), "(b)")
                        or name in call("ListActivatableNames", None, "(as)"))
        except Exception:
            return False

    def _choose_export_path(self, start_dir, filename):
        """Asks where to save. Uses the desktop's own dialog: KDE's via the portal, else kdialog, else GTK's."""
        if not os.path.isdir(start_dir):
            start_dir = os.path.expanduser("~")
        on_kde = "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        kdialog = shutil.which("kdialog")
        if on_kde and kdialog and not self._dbus_name_available("org.freedesktop.impl.portal.desktop.kde"):
            try:
                result = subprocess.run(
                    [kdialog, "--title", "Export G-code", "--getsavefilename",
                     os.path.join(start_dir, filename), "*.gcode *.gc *.nc|G-code files\n*|All files"],
                    capture_output=True, text=True)
                return result.stdout.strip() or None  # exit code 1 / empty output means cancelled
            except OSError as e:
                logging.debug(f"kdialog failed, using the GTK dialog: {e}")

        # GtkFileChooserNative goes through xdg-desktop-portal (GTK_USE_PORTAL=1), which shows
        # the native KDE/GNOME dialog; without a portal it quietly falls back to GTK's own.
        dialog = Gtk.FileChooserNative.new("Export G-code", self, Gtk.FileChooserAction.SAVE, "_Save", "_Cancel")
        gcode_filter = Gtk.FileFilter()
        gcode_filter.set_name("G-code (*.gcode, *.gc, *.nc)")
        for pattern in ("*.gcode", "*.gc", "*.nc"):
            gcode_filter.add_pattern(pattern)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        dialog.add_filter(gcode_filter)
        dialog.add_filter(all_filter)
        dialog.set_current_folder(start_dir)
        dialog.set_current_name(filename)
        dialog.set_do_overwrite_confirmation(True)
        response = dialog.run()
        path = dialog.get_filename() if response == Gtk.ResponseType.ACCEPT else None
        dialog.destroy()
        return path

    def show_export_dialog(self, gcode, stats):  # stats kept for compatibility
        """Asks where to save, writes the G-code, then shows the 'Exported' popup."""
        last_export = self.config_manager.get_last_export_info()
        filename = self._choose_export_path(last_export.get('dir', os.path.expanduser('~')),
                                            last_export.get('filename', 'output.gcode'))
        if not filename:
            return
        if not os.path.splitext(filename)[1]:
            filename += ".gcode"
        try:
            with open(filename, 'w') as f:
                f.write(gcode)
                f.flush()
                os.fsync(f.fileno())  # make sure it is really on the drive before anyone pulls it out
        except OSError as e:
            logging.error(f"Could not write {filename}: {e}")
            return
        self.config_manager.save_last_export_info(os.path.dirname(filename), os.path.basename(filename))
        self.log_message(f"G-code exported to {filename}")
        self._show_export_done(filename)

    def _show_export_done(self, filename):
        """Toast in the corner of the preview: where the file went, Open Folder, and Eject for USB drives."""
        drive = removable_drive.find_removable(filename)
        name = os.path.basename(filename)
        text = f"Exported {name}" + (f" to {drive['label']}" if drive else "")

        def open_folder(_toast, _btn):
            uri = GLib.filename_to_uri(os.path.dirname(filename), None)
            try:
                Gtk.show_uri_on_window(self, uri, Gdk.CURRENT_TIME)
            except GLib.Error as e:
                logging.warning(f"Could not open the folder: {e.message}")

        def on_eject(toast, btn):
            btn.set_sensitive(False)
            toast.set_busy(True)
            toast.update(f"Ejecting {drive['label']}...", "info")

            def finished(ok, message):
                target = toast if not toast.gone else self.show_toast("", "info", timeout=5)
                target.set_busy(False)
                if ok:
                    target.update(f"Safe to remove {drive['label']}", "success")
                    target.set_actions([])
                else:
                    target.update(f"Could not eject {drive['label']}: {message}", "error")
                    target.set_actions([("Retry", on_eject)])
                target.timeout = 8
                target.restart()
                return False

            def worker():
                ok, message = removable_drive.eject(drive)
                GLib.idle_add(finished, ok, message)
            threading.Thread(target=worker, daemon=True).start()

        actions = [("Open Folder", open_folder)]
        if drive and removable_drive.can_eject():
            actions.append((f"Eject {drive['label']}", on_eject))
        self.show_toast(text, "success", actions=actions, timeout=7, key=("export", filename))

    def on_dialog_close(self, widget):
        """Saves configuration when the dialog is closed."""
        current_config = self.get_config_from_ui()
        self.config_manager.save_config(current_config)

    def load_config_to_ui(self):
        """Populates the UI fields from the loaded config dictionary."""
        c = self.config
        # Bed & Origin
        self.bed_width_entry.set_text(c.get("bed_width", "300"))
        self.bed_height_entry.set_text(c.get("bed_height", "200"))
        origin = c.get("origin_point", "front_left")
        if origin == "front_left": self.origin_front_left.set_active(True)
        elif origin == "front_right": self.origin_front_right.set_active(True)
        elif origin == "center": self.origin_center.set_active(True)
        elif origin == "back_left": self.origin_back_left.set_active(True)
        elif origin == "back_right": self.origin_back_right.set_active(True)
        else: self.origin_front_left.set_active(True)
        # Servo
        self.servo_score_entry.set_text(c.get("servo_score", "60"))
        self.servo_cut_entry.set_text(c.get("servo_cut", "45"))
        self.servo_travel_entry.set_text(c.get("servo_travel", "120"))
        self.servo_delay_entry.set_text(str(c.get("servo_delay", "") or "200"))
        # Tool
        self.tool_offset_x_entry.set_text(c.get("tool_offset_x", "0"))
        self.tool_offset_y_entry.set_text(c.get("tool_offset_y", "0"))
        self.tool_diameter_entry.set_text(c.get("tool_diameter", "1"))
        # Speeds (set as mm/s)
        self.travel_speed_entry.set_text(c.get("travel_speed", "3000"))
        self.z_plunge_speed_entry.set_text(c.get("z_plunge_speed", "20"))
        self.z_raise_speed_entry.set_text(c.get("z_raise_speed", "20"))
        self.cutting_speed_entry.set_text(c.get("cutting_speed", "1500"))
        self.scoring_speed_entry.set_text(c.get("scoring_speed", "800"))
        # Safety Margin
        self.safety_margin_entry.set_text(c.get("safety_margin", "5"))
        # G-code Templates
        self.start_gcode_buffer.set_text(c.get("start_gcode", ""))
        self.end_gcode_buffer.set_text(c.get("end_gcode", ""))
        # Z Axis Mode
        z_mode = c.get("z_mode", "servo")
        self.z_mode_combo.set_active(0 if z_mode == "servo" else 1)
        # Ensure correct visibility after setting z_mode_combo
        if hasattr(self, 'update_z_fields_visibility'):
            self.update_z_fields_visibility()
        else:
            # fallback: call the function directly if defined locally
            try:
                update_z_fields_visibility = self.__class__.__dict__.get('update_z_fields_visibility')
                if update_z_fields_visibility:
                    update_z_fields_visibility(self)
            except Exception:
                pass
        if hasattr(self, "z_stepper_cut_entry"): self.z_stepper_cut_entry.set_text(c.get("z_stepper_cut_height", "-2.0"))
        if hasattr(self, "z_stepper_score_entry"): self.z_stepper_score_entry.set_text(c.get("z_stepper_score_height", "10"))
        if hasattr(self, "z_stepper_travel_entry"): self.z_stepper_travel_entry.set_text(c.get("z_stepper_travel_height", "5.0"))
        # Spindle Speed
        # Units and additional settings
        if hasattr(self, "units_combo"): self.units_combo.set_active(int(c.get("units", 0)))
        if hasattr(self, "plunge_speed_entry"): self.plunge_speed_entry.set_text(c.get("plunge_speed", "500"))
        if hasattr(self, "score_line_color"): self.score_line_color = c.get("score_line_color", "#00FF00")
        if hasattr(self, "cut_line_color"): self.cut_line_color = c.get("cut_line_color", "#FF0000")
        

    def get_config_from_ui(self):
        """Gathers all values from the UI and returns a config dictionary. Stores speeds in mm/s (no conversion)."""
        config = {}
        # Bed & Origin
        # Fields the preview math depends on fall back to the last valid value while being edited
        config["bed_width"] = self._valid_number("bed_width", self.bed_width_entry.get_text(), "300")
        config["bed_height"] = self._valid_number("bed_height", self.bed_height_entry.get_text(), "200")
        if self.origin_front_left.get_active():
            config["origin_point"] = "front_left"
        elif self.origin_front_right.get_active():
            config["origin_point"] = "front_right"
        elif self.origin_center.get_active():
            config["origin_point"] = "center"
        elif self.origin_back_left.get_active():
            config["origin_point"] = "back_left"
        elif self.origin_back_right.get_active():
            config["origin_point"] = "back_right"
        else:
            config["origin_point"] = "front_left"
        # Servo (only new fields)
        config["servo_delay"] = self.servo_delay_entry.get_text()
        config["servo_score"] = self.servo_score_entry.get_text()
        config["servo_cut"] = self.servo_cut_entry.get_text()
        config["servo_travel"] = self.servo_travel_entry.get_text()
        # Tool
        config["tool_offset_x"] = self.tool_offset_x_entry.get_text()
        config["tool_offset_y"] = self.tool_offset_y_entry.get_text()
        config["tool_diameter"] = self.tool_diameter_entry.get_text()
        # Speeds (store as mm/s, no conversion)
        config["travel_speed"] = self.travel_speed_entry.get_text()
        config["z_plunge_speed"] = self.z_plunge_speed_entry.get_text()
        config["z_raise_speed"] = self.z_raise_speed_entry.get_text()
        config["cutting_speed"] = self.cutting_speed_entry.get_text()
        config["scoring_speed"] = self.scoring_speed_entry.get_text()
        # Safety Margin
        config["safety_margin"] = self._valid_number("safety_margin", self.safety_margin_entry.get_text(), "5", positive=False)
        # G-code Templates
        config["start_gcode"] = self.start_gcode_buffer.get_text(self.start_gcode_buffer.get_start_iter(), self.start_gcode_buffer.get_end_iter(), False)
        config["end_gcode"] = self.end_gcode_buffer.get_text(self.end_gcode_buffer.get_start_iter(), self.end_gcode_buffer.get_end_iter(), False)
        # Z Axis Mode
        config["z_mode"] = self.z_mode_combo.get_active_text().lower()
        # Stepper Z values
        config["z_stepper_cut_height"] = self.z_stepper_cut_entry.get_text() if hasattr(self, "z_stepper_cut_entry") else "-2.0"
        config["z_stepper_travel_height"] = self.z_stepper_travel_entry.get_text() if hasattr(self, "z_stepper_travel_entry") else "5.0"
        config["z_stepper_score_height"] = self.z_stepper_score_entry.get_text() if hasattr(self, "z_stepper_score_entry") else "10"
        # Spindle Speed
        # Additional settings
        config["units"] = getattr(self, "units_combo", None).get_active() if hasattr(self, "units_combo") else 0
        config["plunge_speed"] = getattr(self, "plunge_speed_entry", None).get_text() if hasattr(self, "plunge_speed_entry") else "500"
        config["score_line_color"] = getattr(self, "score_line_color", None) if hasattr(self, "score_line_color") else "#00FF00"
        config["cut_line_color"] = getattr(self, "cut_line_color", None) if hasattr(self, "cut_line_color") else "#FF0000"
        return config

    def on_gcode_preview_scroll(self, widget, event):
        # This handles zooming the view
        if event.direction == Gdk.ScrollDirection.UP:
            factor = 1.1
        elif event.direction == Gdk.ScrollDirection.DOWN:
            factor = 1/1.1
        else:
            return True
        
        # Get mouse position in widget coordinates
        mx, my = event.x, event.y
        w, h = widget.get_allocated_width(), widget.get_allocated_height()

        # Get current transformation parameters from on_gcode_preview_draw logic
        config = self.get_config_from_ui()
        bed_w = float(config.get("bed_width", 300))
        bed_h = float(config.get("bed_height", 200))

        scale_base = min(w / bed_w, h / bed_h) * 0.9
        offset_x_base = (w - bed_w * scale_base) / 2
        offset_y_base = (h - bed_h * scale_base) / 2

        # Calculate coordinates relative to the bed's origin, considering current pan and zoom
        # First, un-apply the base offset and current pan offset to get screen-relative to bed's top-left
        screen_x_relative_to_bed_top_left = mx - offset_x_base - self.gcode_preview_offset[0]
        screen_y_relative_to_bed_top_left = my - offset_y_base - self.gcode_preview_offset[1]

        # Then, convert screen-relative to bed units, considering current zoom and base scale
        bed_x_at_mouse = screen_x_relative_to_bed_top_left / (scale_base * self.gcode_preview_zoom)
        bed_y_at_mouse = screen_y_relative_to_bed_top_left / (scale_base * self.gcode_preview_zoom)

        # Apply new zoom
        new_zoom = self.gcode_preview_zoom * factor
        # Limit zoom to a reasonable range (min 1.0x, max 10x)
        self.gcode_preview_zoom = max(self.GCODE_PREVIEW_MIN_ZOOM, min(new_zoom, 10.0))

        # Recalculate new screen position of the point that was under the mouse
        new_screen_x_relative_to_bed_top_left = bed_x_at_mouse * (scale_base * self.gcode_preview_zoom)
        new_screen_y_relative_to_bed_top_left = bed_y_at_mouse * (scale_base * self.gcode_preview_zoom)

        # Adjust pan offset so that the point under the mouse stays under the mouse
        self.gcode_preview_offset[0] += (screen_x_relative_to_bed_top_left - new_screen_x_relative_to_bed_top_left)
        self.gcode_preview_offset[1] += (screen_y_relative_to_bed_top_left - new_screen_y_relative_to_bed_top_left)

        # Clamp pan so the bed's edge never leaves the viewport (same as in on_gcode_preview_motion)
        bed_px = bed_w * scale_base * self.gcode_preview_zoom
        bed_py = bed_h * scale_base * self.gcode_preview_zoom
        if bed_px <= w:
            self.gcode_preview_offset[0] = 0
        else:
            min_offset_x = w - (offset_x_base + bed_px)
            max_offset_x = -offset_x_base
            self.gcode_preview_offset[0] = min(max(self.gcode_preview_offset[0], min_offset_x), max_offset_x)
        if bed_py <= h:
            self.gcode_preview_offset[1] = 0
        else:
            min_offset_y = h - (offset_y_base + bed_py)
            max_offset_y = -offset_y_base
            self.gcode_preview_offset[1] = min(max(self.gcode_preview_offset[1], min_offset_y), max_offset_y)

        self.gcode_preview.queue_draw()
        return True

    def _get_current_paths_screen_bounds(self, widget_width, widget_height):
        """
        Calculates the bounding box of the currently generated paths in screen pixel coordinates.
        Returns (min_x_screen, min_y_screen, max_x_screen, max_y_screen) or None if no paths.
        """
        all_points = []
        if self.generated_cut_paths:
            for path in self.generated_cut_paths:
                for subpath in path:
                    all_points.extend(subpath)
        if self.generated_score_paths:
            for path in self.generated_score_paths:
                for subpath in path:
                    all_points.extend(subpath)

        if not all_points:
            return None

        min_x_bed = min(pt[0] for pt in all_points)
        max_x_bed = max(pt[0] for pt in all_points)
        min_y_bed = min(pt[1] for pt in all_points)
        max_y_bed = max(pt[1] for pt in all_points)

        # Get current transformation parameters from on_gcode_preview_draw logic
        config = self.get_config_from_ui()
        bed_w = float(config.get("bed_width", 300))
        bed_h = float(config.get("bed_height", 200))

        scale_base = min(widget_width / bed_w, widget_height / bed_h) * 0.9
        offset_x_base = (widget_width - bed_w * scale_base) / 2
        offset_y_base = (widget_height - bed_h * scale_base) / 2

        current_scale = scale_base * self.gcode_preview_zoom
        current_offset_x = offset_x_base + self.gcode_preview_offset[0]
        current_offset_y = offset_y_base + self.gcode_preview_offset[1]

        # Transform bed coordinates to screen coordinates
        min_x_screen = min_x_bed * current_scale + current_offset_x
        max_x_screen = max_x_bed * current_scale + current_offset_x
        min_y_screen = min_y_bed * current_scale + current_offset_y
        max_y_screen = max_y_bed * current_scale + current_offset_y

        return (min_x_screen, min_y_screen, max_x_screen, max_y_screen)


    def on_gcode_preview_button_press(self, widget, event):
        # This handles panning the view (middle click) and dragging the object (left click)
        if event.button == 2:  # Middle mouse button for view pan
            self.gcode_preview_drag = True
            self.gcode_preview_last = (event.x, event.y)
        elif event.button == 1: # Left mouse button for object drag
            if self.generated_cut_paths or self.generated_score_paths:
                widget_width = widget.get_allocated_width()
                widget_height = widget.get_allocated_height()
                bounds = self._get_current_paths_screen_bounds(widget_width, widget_height)
                
                if bounds:
                    min_x_s, min_y_s, max_x_s, max_y_s = bounds
                    # Check if the click is within the object's screen-space bounding box
                    if min_x_s <= event.x <= max_x_s and min_y_s <= event.y <= max_y_s:
                        self.is_object_dragging = True
                        self.drag_last_mouse_x = event.x
                        self.drag_last_mouse_y = event.y
        return True

    def on_gcode_preview_button_release(self, widget, event):
        # This stops view panning or object dragging
        if event.button == 2: # Middle mouse button for view pan
            self.gcode_preview_drag = False
        elif event.button == 1:
            if self.is_object_dragging:
                self.is_object_dragging = False
                # After dragging, regenerate G-code to reflect new position
                self._generate_gcode_from_current_paths()
        return True

    def on_gcode_preview_motion(self, widget, event):
        # This handles motion for both view panning and object dragging
        if self.gcode_preview_drag: # View panning (middle click)
            dx = event.x - self.gcode_preview_last[0]
            dy = event.y - self.gcode_preview_last[1]
            self.gcode_preview_offset[0] += dx
            self.gcode_preview_offset[1] += dy
            self.gcode_preview_last = (event.x, event.y)


            # Inkscape-style: allow panning so any part of the bed can be centered, but never pan beyond the bed's edge
            w = widget.get_allocated_width()
            h = widget.get_allocated_height()
            config = self.get_config_from_ui()
            bed_w = float(config.get("bed_width", 300))
            bed_h = float(config.get("bed_height", 200))
            scale_base = min(w / bed_w, h / bed_h) * 0.9
            offset_x_base = (w - bed_w * scale_base) / 2
            offset_y_base = (h - bed_h * scale_base) / 2
            current_scale = scale_base * self.gcode_preview_zoom
            bed_px = bed_w * current_scale
            bed_py = bed_h * current_scale

            # The offset is applied to the scene after centering the bed in the viewport
            # We want to clamp so the bed's edge never leaves the viewport
            if bed_px <= w:
                # Bed smaller than viewport: center and lock pan
                self.gcode_preview_offset[0] = 0
            else:
                min_offset_x = w - (offset_x_base + bed_px)
                max_offset_x = -offset_x_base
                self.gcode_preview_offset[0] = min(max(self.gcode_preview_offset[0], min_offset_x), max_offset_x)
            if bed_py <= h:
                self.gcode_preview_offset[1] = 0
            else:
                min_offset_y = h - (offset_y_base + bed_py)
                max_offset_y = -offset_y_base
                self.gcode_preview_offset[1] = min(max(self.gcode_preview_offset[1], min_offset_y), max_offset_y)

            self.gcode_preview.queue_draw()
        elif self.is_object_dragging: # Object dragging (left click)
            if self.generated_cut_paths or self.generated_score_paths:
                # Get current bed dimensions and scale factor for conversion
                width = widget.get_allocated_width()
                height = widget.get_allocated_height()
                config = self.get_config_from_ui()
                bed_w = float(config.get("bed_width", 300))
                bed_h = float(config.get("bed_height", 200))
                scale_base = min(width / bed_w, height / bed_h) * 0.9 # Base scale from bed units to preview pixels
                zoom = self.gcode_preview_zoom # Current zoom level of the view

                dx_screen = event.x - self.drag_last_mouse_x
                dy_screen = event.y - self.drag_last_mouse_y

                # Convert screen pixel delta to bed units delta, accounting for current zoom and base scale
                dx_bed_units = dx_screen / (scale_base * zoom)
                dy_bed_units = dy_screen / (scale_base * zoom)

                # Apply translation directly to the stored path data
                self.generated_cut_paths = self._translate_paths(self.generated_cut_paths, dx_bed_units, dy_bed_units)
                self.generated_score_paths = self._translate_paths(self.generated_score_paths, dx_bed_units, dy_bed_units)

                self.drag_last_mouse_x = event.x
                self.drag_last_mouse_y = event.y
                self._sync_position_fields()
                self._mark_stale()
                self.gcode_preview.queue_draw()
        return True

    def _translate_paths(self, paths, dx, dy):
        """Helper to translate all points in a list of paths by (dx, dy)."""
        if not paths:
            return []
        new_paths = []
        for path in paths:
            new_subpaths = []
            for subpath in path:
                new_points = []
                for x, y in subpath:
                    new_points.append((x + dx, y + dy))
                new_subpaths.append(new_points)
            new_paths.append(new_subpaths)
        return new_paths

    # ------------------------------------------------------------ object position
    def _origin_frame(self, config):
        """Origin point and axis directions in preview coordinates: (ox, oy, x_dir, y_dir)."""
        try:
            bed_w = float(config.get("bed_width", 300))
            bed_h = float(config.get("bed_height", 200))
        except (TypeError, ValueError):
            bed_w, bed_h = 300.0, 200.0
        return {
            "front_left": (0, bed_h, 1, -1),
            "front_right": (bed_w, bed_h, -1, -1),
            "center": (bed_w / 2, bed_h / 2, 1, -1),
            "back_left": (0, 0, 1, 1),
            "back_right": (bed_w, 0, -1, 1),
        }.get(config.get("origin_point", "front_left"), (0, bed_h, 1, -1))

    def _paths_bbox(self):
        """(min_x, max_x, min_y, max_y) of every cut and score point, or None."""
        pts = [pt for plist in (self.generated_cut_paths or [], self.generated_score_paths or [])
               for path in plist for sub in path for pt in sub]
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), max(xs), min(ys), max(ys)

    def _build_position_bar(self):
        """Clean 'Position  X [ ] mm  Y [ ] mm' row under the preview."""
        bar = Gtk.Box(spacing=8)
        bar.set_margin_start(12)
        bar.set_margin_end(12)
        bar.set_margin_top(8)
        title = Gtk.Label()
        title.set_markup('<span alpha="60%">Position</span>')
        bar.pack_start(title, False, False, 0)
        self._updating_position = False
        self.pos_spins = {}
        for axis in ("X", "Y"):
            lbl = Gtk.Label()
            lbl.set_markup(f"<b>{axis}</b>")
            bar.pack_start(lbl, False, False, 0)
            adj = Gtk.Adjustment(value=0, lower=-100000, upper=100000, step_increment=1, page_increment=10)
            spin = Gtk.SpinButton(adjustment=adj, digits=1)
            spin.set_numeric(True)
            spin.set_width_chars(8)
            spin.set_tooltip_text(f"{axis} position of the design's center, in machine coordinates "
                                  f"(measured from the origin point). Enter a value or use the arrows.")
            spin.connect("value-changed", self._on_position_changed)
            bar.pack_start(spin, False, False, 0)
            unit = Gtk.Label()
            unit.set_markup('<span alpha="60%">mm</span>')
            bar.pack_start(unit, False, False, 6 if axis == "X" else 0)
            self.pos_spins[axis] = spin
        return bar

    def _sync_position_fields(self):
        """Shows the design's current center (machine coordinates) in the X/Y fields."""
        if not hasattr(self, "pos_spins"):
            return
        box = self._paths_bbox()
        self._updating_position = True
        try:
            for spin in self.pos_spins.values():
                spin.set_sensitive(box is not None)
            if box is None:
                return
            ox, oy, xd, yd = self._origin_frame(self.get_config_from_ui())
            cx, cy = (box[0] + box[1]) / 2, (box[2] + box[3]) / 2
            self.pos_spins["X"].set_value(round((cx - ox) * xd, 1))
            self.pos_spins["Y"].set_value(round((cy - oy) * yd, 1))
        finally:
            self._updating_position = False

    def _on_position_changed(self, spin):
        """Moves the design so its center lands on the typed X/Y."""
        if self._updating_position:
            return
        box = self._paths_bbox()
        if box is None:
            return
        ox, oy, xd, yd = self._origin_frame(self.get_config_from_ui())
        cx, cy = (box[0] + box[1]) / 2, (box[2] + box[3]) / 2
        dx = (self.pos_spins["X"].get_value() - (cx - ox) * xd) * xd
        dy = (self.pos_spins["Y"].get_value() - (cy - oy) * yd) * yd
        if abs(dx) < 0.05 and abs(dy) < 0.05:
            return
        self.generated_cut_paths = self._translate_paths(self.generated_cut_paths, dx, dy)
        self.generated_score_paths = self._translate_paths(self.generated_score_paths, dx, dy)
        self._mark_stale()
        self.gcode_preview.queue_draw()

    def _paths_out_of_bounds(self, bed_w, bed_h, margin):
        """True if any point is outside the safe area. Cached per path set and bed settings."""
        key = (id(self.generated_cut_paths), id(self.generated_score_paths), bed_w, bed_h, margin)
        if getattr(self, "_oob_key", None) == key:
            return self._oob_value
        box = self._paths_bbox()
        value = bool(box) and not (box[0] >= margin and box[1] <= bed_w - margin
                                   and box[2] >= margin and box[3] <= bed_h - margin)
        self._oob_key, self._oob_value = key, value
        return value

    def set_gcode_text(self, gcode, stats=None, cut_paths=None, score_paths=None):
        _prof(f"G-code ready ({gcode.count(chr(10)) + 1} lines)")
        self._skip_highlight = True   # we highlight explicitly below; don't let "changed" schedule a second pass
        self.gcode_text_buffer.set_text(gcode)
        self._skip_highlight = False
        self._highlight_gcode()
        self._stale = False
        self.generate_button.get_style_context().remove_class("stale")
        self._update_stats(stats, cut_paths, score_paths)
        self.gcode_text_view.scroll_to_iter(self.gcode_text_buffer.get_start_iter(), 0.0, False, 0, 0)
        if cut_paths is not None and score_paths is not None:
            self.generated_cut_paths = cut_paths
            self.generated_score_paths = score_paths
            self.gcode_generated = True
        else:
            self.generated_cut_paths = None
            self.generated_score_paths = None
            self.gcode_generated = False
        self._sync_position_fields()
        self._update_export_state()
        self.gcode_preview.queue_draw()

    def center_paths_on_bed(self, cut_paths, score_paths, bed_w, bed_h, margin=0):
        """Centers all paths as a group on the bed, returns new cut_paths and score_paths lists. Handles subpaths."""
        all_paths = cut_paths + score_paths
        all_points = [pt for path in cut_paths + score_paths for sub in path for pt in sub]
        if not all_points:
            return cut_paths, score_paths
        min_x = min(pt[0] for pt in all_points)
        max_x = max(pt[0] for pt in all_points)
        min_y = min(pt[1] for pt in all_points)
        max_y = max(pt[1] for pt in all_points)
        svg_w = max_x - min_x
        svg_h = max_y - min_y
        # Offset to center the group as a whole
        offset_x = (bed_w - svg_w) / 2 - min_x
        offset_y = (bed_h - svg_h) / 2 - min_y
        def shift_path(path):
            return [[(x + offset_x, y + offset_y) for (x, y) in sub] for sub in path]
        cut_paths = [shift_path(p) for p in cut_paths]
        score_paths = [shift_path(p) for p in score_paths]
        return cut_paths, score_paths

    def on_gcode_preview_draw(self, widget, cr):
        """Draws a 2D preview of the generated G-code toolpaths, including the cutter bed, grid, and origin with red/green arrows."""
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        # Rounded "workbench" canvas so the preview matches the card it sits in
        cr.save()
        _rounded_rect_corners(cr, 0, 0, w, h, 8, top=False, bottom=True)
        cr.clip()
        cr.set_source_rgb(*self._canvas_color())
        cr.paint()
        self._draw_preview_scene(widget, cr, w, h)
        cr.restore()

    # Preview palette "Graphite": a lifted charcoal bed on the theme's own panel color, with soft
    # off-white cut lines. Contrast was tuned on purpose (WCAG ratios): cut line vs bed ~8:1,
    # score vs bed ~4.6:1, bed vs panel ~1.4:1 - readable without glare.
    PV_CANVAS = (0.137, 0.149, 0.161)   # fallback when the theme gives no base color
    PV_BED = (0.227, 0.247, 0.278)      # #3a3f47
    PV_BED_EDGE = (0.40, 0.43, 0.486)   # #666e7c
    PV_GRID = (0.278, 0.302, 0.341)     # #474d57
    PV_CUT = (0.737, 0.769, 0.816)      # #bcc4d0  soft steel (6:1 on the bed)
    PV_SCORE = (0.89, 0.604, 0.565)     # #e39a90  muted coral (4.7:1 on the bed)
    PV_ACCENT = (0.96, 0.68, 0.13)      # margin outline / origin dot
    PV_X_ARROW = (1.0, 0.54, 0.49)
    PV_Y_ARROW = (0.30, 0.85, 0.54)
    PV_OUTLINE = (0.09, 0.10, 0.12)     # thin outline around the origin dot
    PV_BAD = (1.0, 0.16, 0.16)          # #ff2929  every line turns this when the design is out of bounds

    def _theme_color(self, name):
        """Looks up a named GTK theme color as an (r, g, b) tuple, or None."""
        try:
            found, rgba = self.get_style_context().lookup_color(name)
            if found:
                return (rgba.red, rgba.green, rgba.blue)
        except Exception:
            pass
        return None

    def _theme_is_dark(self):
        if not hasattr(self, "_dark_theme"):
            bg = self._theme_color("theme_bg_color")
            self._dark_theme = True if bg is None else (0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]) < 0.5
        return self._dark_theme

    def _canvas_color(self):
        if not hasattr(self, "_canvas_rgb"):
            self._canvas_rgb = self._theme_color("theme_base_color") or self.PV_CANVAS
        return self._canvas_rgb

    def on_legend_draw(self, widget, cr):
        """Header strip above the preview: Cut / Score key, and the out-of-bounds badge on the right."""
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        cr.save()
        _rounded_rect_corners(cr, 0, 0, w, h, 8, top=True, bottom=False)
        cr.clip()
        cr.set_source_rgb(*self._canvas_color())
        cr.paint()
        cr.select_font_face("Sans", 0, 0)
        cr.set_font_size(12)
        text_rgb = (0.85, 0.88, 0.93) if self._theme_is_dark() else (0.15, 0.16, 0.18)
        x, y = 14, h / 2 + 4
        for color, text in ((self.PV_CUT, "Cut"), (self.PV_SCORE, "Score")):
            # swatch in the bed color so the line color reads the way it does on the bed
            _rounded_rect(cr, x, y - 13, 26, 16, 4)
            cr.set_source_rgb(*self.PV_BED)
            cr.fill()
            cr.set_source_rgb(*color)
            cr.set_line_width(2.5)
            cr.move_to(x + 5, y - 5)
            cr.line_to(x + 21, y - 5)
            cr.stroke()
            cr.set_source_rgb(*text_rgb)
            cr.move_to(x + 33, y)
            cr.show_text(text)
            x += 33 + cr.text_extents(text).x_advance + 22
        cr.restore()

    def _set_oob(self, bad):
        """Records out-of-bounds state and repaints the header badge when it changes."""
        if bad != getattr(self, "_preview_oob", False):
            self._preview_oob = bad
            GLib.idle_add(self._sync_oob_notice)   # not inside the draw handler

    def _draw_preview_scene(self, widget, cr, w, h):
        config = self.get_config_from_ui()
        bed_w = float(config.get("bed_width", 300))
        bed_h = float(config.get("bed_height", 200))
        margin = float(config.get("safety_margin", 5))
        # Calculate scale and offset to fit bed in preview
        scale = min(w / bed_w, h / bed_h) * 0.9
        offset_x = (w - bed_w * scale) / 2
        offset_y = (h - bed_h * scale) / 2

        # Apply view panning offset and zoom to the entire scene (camera transform)
        cr.save()
        cr.translate(offset_x + self.gcode_preview_offset[0], offset_y + self.gcode_preview_offset[1])
        cr.scale(scale * self.gcode_preview_zoom, scale * self.gcode_preview_zoom)

        # Draw the bed
        cr.set_source_rgb(*self.PV_BED)
        cr.rectangle(0, 0, bed_w, bed_h)
        cr.fill_preserve()
        cr.set_source_rgb(*self.PV_BED_EDGE)
        cr.set_line_width(2 / (scale * self.gcode_preview_zoom))
        cr.stroke()
        # Draw grid lines
        cr.set_source_rgb(*self.PV_GRID)
        cr.set_line_width(1 / (scale * self.gcode_preview_zoom))
        step = 50
        for x in range(step, int(bed_w), step):
            cr.move_to(x, 0)
            cr.line_to(x, bed_h)
        for y in range(step, int(bed_h), step):
            cr.move_to(0, y)
            cr.line_to(bed_w, y)
        cr.stroke()
        # Safety margin outline (dashed): everything must stay inside it
        if margin > 0 and bed_w > 2 * margin and bed_h > 2 * margin:
            s = scale * self.gcode_preview_zoom
            cr.save()
            cr.set_source_rgba(*self.PV_ACCENT, 0.9)
            cr.set_dash([6 / s, 4 / s])
            cr.set_line_width(1 / s)
            cr.rectangle(margin, margin, bed_w - 2 * margin, bed_h - 2 * margin)
            cr.stroke()
            cr.restore()
        # Draw origin marker (blue) and red/green arrows
        origin = config.get("origin_point", "front_left")
        if origin == "front_left":
            ox, oy = 0, bed_h
            x_dir, y_dir = 1, -1
        elif origin == "front_right":
            ox, oy = bed_w, bed_h
            x_dir, y_dir = -1, -1
        elif origin == "center":
            ox, oy = bed_w / 2, bed_h / 2
            x_dir, y_dir = 1, -1
        elif origin == "back_left":
            ox, oy = 0, 0
            x_dir, y_dir = 1, 1
        elif origin == "back_right":
            ox, oy = bed_w, 0
            x_dir, y_dir = -1, 1
        else:
            ox, oy = 0, bed_h
            x_dir, y_dir = 1, -1
        # Draw origin circle
        cr.set_source_rgb(*self.PV_ACCENT)
        cr.arc(ox, oy, 10, 0, 2 * 3.1416)
        cr.fill_preserve()
        cr.set_source_rgb(*self.PV_OUTLINE)
        cr.set_line_width(2 / (scale * self.gcode_preview_zoom))
        cr.stroke()
        # Draw X (red) and Y (green) arrows (match bed tab)
        arrow_len = 40
        # X arrow (red)
        cr.set_source_rgb(*self.PV_X_ARROW)
        cr.set_line_width(3 / (scale * self.gcode_preview_zoom))
        cr.move_to(ox, oy)
        cr.line_to(ox + arrow_len * x_dir, oy)
        cr.stroke()
        cr.move_to(ox + arrow_len * x_dir, oy)
        cr.line_to(ox + (arrow_len - 10) * x_dir, oy - 7)
        cr.move_to(ox + arrow_len * x_dir, oy)
        cr.line_to(ox + (arrow_len - 10) * x_dir, oy + 7)
        cr.stroke()
        # Y arrow (green)
        cr.set_source_rgb(*self.PV_Y_ARROW)
        cr.set_line_width(3 / (scale * self.gcode_preview_zoom))
        cr.move_to(ox, oy)
        cr.line_to(ox, oy + arrow_len * y_dir)
        cr.stroke()
        cr.move_to(ox, oy + arrow_len * y_dir)
        cr.line_to(ox - 7, oy + (arrow_len - 10) * y_dir)
        cr.move_to(ox, oy + arrow_len * y_dir)
        cr.line_to(ox + 7, oy + (arrow_len - 10) * y_dir)
        cr.stroke()

        # Only draw toolpaths if G-code has been generated
        if not self.gcode_generated or self.generated_cut_paths is None:
            self._set_oob(False)
            cr.restore()
            return

        bad = self._paths_out_of_bounds(bed_w, bed_h, margin)
        self._set_oob(bad)

        def draw_paths(paths, color):
            cr.set_source_rgb(*(self.PV_BAD if bad else color))
            cr.set_line_cap(1)   # cairo LINE_CAP_ROUND
            cr.set_line_join(1)  # cairo LINE_JOIN_ROUND
            cr.set_line_width((1.8 if bad else 1.35) / (scale * self.gcode_preview_zoom)) # Adjust line width for zoom
            for path in paths:
                for sub in path:
                    if not sub: continue
                    cr.move_to(sub[0][0], sub[0][1])
                    for pt in sub[1:]:
                        cr.line_to(pt[0], pt[1])
                    cr.stroke()
        draw_paths(self.generated_cut_paths, self.PV_CUT)
        draw_paths(self.generated_score_paths, self.PV_SCORE)
        cr.restore()

    # ------------------------------------------------------------------ polish
    def on_global_key_press(self, widget, event):
        """Ctrl+G generate, Ctrl+E export, Ctrl+0 fit view."""
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            key = Gdk.keyval_name(event.keyval)
            if key in ("g", "G"):
                self._generate_gcode_from_current_paths()
                return True
            if key in ("e", "E"):
                self.on_export_clicked(None)
                return True
            if key == "0":
                self.on_fit_view_clicked(None)
                return True
        return False

    def on_fit_view_clicked(self, widget):
        """Resets zoom and pan so the whole bed is visible."""
        self.gcode_preview_zoom = 1.0
        self.gcode_preview_offset = [0, 0]
        self.gcode_preview.queue_draw()

    def _valid_number(self, key, text, default, positive=True):
        """Returns text if it is a valid number (> 0, or >= 0 when positive=False);
        otherwise the last valid value seen for this key, or the default."""
        try:
            value = float(text.strip())
            if value > 0 or (not positive and value >= 0):
                self._valid_cache[key] = text.strip()
                return text.strip()
        except (ValueError, AttributeError):
            pass
        return self._valid_cache.get(key, default)

    def _validate_ui(self):
        """Highlights invalid numeric fields and returns a list of problems (empty = all good)."""
        stepper = (self.z_mode_combo.get_active_text() or "Servo").lower() == "stepper"
        positive = lambda v: v > 0
        non_negative = lambda v: v >= 0
        anything = lambda v: True
        angle = lambda v: 0 <= v <= 180

        fields = [
            (self.bed_width_entry, "Bed width", positive, "must be greater than 0", False),
            (self.bed_height_entry, "Bed height", positive, "must be greater than 0", False),
            (self.safety_margin_entry, "Safety margin", non_negative, "must be 0 or more", False),
            (self.travel_speed_entry, "Travel speed", positive, "must be greater than 0", False),
            (self.cutting_speed_entry, "Cutting speed", positive, "must be greater than 0", False),
            (self.scoring_speed_entry, "Scoring speed", positive, "must be greater than 0", False),
            (self.tool_offset_x_entry, "X offset", anything, "must be a number", False),
            (self.tool_offset_y_entry, "Y offset", anything, "must be a number", False),
            (self.z_plunge_speed_entry, "Z plunge speed", positive, "must be greater than 0", not stepper),
            (self.z_raise_speed_entry, "Z raise speed", positive, "must be greater than 0", not stepper),
            (self.z_stepper_cut_entry, "Stepper cut height", anything, "must be a number", not stepper),
            (self.z_stepper_score_entry, "Stepper score height", anything, "must be a number", not stepper),
            (self.z_stepper_travel_entry, "Stepper travel height", anything, "must be a number", not stepper),
            (self.servo_score_entry, "Servo score position", angle, "must be 0-180", stepper),
            (self.servo_cut_entry, "Servo cut position", angle, "must be 0-180", stepper),
            (self.servo_travel_entry, "Servo travel position", angle, "must be 0-180", stepper),
        ]
        errors = []
        for entry, name, ok, hint, skip in fields:
            bad = False
            if not skip:
                try:
                    bad = not ok(float(entry.get_text().strip()))
                except ValueError:
                    bad = True
                if bad:
                    errors.append(f"{name} {hint}.")
            self._set_entry_error(entry, bad)

        # Servo delay may be blank (defaults to 200 ms) but not invalid
        delay_text = self.servo_delay_entry.get_text().strip()
        delay_bad = False
        if not stepper and delay_text:
            try:
                delay_bad = float(delay_text) < 0
            except ValueError:
                delay_bad = True
            if delay_bad:
                errors.append("Servo delay must be 0 or more.")
        self._set_entry_error(self.servo_delay_entry, delay_bad)

        # The safety margin must leave room on the bed
        try:
            m = float(self.safety_margin_entry.get_text())
            if m * 2 >= min(float(self.bed_width_entry.get_text()), float(self.bed_height_entry.get_text())):
                errors.append("Safety margin is too large for this bed size.")
                self._set_entry_error(self.safety_margin_entry, True)
        except ValueError:
            pass
        return errors

    @staticmethod
    def _set_entry_error(entry, bad):
        ctx = entry.get_style_context()
        if bad:
            ctx.add_class("error")
        else:
            ctx.remove_class("error")

    # ---------------------------------------------------------- G-code highlighting
    # Token classes follow Kate's G-code syntax definition (gcode.xml): comments, line numbers,
    # G-words, M-words, axis words (Coordinate), I/J/K-style options, F/S/T tool words,
    # numbers, #parameters and O-words.
    _GCODE_TOKEN = re.compile(r"""
        (?P<comment>;.*$|\([^)]*\)?)
      | (?P<lineno>^\s*[nN]\s*\d+)
      | (?P<gword>[gG]\s*\d+(?:\.\d+)?)
      | (?P<mword>[mM]\s*\d+|%)
      | (?P<param>\#\s*(?:\d+|<[^>]*>))
      | (?P<owrd>[oO]\s*\d+)
      | (?P<tool>[fFsStT](?=\s*[+\-\d\#\[.]))
      | (?P<axis>[abcu-zABCU-Z](?=[\s+\-\d\#\[.{;]|$))
      | (?P<opt>[deh-lpqrDEH-LPQR@^](?=[\s+\-\d\#\[.{;]|$))
      | (?P<number>[+-]?(?:\d+\.?\d*|\.\d+))
    """, re.VERBOSE)

    # Light colors are Kate's own (gcode.xml / Breeze Light); the dark set keeps the same roles,
    # lightened for readability on a dark background (comments/numbers follow Breeze Dark).
    _GCODE_LIGHT = {
        "comment": dict(foreground="#898887"), "lineno": dict(foreground="#898887"),
        "gword": dict(weight=Pango.Weight.BOLD),
        "mword": dict(foreground="#a07400"),
        "axis": dict(foreground="#a57800", weight=Pango.Weight.BOLD),
        "opt": dict(foreground="#800080", weight=Pango.Weight.BOLD),
        "tool": dict(foreground="#0000d6", weight=Pango.Weight.BOLD),
        "number": dict(foreground="#a64c00", weight=Pango.Weight.BOLD),
        "param": dict(foreground="#149e05"),
        "owrd": dict(foreground="#bb7b40"),
    }
    _GCODE_DARK = {
        "comment": dict(foreground="#7a7c7d"), "lineno": dict(foreground="#7a7c7d"),
        "gword": dict(weight=Pango.Weight.BOLD),
        "mword": dict(foreground="#d9962b"),
        "axis": dict(foreground="#e5b13a", weight=Pango.Weight.BOLD),
        "opt": dict(foreground="#c77dd9", weight=Pango.Weight.BOLD),
        "tool": dict(foreground="#5aa9ff", weight=Pango.Weight.BOLD),
        "number": dict(foreground="#f67400", weight=Pango.Weight.BOLD),
        "param": dict(foreground="#3dd13a"),
        "owrd": dict(foreground="#e0a06a"),
    }

    def _create_gcode_tags(self):
        palette = self._GCODE_DARK if self._theme_is_dark() else self._GCODE_LIGHT
        self.gcode_tags = {name: self.gcode_text_buffer.create_tag(f"gc_{name}", **props)
                           for name, props in palette.items()}

    def _on_gcode_buffer_changed(self, buf):
        """Re-highlights shortly after the user stops typing in the G-code panel."""
        self._update_export_state()
        if self._skip_highlight:
            return
        self._highlight_run = getattr(self, "_highlight_run", 0) + 1   # stop any pass still running
        if self._highlight_timer is not None:
            GLib.source_remove(self._highlight_timer)
        self._highlight_timer = GLib.timeout_add(300, self._highlight_after_edit)

    def _highlight_after_edit(self):
        self._highlight_timer = None
        self._highlight_gcode()
        return False  # run once

    def _highlight_gcode(self):
        """Colors G-code tokens in the side panel (Kate-style). The first screenful is colored at once and
        the rest in small background slices, so a long program never freezes the window."""
        buf = self.gcode_text_buffer
        self._highlight_run = getattr(self, "_highlight_run", 0) + 1
        start_iter, end_iter = buf.get_bounds()
        for tag in self.gcode_tags.values():
            buf.remove_tag(tag, start_iter, end_iter)
        lines = buf.get_text(start_iter, end_iter, False).split("\n")
        self._highlight_chunk(self._highlight_run, 0, lines, 150)

    def _highlight_chunk(self, run, start, lines, count=400):
        if run != self._highlight_run:
            return False  # the text changed; a newer pass owns the highlighting now
        buf = self.gcode_text_buffer
        end = min(start + count, len(lines))
        try:
            for n in range(start, end):
                line = lines[n]
                if not line:
                    continue
                line_start = buf.get_iter_at_line(n)
                for m in self._GCODE_TOKEN.finditer(line):
                    tag = self.gcode_tags.get(m.lastgroup)
                    if tag is None or m.start() == m.end():
                        continue
                    a = line_start.copy()
                    a.set_line_offset(m.start())
                    b = line_start.copy()
                    b.set_line_offset(m.end())
                    buf.apply_tag(tag, a, b)
        except Exception as e:
            logging.debug(f"G-code highlighting skipped: {e}")
            return False
        if end < len(lines):
            GLib.idle_add(self._highlight_chunk, run, end, lines, 400, priority=GLib.PRIORITY_LOW)
        else:
            _prof("G-code highlighted")
            if not getattr(self, "_profile_written", False):
                self._profile_written = True
                _write_profile()
        return False

    def on_copy_clicked(self, button):
        """Copies the whole G-code text to the clipboard and briefly confirms with a check mark."""
        buf = self.gcode_text_buffer
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        if not text.strip():
            logging.warning("Nothing to copy yet - generate G-code first.")
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)
        clipboard.store()  # keep the text available after the dialog closes
        self.copy_button.set_image(Gtk.Image.new_from_icon_name("object-select-symbolic", Gtk.IconSize.BUTTON))
        self.copy_button.set_tooltip_text("Copied!")
        GLib.timeout_add(1500, self._reset_copy_button)
        logging.info(f"Copied {text.count(chr(10)) + 1} lines of G-code to the clipboard.")

    def _reset_copy_button(self):
        self.copy_button.set_image(Gtk.Image.new_from_icon_name("edit-copy-symbolic", Gtk.IconSize.BUTTON))
        self.copy_button.set_tooltip_text("Copy G-code to clipboard")
        return False

    def _mark_stale(self):
        """Tells the user the G-code no longer matches the settings."""
        if self._has_gcode() and hasattr(self, "stats_label"):
            if self._stale:
                return  # already flagged; avoids re-laying-out the label on every drag event
            self._stale = True
            self.generate_button.get_style_context().add_class("stale")
        self._update_export_state()

    def _has_gcode(self):
        buf = getattr(self, "gcode_text_buffer", None)
        return buf is not None and buf.get_char_count() > 0

    def _update_export_state(self):
        """Export is only available when the G-code matches the current design and settings."""
        btn = getattr(self, "export_button", None)
        if btn is None:
            return
        busy = getattr(self, "progress_animating", False)
        ready = self._has_gcode() and not self._stale and not busy
        btn.set_sensitive(ready)
        if self._stale:
            btn.set_tooltip_text("Something changed since the last Generate - press Generate first (Ctrl+G).")
        elif not self._has_gcode():
            btn.set_tooltip_text("Generate G-code first (Ctrl+G).")
        else:
            btn.set_tooltip_text("Save the G-code to a file (Ctrl+E).")

    def _update_stats(self, stats, cut_paths, score_paths):
        """Shows design size, path counts, length and estimated time under the preview."""
        if not stats:
            self._set_stats("")
            return
        points = [pt for plist in (cut_paths or [], score_paths or [])
                  for path in plist for sub in path for pt in sub]
        parts = []
        if points:
            w = max(p[0] for p in points) - min(p[0] for p in points)
            h = max(p[1] for p in points) - min(p[1] for p in points)
            parts.append(f'<span alpha="60%">Design</span> <b>{w:.1f} × {h:.1f} mm</b>')
        parts.append(f'<span alpha="60%">Cut</span> <b>{sum(len(p) for p in (cut_paths or []))}</b>')
        parts.append(f'<span alpha="60%">Score</span> <b>{sum(len(p) for p in (score_paths or []))}</b>')
        parts.append(f'<span alpha="60%">Path</span> <b>{stats.get("distance", 0):.0f} mm</b>')
        seconds = int(round(stats.get("time", 0) * 60))  # stats time is in minutes
        if seconds >= 3600:
            time_text = f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"
        else:
            time_text = f"{seconds // 60}m {seconds % 60:02d}s"
        parts.append(f'<span alpha="60%">Est. time</span> <b>{time_text}</b>')
        self._set_stats('  <span alpha="35%">|</span>  '.join(parts))

    def _apply_tooltips(self):
        """Adds short explanations to the settings fields."""
        tips = {
            self.bed_width_entry: "Travel of the X axis in mm.",
            self.bed_height_entry: "Travel of the Y axis in mm.",
            self.safety_margin_entry: "Keep-out border around the bed edge (the dashed red line in the preview).",
            self.tool_offset_x_entry: "Added to every X coordinate (machine space).",
            self.tool_offset_y_entry: "Added to every Y coordinate (machine space).",
            self.tool_diameter_entry: "Needle/blade diameter. Informational for now - no kerf compensation yet.",
            self.travel_speed_entry: "Speed of moves with the tool up.",
            self.cutting_speed_entry: "Feed rate along black (cut) lines.",
            self.scoring_speed_entry: "Feed rate along red (score) lines.",
            self.z_plunge_speed_entry: "Speed of the Z move into the material.",
            self.z_raise_speed_entry: "Speed of the Z move back up to travel height.",
            self.z_stepper_cut_entry: "Z position while cutting.",
            self.z_stepper_score_entry: "Z position while scoring.",
            self.z_stepper_travel_entry: "Z position for travel moves - must clear the needle.",
            self.servo_score_entry: "Servo angle (0-180) while scoring.",
            self.servo_cut_entry: "Servo angle (0-180) while cutting.",
            self.servo_travel_entry: "Servo angle (0-180) for travel moves.",
            self.servo_delay_entry: "Dwell after each servo move, in ms (blank = 200).",
            self.generate_button: "Rebuild the G-code from the current settings (Ctrl+G).",
            self.gcode_preview: "Drag the design to move it. Scroll to zoom, middle-drag to pan.",
            self.auto_center_button: "Center the design on the bed.",
        }
        for widget, text in tips.items():
            widget.set_tooltip_text(text)

# Lower GTK transition/animation time for snappier UI
settings = Gtk.Settings.get_default()
if settings:
    settings.set_property("gtk-enable-animations", True)
    # gtk-transition-duration is not available in GTK3, so we skip it

class JDCncGcodeGenerator(inkex.EffectExtension):
    """Inkscape Effect class - the entry point for the extension."""
    def __init__(self):
        super(JDCncGcodeGenerator, self).__init__()

    def effect(self):
        """This is called by Inkscape when the user runs the extension."""
        if not self.svg.selection:
            inkex.errormsg("Please select the objects to cut/score (black = cut, red = score) "
                           "before running the JD CNC G-code Generator.")
            return
        dialog = CNCDialog(self)
        dialog.run()
        dialog.destroy()  # triggers the final config save
        # When the dialog closes (via destroy), Gtk.main_quit() is called,
        # and the script will exit gracefully.

if __name__ == '__main__':
    JDCncGcodeGenerator().run()
