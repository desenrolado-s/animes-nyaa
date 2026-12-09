"""Load compiled Blueprint (.ui) templates with runtime i18n translation.

When running from source and ``blueprint-compiler`` is available, templates
whose ``.blp`` source is newer than the compiled ``.ui`` file are compiled
automatically so developers can edit ``.blp`` files without a manual build
step. Packaged builds (PyInstaller / AppImage) and environments without
``blueprint-compiler`` load the precompiled ``.ui`` files directly.
"""
from pathlib import Path
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING
import xml.etree.ElementTree as ET

if TYPE_CHECKING:
    from gi.repository import Gtk

from ..storage import settings
from .i18n import tr

_COMPILED_DIR = Path(__file__).resolve().parent / 'compiled'
_BLUEPRINT_DIR = Path(__file__).resolve().parent / 'blueprints'
_TEMPLATE_CACHE: dict[tuple[str, str], str] = {}


def compiled_ui_path(name: str) -> Path:
    """Return the path to a compiled GtkBuilder .ui template."""
    return _COMPILED_DIR / f'{name}.ui'


def blueprint_dir() -> Path:
    """Return the directory containing source .blp Blueprint templates."""
    return _BLUEPRINT_DIR


def blueprint_path(name: str) -> Path:
    """Return the path to a source .blp Blueprint template."""
    return _BLUEPRINT_DIR / f'{name}.blp'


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
