"""MyAnimeList account controls and asynchronous progress synchronization."""
from __future__ import annotations

import re
import threading
import webbrowser
from datetime import date, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from gi.repository import GLib

from ..services.mal import mal_callback, mal_sync, myanimelist
from ..services.metadata import anilist
from ..storage import history, settings
from .i18n import tr
from .loader import bind_widgets, load_ui

if TYPE_CHECKING:
    from gi.repository import Gtk

    from .contracts import AnimeAppProtocol


_MAL_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _default_start_date(anime_id):
    """Return the earliest local watch date for an anime, or today's ISO date."""
    dates = []
    for entry in history.load():
        if str(entry.get('anilist_id') or '') != str(anime_id):
            continue
        watched_at = entry.get('watched_at') or ''
        try:
            parsed = datetime.fromisoformat(watched_at)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        dates.append(parsed.date().isoformat())
    today = date.today().isoformat()
    return min(min(dates), today) if dates else today


def _is_valid_mal_date(value):
    if not _MAL_DATE_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


class MalUI:
    if TYPE_CHECKING:
        mal_client_entry: Gtk.Entry
        mal_secret_entry: Gtk.PasswordEntry
        mal_redirect_entry: Gtk.Entry
        mal_status: Gtk.Label
        mal_auth_button: Gtk.Button
        mal_callback_entry: Gtk.Entry
        _mal_authorization: tuple[str, str, str, str, str] | None
        _mal_listener: mal_callback.CallbackListener | None
        _mal_exchange_pending: bool
        _mal_status_generation: int

    def build_mal_settings(self: AnimeAppProtocol):
        credentials = settings.mal_credentials()
        builder = load_ui('mal_settings')
        bind_widgets(
            self, builder,
            'mal_client_entry', 'mal_secret_entry', 'mal_redirect_entry',
            'mal_status', 'mal_auth_button', 'mal_callback_entry',
        )
        self.mal_client_entry.set_text(credentials['client_id'])
        self.mal_secret_entry.set_text(credentials['client_secret'])
        self.mal_redirect_entry.set_text(credentials['redirect_uri'] or 'http://localhost:8765/callback')
        self.mal_status.set_label(self.mal_status_text())
        self.mal_auth_button.connect('clicked', self.start_mal_authorization)
        disconnect_button = builder.get_object('mal_disconnect_button')
        if disconnect_button is not None:
            disconnect_button.connect('clicked', self.disconnect_mal)
        finish_button = builder.get_object('mal_finish_button')
        if finish_button is not None:
            finish_button.connect('clicked', self.finish_mal_authorization)
        return builder.get_object('mal_group')

    @staticmethod
    def mal_status_text():
        credentials = settings.mal_credentials()
        if credentials['refresh_token']:
            return tr('Conectado ao MyAnimeList')
        return tr('Conta não conectada')

    def start_mal_authorization(self: AnimeAppProtocol, *_args):
        client_id = self.mal_client_entry.get_text().strip()
        client_secret = self.mal_secret_entry.get_text().strip()
        redirect_uri = self.mal_redirect_entry.get_text().strip()
        parsed = urlparse(redirect_uri)
        if not client_id or parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.query or parsed.fragment:
            self.mal_status.set_text(tr('Informe o ID do cliente e uma URL de redirecionamento válida.'))
            return
        url, verifier, state = myanimelist.new_authorization(client_id, redirect_uri)
        self._stop_mal_listener()
        self._mal_authorization = (client_id, redirect_uri, verifier, state, client_secret)
        pending = self._mal_authorization
        self.mal_callback_entry.set_text('')
        try:
            self._mal_listener = mal_callback.CallbackListener(
                redirect_uri, state,
                lambda code: GLib.idle_add(self._mal_received_code, pending, code),
                tr('Autorização recebida. Volte ao aplicativo para concluir a conexão.'),
                tr('Retorno inválido. Volte ao aplicativo e tente novamente.'))
        except OSError:
            self._mal_authorization = None
            self._mal_listener = None
            self.mal_status.set_text(tr('A porta de retorno está em uso. Feche o outro aplicativo ou escolha outra porta cadastrada no MyAnimeList.'))
            return
        except ValueError:
            self._mal_listener = None
        try:
            opened = webbrowser.open(url)
        except Exception:
            opened = False
        if not opened:
            self._stop_mal_listener()
            self.mal_status.set_text(tr('Não foi possível abrir o navegador.'))
            return
        self.mal_status.set_text(tr('Autorize no navegador; a conexão será concluída automaticamente.')
                                 if self._mal_listener else
                                 tr('Autorize no navegador e cole a URL de retorno.'))

    def finish_mal_authorization(self: AnimeAppProtocol, *_args):
        pending = getattr(self, '_mal_authorization', None)
        if not pending:
            self.mal_status.set_text(tr('Inicie a autorização primeiro.'))
            return
        client_id, redirect_uri, verifier, state, client_secret = pending
        try:
            code = myanimelist.callback_code(self.mal_callback_entry.get_text(), redirect_uri, state)
        except ValueError as error:
            self.mal_status.set_text(tr(str(error)))
            return
        self._mal_received_code(pending, code)

    def _stop_mal_listener(self: AnimeAppProtocol):
        listener = getattr(self, '_mal_listener', None)
        self._mal_listener = None
        if listener:
            listener.close()

    def cancel_mal_authorization(self: AnimeAppProtocol, *_args):
        self._mal_authorization = None
        self._mal_exchange_pending = False
        self._stop_mal_listener()
        return False

    def _mal_received_code(self: AnimeAppProtocol, pending, code):
        if pending != getattr(self, '_mal_authorization', None) or getattr(self, '_mal_exchange_pending', False):
            return False
        self._mal_exchange_pending = True
        self._stop_mal_listener()
        client_id, redirect_uri, verifier, state, client_secret = pending
        self.mal_auth_button.set_sensitive(False)
        self.mal_status.set_text(tr('Concluindo conexão…'))

        def worker():
            try:
                tokens = myanimelist.exchange_code(client_id, redirect_uri, verifier, code, client_secret)
                username = myanimelist.user_name(tokens.get('access_token', ''))
                if not username:
                    raise RuntimeError('MyAnimeList did not return a username')
                GLib.idle_add(self._finish_mal_connection, pending, tokens, username, None)
            except Exception as error:
                GLib.idle_add(self._finish_mal_connection, pending, None, '', str(error))
        threading.Thread(target=worker, daemon=True).start()
        return False

    def _finish_mal_connection(self: AnimeAppProtocol, pending, tokens, username, error):
        if pending != getattr(self, '_mal_authorization', None):
            return False
        self._mal_exchange_pending = False
        self.mal_auth_button.set_sensitive(True)
        if error:
            self.mal_status.set_text(tr('Falha ao conectar ao MyAnimeList.'))
            return False
        try:
            myanimelist.save_tokens(pending[0], pending[1], tokens, username=username, client_secret=pending[4])
        except (OSError, ValueError, RuntimeError):
            self.mal_status.set_text(tr('Falha ao conectar ao MyAnimeList.'))
            return False
        self._mal_authorization = None
        self.mal_callback_entry.set_text('')
        self.mal_status.set_text(self.mal_status_text())
        if self.current_anime:
            self.queue_mal_sync(self.current_anime)
        return False

    def disconnect_mal(self: AnimeAppProtocol, *_args):
        self.cancel_mal_authorization()
        myanimelist.disconnect()
        self.mal_callback_entry.set_text('')
        self.mal_status.set_text(self.mal_status_text())
        self._mal_status_generation = getattr(self, '_mal_status_generation', 0) + 1
        if self.current_anime:
            self.queue_mal_sync(self.current_anime)

    def queue_mal_sync(self: AnimeAppProtocol, media, push_through=None):
        if not media:
            return
        media = dict(media)
        credentials = settings.mal_credentials()
        current = (self.current_anime or {}).get('id') == media.get('id')
        tracked = bool(credentials['refresh_token'] and mal_sync.is_tracked(media.get('id')))
        generation = getattr(self, '_mal_status_generation', 0)
        if current:
            generation += 1
            self._mal_status_generation = generation
            self.mal_track_button.set_label(tr('Parar de acompanhar') if tracked else tr('Acompanhar no MyAnimeList'))
            self.mal_track_button.set_sensitive(bool(credentials['refresh_token']))
            self.mal_edit_button.set_sensitive(tracked)
            self.anime_mal_status.set_text(
                tr('Consultando MyAnimeList…') if tracked else
                tr('Este anime não está vinculado.') if credentials['refresh_token'] else
                tr('Conecte sua conta nas configurações.'))
        if not tracked:
            return
        revision = mal_sync.revision(media.get('id'), credentials['username'])
        def worker():
            try:
                if mal_sync.sync(media, push_through=push_through, expected_revision=revision):
                    mal_id = media.get('idMal') or anilist.mal_id(media['id'])
                    status = myanimelist.get_list_status(mal_id)
                    GLib.idle_add(self._mal_sync_finished, media.get('id'), generation,
                                  credentials['username'], status, None)
            except Exception:
                GLib.idle_add(self._mal_sync_finished, media.get('id'), generation,
                              credentials['username'], None, True)
        threading.Thread(target=worker, daemon=True).start()

    def toggle_mal_tracking(self: AnimeAppProtocol, *_args):
        media = self.current_anime or {}
        anime_id = media.get('id')
        try:
            if mal_sync.set_tracked(anime_id, not mal_sync.is_tracked(anime_id)):
                self.queue_mal_sync(media)
        except OSError:
            self.show_notice(tr('Não foi possível salvar o acompanhamento do MyAnimeList.'))

    def open_mal_editor(self: AnimeAppProtocol, *_args):
        media = dict(self.current_anime or {})
        if not mal_sync.is_tracked(media.get('id')):
            return
        self.mal_edit_button.set_sensitive(False)
        self.anime_mal_status.set_text(tr('Consultando MyAnimeList…'))

        def worker():
            try:
                mal_id = media.get('idMal') or anilist.mal_id(media['id'])
                if not mal_id:
                    raise ValueError('Missing MAL ID')
                status = myanimelist.get_list_status(mal_id)
                GLib.idle_add(self._show_mal_editor, media, mal_id, status, False)
            except Exception:
                GLib.idle_add(self._show_mal_editor, media, None, None, True)
        threading.Thread(target=worker, daemon=True).start()

    def _show_mal_editor(self: AnimeAppProtocol, media, mal_id, status, error):
        if (self.current_anime or {}).get('id') != media.get('id') or not mal_sync.is_tracked(media.get('id')):
            return False
        self.mal_edit_button.set_sensitive(True)
        if error:
            self.anime_mal_status.set_text(tr('Não foi possível consultar o MyAnimeList.'))
            return False
        new_entry = not status
        status = status or {}
        username = settings.mal_credentials()['username']

        builder = load_ui('mal_editor_window')
        window = builder.get_object('mal_editor_window')
        window.set_transient_for(self.window)

        states = ['watching', 'completed', 'on_hold', 'dropped', 'plan_to_watch']
        state = builder.get_object('state_dropdown')
        state.set_selected(states.index(status['status']) if status.get('status') in states else 4)

        count = builder.get_object('count_spin')
        count.set_value(int(status.get('num_episodes_watched') or 0))

        score = builder.get_object('score_spin')
        score.set_value(int(status.get('score') or 0))

        rewatch = builder.get_object('rewatch_switch')
        rewatch.set_active(bool(status.get('is_rewatching')))

        rewatch_count_label = builder.get_object('rewatch_count_label')
        rewatch_count_label.set_label(
            tr('Vezes que reassistiu') if 'num_times_rewatched' in status else
            tr('Vezes que reassistiu (valor não informado pelo MyAnimeList)')
        )
        rewatch_count = builder.get_object('rewatch_count_spin')
        rewatch_count.set_value(int(status.get('num_times_rewatched') or 0))
        rewatch_count_changed = [False]
        rewatch_count.connect('value-changed', lambda *_: rewatch_count_changed.__setitem__(0, True))

        initial_start = (status.get('start_date') or '').strip()
        initial_finish = (status.get('finish_date') or '').strip()
        start_entry = builder.get_object('start_entry')
        start_entry.set_text(initial_start)
        finish_entry = builder.get_object('finish_entry')
        finish_entry.set_text(initial_finish)

        auto_filled = {'start': False, 'finish': False}
        updating_dates = [False]

        def _set_date_entry(entry, value):
            updating_dates[0] = True
            try:
                entry.set_text(value)
            finally:
                updating_dates[0] = False

        def _on_start_changed(*_args):
            if not updating_dates[0]:
                auto_filled['start'] = False

        def _on_finish_changed(*_args):
            if not updating_dates[0]:
                auto_filled['finish'] = False

        def _on_state_changed(*_args):
            if states[state.get_selected()] == 'completed':
                if not start_entry.get_text().strip():
                    _set_date_entry(start_entry, _default_start_date(media['id']))
                    auto_filled['start'] = True
                if not finish_entry.get_text().strip():
                    _set_date_entry(finish_entry, date.today().isoformat())
                    auto_filled['finish'] = True
            else:
                if auto_filled['start']:
                    _set_date_entry(start_entry, initial_start)
                    auto_filled['start'] = False
                if auto_filled['finish']:
                    _set_date_entry(finish_entry, initial_finish)
                    auto_filled['finish'] = False

        start_entry.connect('changed', _on_start_changed)
        finish_entry.connect('changed', _on_finish_changed)
        state.connect('notify::selected', _on_state_changed)

        initial = (state.get_selected(), count.get_value_as_int(), score.get_value_as_int(),
                   rewatch.get_active(), rewatch_count.get_value_as_int(), initial_start, initial_finish)
        feedback = builder.get_object('feedback_label')
        save = builder.get_object('save_button')

        def save_clicked(_button):
            if not mal_sync.is_tracked(media['id']):
                feedback.set_text(tr('Este anime não está vinculado.'))
                return
            start_value = start_entry.get_text().strip()
            finish_value = finish_entry.get_text().strip()
            if (start_value and not _is_valid_mal_date(start_value)) or (
                    finish_value and not _is_valid_mal_date(finish_value)):
                feedback.set_text(tr('Use o formato AAAA-MM-DD para as datas.'))
                return
            current = (state.get_selected(), count.get_value_as_int(), score.get_value_as_int(),
                       rewatch.get_active(), rewatch_count.get_value_as_int(), start_value, finish_value)
            changes = {}
            if new_entry or current[0] != initial[0]:
                changes['status'] = states[current[0]]
            if current[1] != initial[1]:
                changes['num_watched_episodes'] = current[1]
            if current[2] != initial[2]:
                changes['score'] = current[2]
            if current[3] != initial[3]:
                changes['is_rewatching'] = 'true' if current[3] else 'false'
            if rewatch_count_changed[0]:
                changes['num_times_rewatched'] = current[4]
            if current[5] != initial[5]:
                changes['start_date'] = current[5]
            if current[6] != initial[6]:
                changes['finish_date'] = current[6]
            if not changes:
                window.close()
                return
            save.set_sensitive(False)
            feedback.set_text(tr('Salvando…'))
            mal_sync.reserve_manual_edit(media['id'], username)
            def worker():
                try:
                    mal_sync.save_manual(media['id'], mal_id, username, changes)
                    GLib.idle_add(done, None)
                except Exception:
                    GLib.idle_add(done, True)
            threading.Thread(target=worker, daemon=True).start()

        def done(error):
            if error:
                save.set_sensitive(True)
                feedback.set_text(tr('Não foi possível salvar no MyAnimeList.'))
            else:
                window.close()
                if (self.current_anime or {}).get('id') == media['id']:
                    self.queue_mal_sync(media)
            return False

        save.connect('clicked', save_clicked)
        self.install_modal_shortcuts(
            window,
            on_primary=lambda: save.emit('clicked'),
            on_save=lambda: save.emit('clicked'),
        )
        window.present()
        return False

    def _mal_sync_finished(self: AnimeAppProtocol, anime_id, generation, username, status, error):
        credentials = settings.mal_credentials()
        if ((self.current_anime or {}).get('id') != anime_id or
                generation != getattr(self, '_mal_status_generation', 0) or
                not credentials['refresh_token'] or credentials['username'] != username):
            return False
        self.refresh_watched_episodes()
        if error:
            self.anime_mal_status.set_text(tr('Não foi possível consultar o MyAnimeList.'))
            self.show_notice(tr('Falha ao sincronizar com MyAnimeList. Tente novamente ao abrir o anime.'))
        else:
            self.anime_mal_status.set_text(self.format_mal_anime_status(status))
        return False

    @staticmethod
    def format_mal_anime_status(status):
        if not status:
            return tr('Este anime ainda não está na sua lista do MyAnimeList.')
        labels = {'watching': 'Assistindo', 'completed': 'Concluído', 'on_hold': 'Em espera',
                  'dropped': 'Abandonado', 'plan_to_watch': 'Planejo assistir'}
        state = tr(labels.get(status.get('status'), 'Status desconhecido'))
        episodes = int(status.get('num_episodes_watched') or 0)
        score = int(status.get('score') or 0)
        result = tr('{status} · {count} episódio(s) assistido(s)').format(status=state, count=episodes)
        if score:
            result += ' · ' + tr('Nota: {score}/10').format(score=score)
        return result
