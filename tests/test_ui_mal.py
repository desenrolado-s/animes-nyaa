"""UI tests for MyAnimeList OAuth settings, status display, and list editor."""
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

from tests.ui_test_helpers import BaseUITestCase, GLib, Gtk


class MyAnimeListUITests(BaseUITestCase):
    def test_myanimelist_settings_start_authorization(self):
        from anime.storage import settings

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.webbrowser.open', return_value=True) as browser:
            self.app.show_settings()
            self.app.mal_client_entry.set_text('client-id')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            self.app.mal_redirect_entry.set_text(f'http://localhost:{port}/callback')
            self.app.start_mal_authorization()
            self.assertIn('client_id=client-id', browser.call_args.args[0])
            self.assertEqual(settings.mal_credentials()['access_token'], '')
            self.app._stop_mal_listener()
            self.app.settings_window.close()

    def test_myanimelist_does_not_authorize_when_callback_port_is_taken(self):
        from anime.ui.i18n import tr

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.webbrowser.open') as browser, socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            self.app.show_settings()
            self.app.mal_client_entry.set_text('client-id')
            self.app.mal_redirect_entry.set_text(f'http://localhost:{sock.getsockname()[1]}/callback')
            self.app.start_mal_authorization()
            browser.assert_not_called()
            self.assertEqual(self.app.mal_status.get_text(), tr('A porta de retorno está em uso. Feche o outro aplicativo ou escolha outra porta cadastrada no MyAnimeList.'))
            self.app.settings_window.close()

    def test_myanimelist_anime_status_shows_progress_and_ignores_stale_results(self):
        from anime.storage import settings
        from anime.ui.i18n import tr

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            self.app._mal_status_generation = 2
            self.app._mal_sync_finished(100, 2, 'alice',
                                        {'status': 'watching', 'num_episodes_watched': 4, 'score': 8}, None)
            text = self.app.anime_mal_status.get_text()
            self.assertIn(tr('Assistindo'), text)
            self.assertIn('4', text)
            self.assertIn('8/10', text)
            self.app._mal_sync_finished(100, 1, 'alice', None, None)
            self.assertEqual(self.app.anime_mal_status.get_text(), text)
            self.app._mal_sync_finished(100, 2, 'alice', None, None)
            self.assertEqual(self.app.anime_mal_status.get_text(),
                             tr('Este anime ainda não está na sua lista do MyAnimeList.'))
            settings.set_mal_credentials(refresh_token='')
            self.app.queue_mal_sync(self.app.current_anime)
            self.assertEqual(self.app.anime_mal_status.get_text(), tr('Conecte sua conta nas configurações.'))

    def test_opening_untracked_anime_never_starts_mal_sync(self):
        from anime.storage import settings
        from anime.ui.i18n import tr

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.ui.mal_ui.mal_sync.sync') as sync:
            settings.set_mal_credentials(username='alice', refresh_token='token')
            self.app.queue_mal_sync(self.app.current_anime)
            sync.assert_not_called()
            self.assertEqual(self.app.anime_mal_status.get_text(), tr('Este anime não está vinculado.'))
            self.assertFalse(self.app.mal_edit_button.get_sensitive())

    def test_mal_editor_only_saves_fields_user_changed(self):
        from anime.services.mal import mal_sync
        from anime.storage import settings

        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
             patch('anime.services.mal.myanimelist.update_list_status') as update, \
             patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 300,
                                       'score': 7, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            spins = [child for child in widgets if isinstance(child, Gtk.SpinButton)]
            spins[0].set_value(301)
            switch = next(child.get_last_child() for child in widgets
                          if isinstance(child, Gtk.Box) and isinstance(child.get_last_child(), Gtk.Switch))
            switch.set_active(True)
            next(child for child in widgets if isinstance(child, Gtk.Button)).emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {'num_watched_episodes': 301, 'is_rewatching': 'true'})
            window.close()

    def test_mal_editor_sets_start_and_finish_dates_when_marked_completed(self):
        from datetime import date
        from anime.services.mal import mal_sync
        from anime.storage import history, settings

        today = date.today().isoformat()
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.mal.myanimelist.update_list_status') as update, \
                patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            history._write([{
                'title': 'Black Clover',
                'magnet': 'magnet:1',
                'watched_at': '2026-12-01T10:00:00+00:00',
                'anilist_id': 100,
            }])
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 11,
                                       'score': 0, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            dropdown = next(c for c in widgets if isinstance(c, Gtk.DropDown))
            dropdown.set_selected(1)  # completed
            save_button = next(c for c in widgets if isinstance(c, Gtk.Button))
            save_button.emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {
                'status': 'completed',
                'start_date': '2026-12-01',
                'finish_date': today,
            })
            window.close()

    def test_mal_editor_preserves_existing_start_date_and_validates_dates(self):
        from datetime import date
        from anime.services.mal import mal_sync
        from anime.storage import settings
        from anime.ui.i18n import tr

        today = date.today().isoformat()
        with tempfile.TemporaryDirectory() as home, patch.object(Path, 'home', return_value=Path(home)), \
                patch('anime.services.mal.myanimelist.update_list_status') as update, \
                patch.object(self.app, 'queue_mal_sync'):
            settings.set_mal_credentials(username='alice', refresh_token='token')
            mal_sync.set_tracked(100, True)
            self.app._show_mal_editor(self.app.current_anime, 20,
                                      {'status': 'watching', 'num_episodes_watched': 11,
                                       'start_date': '2026-01-10', 'score': 0, 'is_rewatching': False}, False)
            windows = Gtk.Window.get_toplevels()
            window = next(windows.get_item(i) for i in range(windows.get_n_items())
                          if windows.get_item(i).get_transient_for() == self.app.window)
            box = window.get_child()
            widgets = []
            child = box.get_first_child()
            while child:
                widgets.append(child)
                child = child.get_next_sibling()
            dropdown = next(c for c in widgets if isinstance(c, Gtk.DropDown))
            dropdown.set_selected(1)  # completed
            entries = []
            for widget in widgets:
                if isinstance(widget, Gtk.Box):
                    col = widget.get_first_child()
                    while col:
                        if isinstance(col, Gtk.Box):
                            inner = col.get_first_child()
                            while inner:
                                if isinstance(inner, Gtk.Entry):
                                    entries.append(inner)
                                inner = inner.get_next_sibling()
                        col = col.get_next_sibling()
            self.assertEqual(entries[0].get_text(), '2026-01-10')
            self.assertEqual(entries[1].get_text(), today)
            entries[1].set_text('invalid-date')
            save_button = next(c for c in widgets if isinstance(c, Gtk.Button))
            save_button.emit('clicked')
            update.assert_not_called()
            feedback = next(c for c in reversed(widgets) if isinstance(c, Gtk.Label))
            self.assertEqual(feedback.get_text(), tr('Use o formato AAAA-MM-DD para as datas.'))
            entries[1].set_text(today)
            save_button.emit('clicked')
            deadline = time.monotonic() + 2
            while not update.called and time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                time.sleep(0.01)
            update.assert_called_once_with(20, {
                'status': 'completed',
                'finish_date': today,
            })
            window.close()


if __name__ == '__main__':
    unittest.main()
