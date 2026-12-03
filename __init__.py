# Berry Anki Add-on
# Main entry point for the add-on.

import os
import re
import json
import html as html_lib
from typing import Dict
import copy
import colorsys

from aqt import mw, gui_hooks
from aqt.qt import QColor, QPalette, QTimer

from . import utils, settings
from . import bento_integration
from .settings import DEFAULT_CONFIG

ADDON_PACKAGE = mw.addonManager.addonFromModule(__name__)
ADDON_PATH = os.path.dirname(__file__)

# --- Configuration Management ---
addon_config = {}

def load_config():
    """Load configuration, merging defaults with user's settings."""
    global addon_config
    config = copy.deepcopy(DEFAULT_CONFIG)
    user_config = mw.addonManager.getConfig(__name__) or {}

    # Recursively update the default config with user's settings
    def update_dict(d, u):
        for k, v in u.items():
            if isinstance(v, dict):
                r = d.get(k, {})
                if isinstance(r, dict):
                    d[k] = update_dict(r, v)
                else:
                    d[k] = v 
            else:
                d[k] = v
        return d
    
    addon_config = update_dict(config, user_config)

# Initial load of the configuration
load_config()


def get_icons() -> Dict[str, str]:
    """Loads all SVG icons from the 'icons' folder."""
    icons_dir = os.path.join(ADDON_PATH, "icons")
    icons = {}
    if not os.path.isdir(icons_dir):
        return {}
        
    for filename in os.listdir(icons_dir):
        if filename.endswith(".svg"):
            icon_name = os.path.splitext(filename)[0]
            try:
                with open(os.path.join(icons_dir, filename), 'r', encoding='utf-8') as f:
                    icons[icon_name] = f.read()
            except Exception as e:
                print(f"Berry: Error loading icon '{filename}': {e}")
    return icons

def hex_to_rgba(hex_color: str, alpha_percent: int) -> str:
    """Converts a hex color string to an rgba string with a given opacity."""
    hex_color = hex_color.lstrip('#')
    if not re.match(r"^[0-9a-fA-F]{6}$", hex_color):
        return "rgba(0,0,0,0.85)" # Return a default if hex is invalid
    
    r, g, b = tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4))
    return f"rgba({r}, {g}, {b}, {alpha_percent / 100:.2f})"


def darken_color(color_str: str, factor: float = 0.7) -> str:
    """Returns a darker version of a hex or rgba color string.
    factor < 1 darkens, factor > 1 lightens."""
    # Parse the color to RGB components
    r, g, b = 0, 0, 0
    if color_str.startswith("rgba"):
        try:
            parts = color_str.replace("rgba(", "").replace(")", "").split(",")
            r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
        except (ValueError, IndexError):
            return "#000000"
    elif color_str.startswith("#"):
        hex_c = color_str.lstrip('#')
        if re.match(r"^[0-9a-fA-F]{6}$", hex_c):
            r, g, b = (int(hex_c[i:i+2], 16) for i in (0, 2, 4))
        else:
            return "#000000"
    else:
        return "#000000"

    # Convert to HLS, reduce lightness, convert back
    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    l = max(0, l * factor)
    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    return f"#{int(nr * 255):02x}{int(ng * 255):02x}{int(nb * 255):02x}"


def resolve_is_dark_mode(theme_setting: str) -> bool:
    """Resolves the "theme" config value (system/light/dark) to an actual
    dark/light bool, following the real Anki theme for "system"."""
    if theme_setting == "system":
        try:
            return mw.style().is_dark()
        except AttributeError:
            return mw.palette().color(QPalette.ColorRole.WindowText).lightness() > 128
    return theme_setting == "dark"


