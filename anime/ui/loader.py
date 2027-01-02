"""Load compiled Blueprint (.ui) templates and modular CSS stylesheets.

When running from source and ``blueprint-compiler`` is available, templates
whose ``.blp`` source is newer than the compiled ``.ui`` file are compiled
automatically so developers can edit ``.blp`` files without a manual build
step. Packaged builds (PyInstaller / AppImage) and environments without
``blueprint-compiler`` load the precompiled ``.ui`` files directly.
"""
import logging
from pathlib import Path
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary
import xml.etree.ElementTree as ET

if TYPE_CHECKING:
    from gi.repository import Gdk, Gtk

from ..storage import settings
from .i18n import tr

_LOGGER = logging.getLogger(__name__)
_UI_DIR = Path(__file__).resolve().parent
_COMPILED_DIR = _UI_DIR / 'compiled'
_BLUEPRINT_DIR = _UI_DIR / 'blueprints'
_STYLES_DIR = _UI_DIR / 'styles'
_TEMPLATE_CACHE: dict[tuple[str, str], str] = {}
_DISPLAY_CSS_PROVIDERS: WeakKeyDictionary = WeakKeyDictionary()


def compiled_ui_path(name: str) -> Path:
    """Return the path to a compiled GtkBuilder .ui template."""
    return _COMPILED_DIR / f'{name}.ui'


def blueprint_dir() -> Path:
    """Return the directory containing source .blp Blueprint templates."""
    return _BLUEPRINT_DIR


def blueprint_path(name: str) -> Path:
    """Return the path to a source .blp Blueprint template."""
    return _BLUEPRINT_DIR / f'{name}.blp'


def styles_dir() -> Path:
    """Return the directory containing modular CSS stylesheets."""
    return _STYLES_DIR


def list_css_files() -> list[Path]:
    """Return all CSS files ordered with base.css first, then alphabetically."""
    directory = styles_dir()
    if not directory.is_dir():
        return []
    files = sorted(directory.glob('*.css'), key=lambda path: path.name)
    base = directory / 'base.css'
    if base in files:
        files.remove(base)
        files.insert(0, base)
    return files


def _on_css_parsing_error(_provider, section, error):
    file_obj = section.get_file()
    source = file_obj.get_path() if file_obj else '<inline>'
    location = section.get_start_location()
    _LOGGER.warning(
        'CSS parse error in %s:%s:%s: %s',
        source,
        location.lines + 1,
        location.chars + 1,
        error.message,
    )


def load_styles(display: 'Gdk.Display | None', *, force_reload: bool = False) -> list[Path]:
    """Load all modular CSS stylesheets for ``display`` idempotently."""
    if display is None:
        return []

    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    providers = _DISPLAY_CSS_PROVIDERS.get(display)
    if providers is None:
        providers = {}
        _DISPLAY_CSS_PROVIDERS[display] = providers

    loaded: list[Path] = []
    for css_path in list_css_files():
        provider = providers.get(css_path)
        if provider is None:
            provider = Gtk.CssProvider()
            provider.connect('parsing-error', _on_css_parsing_error)
            provider.load_from_path(str(css_path))
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            providers[css_path] = provider
            loaded.append(css_path)
        elif force_reload:
            provider.load_from_path(str(css_path))
            loaded.append(css_path)

    if (Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 16):
        # Libadwaita 1.6+ / GTK 4.16+ themes override CSS custom properties
        # (--window-bg-color) instead of deprecated @window_bg_color named colors.
        # Keep var() out of the .css files so GTK 4.14 (Ubuntu 24.04) parses cleanly.
        var_key = '__css_vars_overlay_bg__'
        var_provider = providers.get(var_key)
        var_css = (
            '.toast-card,\n'
            '.playback-card,\n'
            '.download-card {\n'
            '  background-color: var(--window-bg-color, @window_bg_color);\n'
            '  color: var(--window-fg-color, @window_fg_color);\n'
            '}\n'
        )
        if var_provider is None:
            var_provider = Gtk.CssProvider()
            var_provider.connect('parsing-error', _on_css_parsing_error)
            var_provider.load_from_string(var_css)
            Gtk.StyleContext.add_provider_for_display(
                display, var_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
            providers[var_key] = var_provider
        elif force_reload:
            var_provider.load_from_string(var_css)

    if sys.platform == 'win32':
        # Windows DWM does not composite GTK 4 CSD alpha drop-shadow margins properly,
        # which renders as a thick opaque dark border around rounded Libadwaita windows.
        # Pair this with DwmSetWindowAttribute in application.py for native Win11 corners.
        win_key = '__windows_csd_fix__'
        win_provider = providers.get(win_key)
        win_css = (
            'window.csd, window.csd.background, window.csd.solid-csd {\n'
            '  box-shadow: none;\n'
            '  margin: 0;\n'
            '  border-radius: 0;\n'
            '}\n'
        )
        if win_provider is None:
            win_provider = Gtk.CssProvider()
            win_provider.connect('parsing-error', _on_css_parsing_error)
            win_provider.load_from_string(win_css)
            Gtk.StyleContext.add_provider_for_display(
                display, win_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
            providers[win_key] = win_provider
        elif force_reload:
            win_provider.load_from_string(win_css)
    return loaded


def reload_styles(display: 'Gdk.Display | None') -> list[Path]:
    """Reload all modular CSS stylesheets on ``display``."""
    return load_styles(display, force_reload=True)


def _load_raw_ui_xml(name: str) -> str:
    ui_path = compiled_ui_path(name)
    blp_path = blueprint_path(name)

    if not getattr(sys, '_MEIPASS', None) and blp_path.is_file():
        needs_compile = (
            not ui_path.is_file()
            or blp_path.stat().st_mtime > ui_path.stat().st_mtime
        )
        if needs_compile:
            compiler = shutil.which('blueprint-compiler')
            if compiler:
                result = subprocess.run(
                    [compiler, 'compile', str(blp_path)],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                try:
                    ui_path.parent.mkdir(parents=True, exist_ok=True)
                    ui_path.write_text(result.stdout, encoding='utf-8')
                except OSError:
                    pass
                return result.stdout

    return ui_path.read_text(encoding='utf-8')


def _render_ui_xml(name: str) -> str:
    language = settings.language()
    cache_key = (name, language)
    cached = _TEMPLATE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    raw_xml = _load_raw_ui_xml(name)
    root = ET.fromstring(raw_xml)
    for elem in root.iter():
        if elem.attrib.get('translatable') == 'yes':
            elem.attrib.pop('translatable', None)
            if elem.text:
                elem.text = tr(elem.text)

    rendered = ET.tostring(root, encoding='unicode')
    _TEMPLATE_CACHE[cache_key] = rendered
    return rendered


def load_ui(name: str) -> 'Gtk.Builder':
    """Instantiate a Gtk.Builder from a Blueprint template name."""
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    return Gtk.Builder.new_from_string(_render_ui_xml(name), -1)


def bind_widgets(target, builder: 'Gtk.Builder', *names: str) -> None:
    """Bind named GtkBuilder objects as attributes on ``target``."""
    for name in names:
        widget = builder.get_object(name)
        if widget is None:
            raise KeyError(f'Missing widget {name!r} in Blueprint builder')
        setattr(target, name, widget)


def clear_template_cache() -> None:
    """Clear the cached translated .ui XML strings."""
    _TEMPLATE_CACHE.clear()
