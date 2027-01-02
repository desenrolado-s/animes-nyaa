"""Tests for Blueprint templates, modular CSS stylesheets, compilation sync, and GTK instantiation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from anime.storage import settings
from anime.ui import loader

EXPECTED_STYLE_FILES = (
    'base.css',
    'anime_overview.css',
    'batches.css',
    'catalog.css',
    'catalog_card.css',
    'episodes.css',
    'header.css',
    'history.css',
    'library.css',
    'mal_editor.css',
    'overlays.css',
    'popular.css',
    'results.css',
    'settings.css',
    'sidebar.css',
)

try:
    import gi
    gi.require_version('Adw', '1')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Adw, Gdk, GLib, Gtk
    HAS_GTK = bool(Gtk.init_check()) and Gdk.Display.get_default() is not None
    if HAS_GTK:
        Adw.init()
        from anime.application import AnimeApp
except (ImportError, ValueError, RuntimeError):
    HAS_GTK = False


class BlueprintFilesTests(unittest.TestCase):
    def test_blueprints_and_compiled_ui_match_one_to_one(self):
        blp_dir = loader.blueprint_dir()
        compiled_dir = loader.compiled_ui_path('main_window').parent
        blp_names = sorted(p.stem for p in blp_dir.glob('*.blp'))
        ui_names = sorted(p.stem for p in compiled_dir.glob('*.ui'))
        self.assertTrue(blp_names)
        self.assertEqual(blp_names, ui_names)

    def test_modular_css_files_exist_and_load_with_base_first(self):
        css_files = loader.list_css_files()
        names = [path.name for path in css_files]
        self.assertEqual(names[0], 'base.css')
        self.assertEqual(names, list(EXPECTED_STYLE_FILES))
        for path in css_files:
            self.assertTrue(path.read_text(encoding='utf-8').strip(), f'{path.name} is empty')

    @unittest.skipUnless(shutil.which('blueprint-compiler'), 'blueprint-compiler is not installed')
    def test_compiled_ui_files_match_blueprint_sources(self):
        blp_dir = loader.blueprint_dir()
        blp_files = sorted(blp_dir.glob('*.blp'))
        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(
                ['blueprint-compiler', 'batch-compile', tmpdir, str(blp_dir), *(str(p) for p in blp_files)],
                check=True,
                capture_output=True,
                text=True,
            )
            for blp_file in blp_files:
                expected = (Path(tmpdir) / f'{blp_file.stem}.ui').read_text(encoding='utf-8')
                committed = loader.compiled_ui_path(blp_file.stem).read_text(encoding='utf-8')
                self.assertEqual(
                    committed,
                    expected,
                    f'{blp_file.name} is out of sync with compiled/{blp_file.stem}.ui; run ./scripts/compile-blueprints.sh',
                )

    def test_rendered_ui_xml_translates_and_strips_translatable_attr(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            loader.clear_template_cache()
            settings.set_language('en')
            xml_en = loader._render_ui_xml('main_window')
            root_en = ET.fromstring(xml_en)
            self.assertFalse(any('translatable' in elem.attrib for elem in root_en.iter()))
            self.assertIn('Search anime', xml_en)
            self.assertIn('Catalog', xml_en)
            self.assertIn('Settings', xml_en)

            settings.set_language('pt')
            xml_pt = loader._render_ui_xml('main_window')
            self.assertIn('Buscar anime', xml_pt)
            self.assertIn('Catálogo', xml_pt)

            catalog_pt = loader._render_ui_xml('catalog_page')
            self.assertIn('Carregar mais', catalog_pt)
            self.assertIn('Carregando…', catalog_pt)
            settings.set_language('en')
            catalog_en = loader._render_ui_xml('catalog_page')
            self.assertIn('Load more', catalog_en)
            self.assertIn('Loading…', catalog_en)
            self.assertIn('id="more_revealer"', catalog_en)
            self.assertIn('id="more_stack"', catalog_en)
            self.assertIn('class="GtkDrawingArea" id="more_spinner"', catalog_en)
            loader.clear_template_cache()

    def test_loader_auto_compiles_newer_blueprint_in_dev_mode(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            blp_dir = root / 'blueprints'
            ui_dir = root / 'compiled'
            blp_dir.mkdir()
            ui_dir.mkdir()
            blp_file = blp_dir / 'sample.blp'
            ui_file = ui_dir / 'sample.ui'
            blp_file.write_text('using Gtk 4.0;\nGtk.Label lbl { label: _("Oi"); }\n', encoding='utf-8')
            ui_file.write_text('<interface><object class="GtkLabel" id="lbl"><property name="label">Stale</property></object></interface>', encoding='utf-8')
            os.utime(ui_file, (1000, 1000))
            os.utime(blp_file, (2000, 2000))

            with patch.object(loader, '_BLUEPRINT_DIR', blp_dir), \
                 patch.object(loader, '_COMPILED_DIR', ui_dir), \
                 patch.object(sys, '_MEIPASS', None, create=True):
                if shutil.which('blueprint-compiler'):
                    xml = loader._load_raw_ui_xml('sample')
                    self.assertIn('>Oi<', xml)
                    self.assertIn('>Oi<', ui_file.read_text(encoding='utf-8'))
                else:
                    xml = loader._load_raw_ui_xml('sample')
                    self.assertIn('Stale', xml)


@unittest.skipUnless(HAS_GTK, 'GTK display is not available in headless offline test environment')
class BlueprintRuntimeTests(unittest.TestCase):
    def test_all_blueprint_templates_instantiate_cleanly(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            loader.clear_template_cache()
            for language in ('pt', 'en'):
                settings.set_language(language)
                for blp_file in sorted(loader.blueprint_dir().glob('*.blp')):
                    builder = loader.load_ui(blp_file.stem)
                    self.assertIsNotNone(builder)
                    self.assertGreater(len(builder.get_objects()), 0, f'{blp_file.stem} produced no objects')
            settings.set_language('pt')
            loader.clear_template_cache()

    def test_all_modular_css_files_parse_without_errors_and_load_idempotently(self):
        errors = []
        for css_path in loader.list_css_files():
            provider = Gtk.CssProvider()
            provider.connect('parsing-error', lambda _p, _s, err, name=css_path.name: errors.append((name, err.message)))
            provider.load_from_path(str(css_path))
        self.assertEqual(errors, [])

        display = Gdk.Display.get_default()
        self.assertIsNotNone(display)
        loader._DISPLAY_CSS_PROVIDERS.clear()
        first_load = loader.load_styles(display)
        second_load = loader.load_styles(display)
        reloaded = loader.reload_styles(display)
        self.assertEqual(len(first_load), len(EXPECTED_STYLE_FILES))
        self.assertEqual(second_load, [])
        self.assertEqual(len(reloaded), len(EXPECTED_STYLE_FILES))

    def test_overlay_cards_match_theme_window_background_and_foreground(self):
        display = Gdk.Display.get_default()
        self.assertIsNotNone(display)
        loader.load_styles(display)

        has_css_vars = (Gtk.get_major_version(), Gtk.get_minor_version()) >= (4, 16)
        if has_css_vars:
            theme_css = ':root { --window-bg-color: #112233; --window-fg-color: #E0E8F0; }'
        else:
            theme_css = '@define-color window_bg_color #112233; @define-color window_fg_color #E0E8F0;'

        theme_provider = Gtk.CssProvider()
        theme_provider.load_from_string(theme_css)
        Gtk.StyleContext.add_provider_for_display(
            display, theme_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER,
        )
        window = Adw.Window()
        try:
            window.set_default_size(260, 120)
            overlay = Gtk.Overlay()
            base = Gtk.Box()
            base.set_size_request(260, 120)
            base.add_css_class('background')
            overlay.set_child(base)

            row = Gtk.Box(spacing=8)
            row.set_halign(Gtk.Align.CENTER)
            row.set_valign(Gtk.Align.CENTER)
            cards = {}
            for cls in ('toast-card', 'playback-card', 'download-card'):
                card = Gtk.Box()
                card.set_size_request(64, 64)
                card.add_css_class('card')
                card.add_css_class(cls)
                row.append(card)
                cards[cls] = card
            overlay.add_overlay(row)

            window.set_content(overlay)
            window.present()

            def wait_for_paint():
                ctx = GLib.MainContext.default()
                for _ in range(10):
                    while ctx.iteration(False):
                        pass
                painted = False
                clock = window.get_frame_clock()
                if clock is not None:
                    def _on_after_paint(_clk):
                        nonlocal painted
                        painted = True

                    def _on_timeout():
                        nonlocal painted
                        painted = True
                        return False

                    hid = clock.connect('after-paint', _on_after_paint)
                    tid = GLib.timeout_add(500, _on_timeout)
                    window.queue_draw()
                    try:
                        while not painted:
                            ctx.iteration(True)
                    finally:
                        clock.disconnect(hid)
                        src = ctx.find_source_by_id(tid)
                        if src is not None:
                            src.destroy()

            def center_pixel(parent, widget):
                import cairo
                ok, bounds = widget.compute_bounds(parent)
                self.assertTrue(ok)
                cx = int(bounds.origin.x + bounds.size.width / 2)
                cy = int(bounds.origin.y + bounds.size.height / 2)
                snap = Gtk.Snapshot.new()
                parent.snapshot_child(widget, snap)
                node = snap.to_node()
                self.assertIsNotNone(node)
                surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 3, 3)
                ctx = cairo.Context(surface)
                ctx.translate(1 - cx, 1 - cy)
                node.draw(ctx)
                data = surface.get_data()
                idx = (1 * 3 + 1) * 4
                return (data[idx + 2], data[idx + 1], data[idx], data[idx + 3])

            wait_for_paint()
            window_bg = center_pixel(overlay, base)
            self.assertEqual(window_bg, (0x11, 0x22, 0x33, 0xFF))
            window_fg = window.get_color().to_string()

            for cls, card in cards.items():
                self.assertEqual(center_pixel(row, card), window_bg, cls)
                self.assertEqual(card.get_color().to_string(), window_fg, cls)
        finally:
            window.close()
            Gtk.StyleContext.remove_provider_for_display(display, theme_provider)

    def test_language_switch_rebuilds_main_window_from_blueprints(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            loader.clear_template_cache()
            settings.set_language('pt')
            app = AnimeApp(smoke=True)
            app.do_activate()
            self.assertEqual(app.query.get_placeholder_text(), 'Buscar anime')

            app.show_settings()
            app.language_dropdown.set_selected(0)  # English
            while GLib.MainContext.default().iteration(False):
                pass
            self.assertEqual(settings.language(), 'en')
            self.assertEqual(app.query.get_placeholder_text(), 'Search anime')
            self.assertEqual(app.catalog_heading.get_text(), 'Trending on AniList')

            app.window.close()
            settings.set_language('pt')
            loader.clear_template_cache()