def generate_css(is_dark: bool, config=None) -> str:
    """Builds the widget's CSS (color variables + widget.css + sizing) for
    the given theme/config. Used by both the real deck-browser render and
    the settings-dialog live preview, so the two can never visually drift
    apart.
    """
    if config is None:
        config = addon_config
    current_theme = "dark" if is_dark else "light"
    theme_colors = config.get("colors", {}).get(current_theme, {})

    try:
        with open(os.path.join(ADDON_PATH, "widget.css"), "r", encoding="utf-8") as f:
            css_content = f.read()
    except FileNotFoundError:
        css_content = ""

    bg_color = theme_colors.get("background", "#ffffff")
    bg_opacity = config.get("background_opacity_percent", 85)
    settings_icon_color = darken_color(bg_color, 0.65)

    if bg_color.startswith("rgba"):
        final_bg_color = bg_color
    else:
        final_bg_color = hex_to_rgba(bg_color, bg_opacity)

    css_variables = f"""
        :root {{
            --Berry-bg-color: {final_bg_color};
            --Berry-title-color: {theme_colors.get("title", "#000000")};
            --Berry-item-bg-color: {theme_colors.get("item_background", "rgba(0,0,0,0.1)")};
            --Berry-item-text-color: {theme_colors.get("item_text", "#000000")};
            --Berry-icon-color: {theme_colors.get("icon", "#333333")};
            --Berry-empty-text-color: {theme_colors.get("empty_text", "#888888")};
            --Berry-settings-icon-color: {settings_icon_color};
            --Berry-connected-bg-color: {theme_colors.get("connected_background", "rgba(52, 199, 89, 0.22)")};
            --Berry-connected-dot-color: {theme_colors.get("connected_dot", "#34C759")};
        }}
    """

    css = f"{css_variables}\n{css_content}"
    css += bento_integration.sizing_css("#Berry-widget-container", "#Berry-widget-container", config)
    return css


def prepare_devices(devices, config=None):
    """Applies the user's visibility settings and sorts connected devices first."""
    if config is None:
        config = addon_config
    visibility = config.get("device_visibility", {}) or {}
    show_disconnected = config.get("show_disconnected", True)
    visible = []
    for device in devices or []:
        key = device.get("key") or utils.device_key(device.get("address", ""), device.get("name", ""))
        if visibility.get(key, True) is False:
            continue
        if not device.get("connected") and not show_disconnected:
            continue
        visible.append(device)
    visible.sort(key=lambda d: (not d.get("connected"), str(d.get("name", "")).lower()))
    return visible


def remember_devices(devices, config=None, write=True) -> bool:
    """Adds newly seen devices to config["known_devices"] so they show up in the
    Devices settings tab even while they're switched off. Returns True if the
    config changed."""
    if config is None:
        config = addon_config
    known = config.setdefault("known_devices", {})
    changed = False
    for device in devices or []:
        key = device.get("key")
        if not key:
            continue
        entry = {"name": device.get("name", "Unknown Device"), "type": device.get("type", "bluetooth")}
        if known.get(key) != entry:
            known[key] = entry
            changed = True
    if changed and write:
        try:
            mw.addonManager.writeConfig(ADDON_PACKAGE, config)
        except Exception as e:
            print(f"Berry: could not save known devices: {e}")
    return changed


def generate_list_html(devices, searching: bool = False) -> str:
    """Inner HTML of #Berry-device-list for an (already filtered) device list."""
    icons = get_icons()
    if not devices:
        text = "Looking for devices…" if searching else "No devices to show"
        return f"<div class='Berry-device-item-empty'>{text}</div>"
    items = ""
    for device in devices:
        name = html_lib.escape(device.get("name", "Unknown Device"))
        dev_type = device.get("type", "bluetooth")
        icon_svg = icons.get(dev_type, icons.get("bluetooth", ""))
        connected = bool(device.get("connected"))
        css_class = "Berry-device-item is-connected" if connected else "Berry-device-item"
        dot = '<span class="Berry-status-dot"></span>' if connected else ""
        title = "Connected" if connected else "Paired"
        items += f"""
            <div class="{css_class}" title="{title}">
                <div class="Berry-device-icon">{icon_svg}{dot}</div>
                <span class="Berry-device-name">{name}</span>
            </div>
        """
    return items


