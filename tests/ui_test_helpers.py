"""Shared GTK bootstrap and test helpers for headless UI test suites."""
from __future__ import annotations

import unittest
from unittest.mock import patch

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
    Adw = Gdk = GLib = Gtk = AnimeApp = None  # type: ignore[assignment]


def make_sample_anime() -> dict:
    return {
        'id': 100,
        'title': {'romaji': 'Black Clover', 'english': 'Black Clover'},
        'episodes': 12,
        'format': 'TV',
        'seasonYear': 2017,
        'averageScore': 79,
        'genres': ['Action', 'Comedy', 'Fantasy'],
        'description': 'Asta and Yuno are orphans.',
    }


def flush_gtk(iterations: int = 10) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(iterations):
        if not ctx.pending():
            break
        ctx.iteration(False)


def registered_app():
    app = AnimeApp(smoke=True)
    app.register()
    app.do_activate()
    flush_gtk()
    return app


@unittest.skipUnless(HAS_GTK, 'GTK display is not available in headless offline test environment')
class BaseUITestCase(unittest.TestCase):
    def setUp(self):
        airdates_patch = patch('anime.services.metadata.episode_titles.get_cached_airdates', return_value={})
        airdates_patch.start()
        self.addCleanup(airdates_patch.stop)
        self.app = AnimeApp(smoke=True)
        self.app.do_activate()
        self.sample_anime = make_sample_anime()
        with patch.object(self.app, 'fetch_episode_titles'), \
                patch.object(self.app, 'load_anime_poster'):
            self.app.open_anime(self.sample_anime)

    def tearDown(self):
        if getattr(self, 'app', None) is not None and getattr(self.app, 'window', None) is not None:
            self.app.window.close()
        flush_gtk()
