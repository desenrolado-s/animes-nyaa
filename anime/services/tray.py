"""System tray icon for GTK4/Libadwaita.

On Linux, we cannot import `AppIndicator3` / `AyatanaAppIndicator3` in the same
process as GTK 4 because both depend on GTK 3 (PyGObject forbids loading GTK 3
and GTK 4 together). Instead, this module directly implements the standard Linux
desktop protocols over `Gio.DBus`:
- `org.kde.StatusNotifierItem` (SNI) — the tray icon
- `com.canonical.dbusmenu` — the right-click context menu

This works with zero extra Python dependencies on Hyprland (Waybar), Sway, KDE
Plasma, XFCE, and GNOME (with the AppIndicator extension).

===============================================================================
HOW TO DO THIS ON WINDOWS (THE APPROACH IS DIFFERENT!)
===============================================================================
Windows does NOT have D-Bus or `org.kde.StatusNotifierItem`. To port this
module to Windows, keep the same public interface (`start`, `stop`,
`set_window_visible`, `is_registered`) and branch on `sys.platform == 'win32'`
using one of the two options below:

OPTION 1 — Simplest and recommended: `pystray` + `Pillow`
-------------------------------------------------------------------------------
1. Install: `pip install pystray pillow`
2. Under the hood, `pystray` uses the Win32 `Shell_NotifyIconW` API on Windows.
3. Because GTK 4 owns the main thread (`Adw.Application.run`), `pystray`'s event
   loop MUST run on a separate thread (`icon.run_detached()` or a daemon thread).
4. IMPORTANT: `pystray` menu callbacks run off the GTK thread!
   Always dispatch UI actions back to GTK using `GLib.idle_add(...)`.
5. On Windows, prefer a multi-size `.ico` icon (16, 32, 48, 256 px) —
   `PIL.Image.open(path)` supports both `.ico` and `.png`.

Skeleton example for Windows using `pystray`:

    import sys
    if sys.platform == 'win32':
        import pystray
        from PIL import Image

        class WindowsSystemTray:
            def __init__(self, *, title, icon_path, on_toggle, on_quit):
                self._title = title
                self._icon_path = icon_path
                self._on_toggle = on_toggle
                self._on_quit = on_quit
                self._window_visible = True
                self._icon = None

            @property
            def is_registered(self) -> bool:
                return self._icon is not None

            def _toggle_label(self, _item=None) -> str:
                return 'Hide Anime Nyaa' if self._window_visible else 'Show Anime Nyaa'

            def _build_menu(self):
                return pystray.Menu(
                    pystray.MenuItem(
                        self._toggle_label,
                        lambda *_: GLib.idle_add(self._on_toggle),
                        default=True,  # Left-click / double-click on the icon
                    ),
                    pystray.Menu.SEPARATOR,
                    pystray.MenuItem(
                        'Quit',
                        lambda *_: GLib.idle_add(self._on_quit),
                    ),
                )

            def start(self) -> bool:
                image = Image.open(self._icon_path)
                self._icon = pystray.Icon('anime-nyaa', image, self._title, self._build_menu())
                # `run_detached()` starts its own thread without blocking the GTK loop.
                self._icon.run_detached()
                return True

            def set_window_visible(self, visible: bool) -> None:
                self._window_visible = bool(visible)
                if self._icon is not None:
                    self._icon.update_menu()

            def stop(self) -> None:
                if self._icon is not None:
                    self._icon.stop()
                    self._icon = None

OPTION 2 — Zero extra dependencies: native Win32 via `ctypes` (`Shell_NotifyIconW`)
-------------------------------------------------------------------------------
If you want to avoid `pystray` and `Pillow` on Windows:
1. Create a hidden message-only window (`CreateWindowExW`) on a dedicated thread
   with a custom `WndProc` and run a message loop (`GetMessageW`/`DispatchMessageW`).
2. Populate a `NOTIFYICONDATAW` struct (`shell32.Shell_NotifyIconW`):
   - `uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP`
   - `uCallbackMessage = WM_USER + 1`
   - `hIcon = user32.LoadImageW(..., IMAGE_ICON, 0, 0, LR_LOADFROMFILE)` (requires `.ico`)
   - `szTip = 'Anime Nyaa'`
3. Call `Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))` to show the icon and
   `Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))` on exit (otherwise a "ghost"
   icon stays in the tray until the user hovers over it!).
4. In `WndProc`, handle `uMsg == WM_USER + 1`:
   - `lParam == WM_LBUTTONUP` or `WM_LBUTTONDBLCLK`: call `GLib.idle_add(on_toggle)`
   - `lParam == WM_RBUTTONUP`: show the menu with `CreatePopupMenu`, `AppendMenuW`,
     `SetForegroundWindow(hwnd)`, `TrackPopupMenu`, `PostMessageW(hwnd, WM_NULL, 0, 0)`.

Additional Windows notes:
- In GTK 4's `close-request` handler, `window.set_visible(False); return True`
  also works on Windows. With raw Win32 HWNDs, intercept `WM_CLOSE` instead.
- When packaging with PyInstaller on Windows (`--noconsole`), add the `.ico` file
  to `datas` in the `.spec` file and resolve its path via `sys._MEIPASS`.
===============================================================================
"""
from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from gi.repository import Gio, GLib