def generate_html(devices, config=None, is_dark: bool = False, searching: bool = False) -> str:
    """Builds the widget's inner HTML for a given (already filtered) device list."""
    if config is None:
        config = addon_config
    current_theme = "dark" if is_dark else "light"
    title = html_lib.escape(config.get("widget_title", "Bluetooth Devices"))
    return f"""
        <div id="Berry-widget-container" class="{current_theme}-theme">
          <h2 id="Berry-title">{title}</h2>
          <div id="Berry-device-list">
            {generate_list_html(devices, searching)}
          </div>
        </div>
    """


# --- Live updates --------------------------------------------------------
# Rendering never waits on the OS query: it uses the last known result and
# a background scan patches the list in place when something changes.
LIVE_REFRESH_SECONDS = 4
_scan_in_flight = False
_last_signature = None


def _signature(devices):
    return tuple(sorted((d.get("key"), d.get("name"), bool(d.get("connected"))) for d in devices or []))


def _push_list_to_webview(devices):
    deck_browser = getattr(mw, "deckBrowser", None)
    web = getattr(deck_browser, "web", None)
    if web is None or getattr(mw, "state", "") != "deckBrowser":
        return
    list_html = generate_list_html(prepare_devices(devices, addon_config))
    web.eval(
        "(function(){var l=document.getElementById('Berry-device-list');"
        f"if(l){{l.innerHTML={json.dumps(list_html)};}}}})();"
    )


def refresh_devices_async():
    global _scan_in_flight
    if _scan_in_flight:
        return
    _scan_in_flight = True

    def on_done(future):
        global _scan_in_flight, _last_signature
        _scan_in_flight = False
        try:
            devices = future.result()
        except Exception as e:
            print(f"Berry: background scan failed: {e}")
            return
        signature = _signature(devices)
        if signature == _last_signature:
            return
        _last_signature = signature
        remember_devices(devices, addon_config)
        _push_list_to_webview(devices)

    mw.taskman.run_in_background(lambda: utils.get_devices(max_age=0), on_done)


def _on_poll_timer():
    if getattr(mw, "state", "") == "deckBrowser" and not mw.isMinimized():
        refresh_devices_async()


_poll_timer = None


def _start_polling():
    global _poll_timer
    if _poll_timer is None:
        _poll_timer = QTimer(mw)
        _poll_timer.timeout.connect(_on_poll_timer)
        _poll_timer.start(LIVE_REFRESH_SECONDS * 1000)


def add_Berry_widget(deck_browser, content):
    """Callback hook to add the widget to the deck browser screen."""
    config = addon_config
    global _last_signature
    cached = utils.cached_devices()
    devices = prepare_devices(cached or [], config)
    is_dark_mode = resolve_is_dark_mode(config.get("theme", "system"))

    css = generate_css(is_dark_mode, config)
    html_content = generate_html(devices, config, is_dark=is_dark_mode, searching=cached is None)
    content.stats += f"<style>{css}</style>{html_content}"
    # The page was just rebuilt from the cache, so make the next scan push
    # its result even if nothing changed since the last one.
    _last_signature = _signature(cached) if cached is not None else None
    refresh_devices_async()
    _start_polling()


_is_settings_open = False
def debounce_settings(func):
    def wrapper(*args, **kwargs):
        global _is_settings_open
        if _is_settings_open:
            return
        _is_settings_open = True
        try:
            return func()
        finally:
            _is_settings_open = False
    return wrapper

@debounce_settings
def show_settings_dialog():
    """Opens the custom settings dialog and refreshes the deck browser on save."""
    dialog = settings.BerrySettingsDialog(mw, addon_package=ADDON_PACKAGE, config=addon_config)
    if dialog.exec():
        # The dialog has updated the addon_config object.
        # Refresh the deck browser to see changes.
        mw.deckBrowser.show()

def on_pycmd(handled, message, context):
    """Handle pycmd messages from the widget."""
    if message == "Berry::open_settings":
        show_settings_dialog()
        return (True, None)
    return handled

# --- Add-on Setup ---
gui_hooks.deck_browser_will_render_content.append(add_Berry_widget)
gui_hooks.webview_did_receive_js_message.append(on_pycmd)
bento_integration.register_widget("Berry", settings_callback=show_settings_dialog)
bento_integration.add_menu_action("Berry Settings", show_settings_dialog)