from ..ui.i18n import tr

SNI_INTERFACE = 'org.kde.StatusNotifierItem'
SNI_OBJECT_PATH = '/StatusNotifierItem'
SNI_WATCHER_NAME = 'org.kde.StatusNotifierWatcher'
SNI_WATCHER_PATH = '/StatusNotifierWatcher'
SNI_WATCHER_INTERFACE = 'org.kde.StatusNotifierWatcher'

DBUSMENU_INTERFACE = 'com.canonical.dbusmenu'
DBUSMENU_OBJECT_PATH = '/MenuBar'

MENU_ITEM_TOGGLE = 1
MENU_ITEM_SEPARATOR = 2
MENU_ITEM_QUIT = 3

_SNI_XML = f"""
<node>
  <interface name="{SNI_INTERFACE}">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="WindowId" type="i" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="OverlayIconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewOverlayIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""

_DBUSMENU_XML = f"""
<node>
  <interface name="{DBUSMENU_INTERFACE}">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{{sv}}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{{sv}})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg name="updatedProps" type="a(ia{{sv}})"/>
      <arg name="removedProps" type="a(ias)"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <signal name="ItemActivationRequested">
      <arg name="id" type="i"/>
      <arg name="timestamp" type="u"/>
    </signal>
  </interface>
</node>
"""


def _default_icon_path() -> Path | None:
    """Resolve the app PNG icon when running from source or from a PyInstaller bundle."""
    candidates: list[Path] = []
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle:
        base = Path(bundle)
        candidates.extend([
            base / 'share' / 'icons' / 'hicolor' / '128x128' / 'apps' / 'anime-nyaa.png',
            base / 'share' / 'icons' / 'hicolor' / '256x256' / 'apps' / 'anime-nyaa.png',
            base / 'anime-nyaa.png',
        ])
    repo_root = Path(__file__).resolve().parents[2]
    candidates.append(repo_root / 'packaging' / 'linux' / 'anime-nyaa.png')
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _default_icon_theme_path() -> str:
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle:
        icon_dir = os.path.join(bundle, 'share', 'icons')
        if os.path.isdir(icon_dir):
            return icon_dir
    return ''


def _load_icon_pixmap(icon_path: Path | None, size: int = 32) -> list[tuple[int, int, bytes]]:
    """Convert a PNG into the ARGB32 (big-endian) format required by StatusNotifierItem."""
    if icon_path is None or not icon_path.is_file():
        return []
    try:
        import gi
        gi.require_version('GdkPixbuf', '2.0')
        from gi.repository import GdkPixbuf

        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(icon_path), size, size, True)
        if pixbuf is None:
            return []
        if not pixbuf.get_has_alpha():
            pixbuf = pixbuf.add_alpha(False, 0, 0, 0)
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        rowstride = pixbuf.get_rowstride()
        pixels = pixbuf.get_pixels()
        argb = bytearray(width * height * 4)
        out = 0
        for y in range(height):
            row = y * rowstride
            for x in range(width):
                idx = row + x * 4
                r = pixels[idx]
                g = pixels[idx + 1]
                b = pixels[idx + 2]
                a = pixels[idx + 3]
                argb[out] = a
                argb[out + 1] = r
                argb[out + 2] = g
                argb[out + 3] = b
                out += 4
        return [(width, height, bytes(argb))]
    except Exception:
        return []


def _variant_dict(items: dict[str, GLib.Variant]) -> dict[str, GLib.Variant]:
    return items


class SystemTray:
    """Tray icon backed by StatusNotifierItem + DBusMenu on Linux.

    On Windows, replace this with a `pystray` or `Shell_NotifyIconW` implementation
    (see the module docstring above for concrete examples).
    """

    def __init__(
        self,
        *,
        title: str = 'Anime Nyaa',
        icon_name: str = 'io.github.desenrolado_s.AnimeNyaa',
        on_toggle_window: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._title = title
        self._icon_name = icon_name
        self._on_toggle_window = on_toggle_window
        self._on_quit = on_quit
        self._window_visible = True
        self._revision = 1

        self._bus: Gio.DBusConnection | None = None
        self._bus_name = f'org.kde.StatusNotifierItem-{os.getpid()}-1'
        self._name_owner_id = 0
        self._watcher_watch_id = 0
        self._sni_reg_id = 0
        self._menu_reg_id = 0
        self._watcher_present = False
        self._registered = False

        self._icon_theme_path = _default_icon_theme_path()
        icon_path = _default_icon_path()
        pixmaps: list[tuple[int, int, bytes]] = []
        for size in (22, 32, 48):
            pixmaps.extend(_load_icon_pixmap(icon_path, size=size))
        self._icon_pixmap = pixmaps
        # When IconPixmap is populated, return an empty IconName so SNI hosts
        # like Waybar render our embedded pixmap instead of a missing-icon
        # checkerboard when running from source (icon not installed in theme).
        self._effective_icon_name = '' if self._icon_pixmap else self._icon_name

    @property
    def is_registered(self) -> bool:
        """Return True if a StatusNotifierWatcher is active and the icon is registered."""
        return bool(self._registered and self._watcher_present)

    def start(self) -> bool:
        """Start the tray icon. Return False if D-Bus/SNI is unavailable."""
        # On Windows (`sys.platform == 'win32'`), do not use Gio.DBus here:
        # see the module docstring for `pystray` and `Shell_NotifyIconW` alternatives.
        if sys.platform != 'linux':
            return False
        if self._bus is not None:
            return self.is_registered
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            return False

        self._bus = bus
        sni_info = Gio.DBusNodeInfo.new_for_xml(_SNI_XML)
        menu_info = Gio.DBusNodeInfo.new_for_xml(_DBUSMENU_XML)

        try:
            self._sni_reg_id = bus.register_object(
                SNI_OBJECT_PATH,
                sni_info.interfaces[0],
                self._on_sni_method_call,
                self._on_sni_get_property,
                None,
            )
            self._menu_reg_id = bus.register_object(
                DBUSMENU_OBJECT_PATH,
                menu_info.interfaces[0],
                self._on_menu_method_call,
                self._on_menu_get_property,
                None,
            )
            self._name_owner_id = Gio.bus_own_name_on_connection(
                bus,
                self._bus_name,
                Gio.BusNameOwnerFlags.NONE,
                None,
                None,
            )
            self._watcher_watch_id = Gio.bus_watch_name_on_connection(
                bus,
                SNI_WATCHER_NAME,
                Gio.BusNameWatcherFlags.NONE,
                self._on_watcher_appeared,
                self._on_watcher_vanished,
            )
        except GLib.Error:
            self.stop()
            return False

        # Try registering immediately if a watcher is already running (e.g. Waybar, KDE).
        self._register_with_watcher()
        return self.is_registered

    def stop(self) -> None:
        """Remove the tray icon and release D-Bus registrations."""
        # On Windows with `ctypes`/`Shell_NotifyIconW`, call
        # `Shell_NotifyIconW(NIM_DELETE, ...)` and destroy the hidden message window here.
        if self._watcher_watch_id:
            Gio.bus_unwatch_name(self._watcher_watch_id)
            self._watcher_watch_id = 0
        if self._name_owner_id:
            Gio.bus_unown_name(self._name_owner_id)
            self._name_owner_id = 0
        bus = self._bus
        if bus is not None:
            if self._sni_reg_id:
                bus.unregister_object(self._sni_reg_id)
                self._sni_reg_id = 0
            if self._menu_reg_id:
                bus.unregister_object(self._menu_reg_id)
                self._menu_reg_id = 0
        self._bus = None
        self._watcher_present = False
        self._registered = False

    def set_window_visible(self, visible: bool) -> None:
        """Update the menu toggle label to reflect whether the window is visible."""
        new_state = bool(visible)
        if new_state == self._window_visible:
            return
        self._window_visible = new_state
        self._revision += 1
        bus = self._bus
        if bus is None:
            return
        try:
            bus.emit_signal(
                None,
                DBUSMENU_OBJECT_PATH,
                DBUSMENU_INTERFACE,
                'LayoutUpdated',
                GLib.Variant('(ui)', (self._revision, 0)),
            )
            props = self._menu_item_props(MENU_ITEM_TOGGLE)
            bus.emit_signal(
                None,
                DBUSMENU_OBJECT_PATH,
                DBUSMENU_INTERFACE,
                'ItemsPropertiesUpdated',
                GLib.Variant('(a(ia{sv})a(ias))', ([(MENU_ITEM_TOGGLE, props)], [])),
            )
        except GLib.Error:
            pass

    def _on_watcher_appeared(self, _conn: Gio.DBusConnection, _name: str, _owner: str) -> None:
        self._watcher_present = True
        self._register_with_watcher()

    def _on_watcher_vanished(self, _conn: Gio.DBusConnection, _name: str) -> None:
        self._watcher_present = False
        self._registered = False

    def _register_with_watcher(self) -> None:
        bus = self._bus
        if bus is None:
            return
        try:
            bus.call_sync(
                SNI_WATCHER_NAME,
                SNI_WATCHER_PATH,
                SNI_WATCHER_INTERFACE,
                'RegisterStatusNotifierItem',
                GLib.Variant('(s)', (self._bus_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )
            self._watcher_present = True
            self._registered = True
        except GLib.Error:
            self._registered = False

    # --- org.kde.StatusNotifierItem handlers ---

    def _on_sni_get_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        prop_name: str,
    ) -> GLib.Variant | None:
        if prop_name == 'Category':
            return GLib.Variant('s', 'ApplicationStatus')
        if prop_name == 'Id':
            return GLib.Variant('s', 'anime-nyaa')
        if prop_name == 'Title':
            return GLib.Variant('s', self._title)
        if prop_name == 'Status':
            return GLib.Variant('s', 'Active')
        if prop_name == 'WindowId':
            return GLib.Variant('i', 0)
        if prop_name == 'IconName':
            return GLib.Variant('s', self._effective_icon_name)
        if prop_name == 'IconThemePath':
            return GLib.Variant('s', self._icon_theme_path)
        if prop_name == 'IconPixmap':
            return GLib.Variant('a(iiay)', self._icon_pixmap)
        if prop_name in ('OverlayIconName', 'AttentionIconName'):
            return GLib.Variant('s', '')
        if prop_name == 'ToolTip':
            return GLib.Variant('(sa(iiay)ss)', (self._effective_icon_name, [], self._title, ''))
        if prop_name == 'ItemIsMenu':
            return GLib.Variant('b', False)
        if prop_name == 'Menu':
            return GLib.Variant('o', DBUSMENU_OBJECT_PATH)
        return None

    def _on_sni_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method_name: str,
        _params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method_name in ('Activate', 'SecondaryActivate'):
            GLib.idle_add(self._invoke_toggle)
        invocation.return_value(None)

    # --- com.canonical.dbusmenu handlers ---

    def _toggle_label(self) -> str:
        return tr('Ocultar Anime Nyaa') if self._window_visible else tr('Mostrar Anime Nyaa')

    def _menu_item_props(self, item_id: int) -> dict[str, GLib.Variant]:
        if item_id == MENU_ITEM_TOGGLE:
            return _variant_dict({
                'label': GLib.Variant('s', self._toggle_label()),
                'enabled': GLib.Variant('b', True),
                'visible': GLib.Variant('b', True),
            })
        if item_id == MENU_ITEM_SEPARATOR:
            return _variant_dict({
                'type': GLib.Variant('s', 'separator'),
                'visible': GLib.Variant('b', True),
            })
        if item_id == MENU_ITEM_QUIT:
            return _variant_dict({
                'label': GLib.Variant('s', tr('Sair')),
                'enabled': GLib.Variant('b', True),
                'visible': GLib.Variant('b', True),
            })
        return _variant_dict({
            'children-display': GLib.Variant('s', 'submenu'),
        })

    def _menu_item_variant(self, item_id: int) -> GLib.Variant:
        return GLib.Variant('(ia{sv}av)', (item_id, self._menu_item_props(item_id), []))

    def _layout_tuple(
        self, parent_id: int
    ) -> tuple[int, dict[str, GLib.Variant], list[GLib.Variant]]:
        if parent_id == 0:
            children = [
                self._menu_item_variant(MENU_ITEM_TOGGLE),
                self._menu_item_variant(MENU_ITEM_SEPARATOR),
                self._menu_item_variant(MENU_ITEM_QUIT),
            ]
            return (0, self._menu_item_props(0), children)
        return (parent_id, self._menu_item_props(parent_id), [])

    def _on_menu_get_property(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        prop_name: str,
    ) -> GLib.Variant | None:
        if prop_name == 'Version':
            return GLib.Variant('u', 3)
        if prop_name == 'TextDirection':
            return GLib.Variant('s', 'ltr')
        if prop_name == 'Status':
            return GLib.Variant('s', 'normal')
        if prop_name == 'IconThemePath':
            paths = [self._icon_theme_path] if self._icon_theme_path else []
            return GLib.Variant('as', paths)
        return None

    def _on_menu_method_call(
        self,
        _conn: Gio.DBusConnection,
        _sender: str,
        _path: str,
        _iface: str,
        method_name: str,
        params: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        if method_name == 'GetLayout':
            parent_id, _depth, _prop_names = params.unpack()
            layout = self._layout_tuple(int(parent_id))
            invocation.return_value(GLib.Variant('(u(ia{sv}av))', (self._revision, layout)))
            return
        if method_name == 'GetGroupProperties':
            ids, prop_names = params.unpack()
            wanted = set(prop_names or [])
            result: list[tuple[int, dict[str, GLib.Variant]]] = []
            for raw_id in ids:
                props = self._menu_item_props(int(raw_id))
                if wanted:
                    props = {k: v for k, v in props.items() if k in wanted}
                result.append((int(raw_id), props))
            invocation.return_value(GLib.Variant('(a(ia{sv}))', (result,)))
            return
        if method_name == 'GetProperty':
            item_id, name = params.unpack()
            props = self._menu_item_props(int(item_id))
            val = props.get(str(name))
            if val is None:
                val = GLib.Variant('s', '')
            invocation.return_value(GLib.Variant('(v)', (val,)))
            return
        if method_name == 'Event':
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == 'clicked':
                self._handle_menu_click(int(item_id))
            invocation.return_value(None)
            return
        if method_name == 'EventGroup':
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == 'clicked':
                    self._handle_menu_click(int(item_id))
            invocation.return_value(GLib.Variant('(ai)', ([],)))
            return
        if method_name == 'AboutToShow':
            invocation.return_value(GLib.Variant('(b)', (False,)))
            return
        if method_name == 'AboutToShowGroup':
            invocation.return_value(GLib.Variant('(aiai)', ([], [])))
            return
        invocation.return_value(None)

    def _handle_menu_click(self, item_id: int) -> None:
        if item_id == MENU_ITEM_TOGGLE:
            GLib.idle_add(self._invoke_toggle)
        elif item_id == MENU_ITEM_QUIT:
            GLib.idle_add(self._invoke_quit)

    def _invoke_toggle(self) -> bool:
        self._on_toggle_window()
        return False

    def _invoke_quit(self) -> bool:
        self._on_quit()
        return False


class _NoopWindowsSystemTray:
    """Safe no-op tray fallback when pystray/Pillow are not bundled on Windows."""

    def __init__(self, **_kwargs: Any) -> None:
        self._window_visible = True

    @property
    def is_registered(self) -> bool:
        return False

    def start(self) -> bool:
        return False

    def set_window_visible(self, visible: bool) -> None:
        self._window_visible = bool(visible)

    def stop(self) -> None:
        pass


class _PystrayWindowsSystemTray:
    """Windows tray icon backed by pystray (Shell_NotifyIconW)."""

    def __init__(
        self,
        *,
        title: str,
        icon_path: str | Path,
        on_toggle_window: Callable[[], Any],
        on_quit: Callable[[], Any],
    ) -> None:
        self._title = title
        self._icon_path = Path(icon_path)
        self._on_toggle_window = on_toggle_window
        self._on_quit = on_quit
        self._window_visible = True
        self._icon: Any = None

    @property
    def is_registered(self) -> bool:
        return self._icon is not None

    def _toggle_label(self, _item: Any = None) -> str:
        return tr('Ocultar Anime Nyaa') if self._window_visible else tr('Mostrar Anime Nyaa')

    def start(self) -> bool:
        if self._icon is not None:
            return True
        if not self._icon_path.is_file():
            return False
        try:
            import pystray
            from PIL import Image
        except Exception:
            return False
        try:
            image = Image.open(self._icon_path)
            menu = pystray.Menu(
                pystray.MenuItem(
                    self._toggle_label,
                    lambda *_: GLib.idle_add(self._invoke_toggle),
                    default=True,
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    tr('Sair'),
                    lambda *_: GLib.idle_add(self._invoke_quit),
                ),
            )
            icon = pystray.Icon('anime-nyaa', image, self._title, menu)
            icon.run_detached()
            self._icon = icon
            return True
        except Exception:
            self._icon = None
            return False

    def set_window_visible(self, visible: bool) -> None:
        self._window_visible = bool(visible)
        if self._icon is not None:
            try:
                self._icon.update_menu()
            except Exception:
                pass

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    def _invoke_toggle(self) -> bool:
        self._on_toggle_window()
        return False

    def _invoke_quit(self) -> bool:
        self._on_quit()
        return False


def create_system_tray(
    *,
    title: str = 'Anime Nyaa',
    icon_name: str = 'io.github.desenrolado_s.AnimeNyaa',
    on_toggle_window: Callable[[], Any],
    on_quit: Callable[[], Any],
) -> Any:
    """Create the appropriate system tray instance for the current platform."""
    if sys.platform == 'win32':
        repo_root = Path(__file__).resolve().parents[2]
        icon_candidates = [
            repo_root / 'packaging' / 'windows' / 'anime-nyaa.ico',
            repo_root / 'packaging' / 'linux' / 'anime-nyaa.png',
        ]
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            icon_candidates.insert(0, Path(meipass) / 'anime-nyaa.ico')
            icon_candidates.insert(1, Path(meipass).parent / 'anime-nyaa.png')
        icon_path = next((p for p in icon_candidates if p.is_file()), None)
        if icon_path is None:
            return _NoopWindowsSystemTray()
        try:
            import pystray  # noqa: F401
            from PIL import Image  # noqa: F401
        except Exception:
            return _NoopWindowsSystemTray()
        return _PystrayWindowsSystemTray(
            title=title,
            icon_path=icon_path,
            on_toggle_window=on_toggle_window,
            on_quit=on_quit,
        )
    return SystemTray(
        title=title,
        icon_name=icon_name,
        on_toggle_window=on_toggle_window,
        on_quit=on_quit,
    )
