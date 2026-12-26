"""Pure-Python Model Context Protocol (MCP) server facade for Anime Nyaa."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .mcp import (
    MCP_PROTOCOL_VERSION,
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    UNTRUSTED_DATA_NOTICE,
    BoundedJobRunner,
    LiveAppBridge,
    LiveHandler,
    _BTIH_RE,
    _infer_source_type,
    _is_loopback_http_reachable,
    _is_loopback_http_url,
    _magnet_identity,
    _pick_segment_window,
    _resolve_anime_media,
    _resolve_download_file_path,
    _resolve_source,
    _summarize_anime,
    _with_source_fields,
    catalog_tools,
    get_prompt as _get_prompt,
    library_tools,
    playback_tools,
    prompt_definitions as _prompt_definitions,
    resource_definitions as _resource_definitions,
    subtitle_tools,
    tool_definitions as _tool_definitions,
)

__all__ = [
    'AnimeMcpServer',
    'LiveHandler',
    'MCP_PROTOCOL_VERSION',
    'SERVER_INSTRUCTIONS',
    'SERVER_NAME',
    'SERVER_VERSION',
    'UNTRUSTED_DATA_NOTICE',
    '_BTIH_RE',
    '_infer_source_type',
    '_is_loopback_http_reachable',
    '_is_loopback_http_url',
    '_magnet_identity',
    '_pick_segment_window',
    '_resolve_anime_media',
    '_resolve_download_file_path',
    '_resolve_source',
    '_summarize_anime',
    '_with_source_fields',
]


class AnimeMcpServer:
    """Stateless JSON-RPC 2.0 MCP server delegating tools to anime.services.mcp.*."""

    def __init__(self, live_handler: LiveHandler | None = None) -> None:
        self._bridge = LiveAppBridge(live_handler=live_handler)
        self._jobs = BoundedJobRunner()
        self._subtitles = subtitle_tools.SubtitleTools(self._bridge, self._jobs)

    def tool_definitions(self) -> list[dict[str, Any]]:
        return _tool_definitions()

    def _tool_handlers(self) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
        b = self._bridge
        s = self._subtitles
        return {
            'search_anime': catalog_tools.search_anime,
            'search_nyaa_releases': catalog_tools.search_nyaa_releases,
            'search_batches': catalog_tools.search_batches,
            'list_batch_episodes': catalog_tools.list_batch_episodes,
            'toggle_favorite_batch': catalog_tools.toggle_favorite_batch,
            'probe_episode_media': s.probe_episode_media,
            'extract_segment_for_ai': s.extract_segment_for_ai,
            'copy_audio_to_clipboard': s.copy_audio_to_clipboard,
            'search_song_lyrics': s.search_song_lyrics,
            'extract_subtitle_cues': s.extract_subtitle_cues,
            'apply_custom_subtitle': s.apply_custom_subtitle,
            'get_custom_subtitle_status': s.get_custom_subtitle_status,
            'remove_custom_subtitle': s.remove_custom_subtitle,
            'download_episode': lambda args: library_tools.download_episode(b, args),
            'list_downloads': lambda args: library_tools.list_downloads(b, args),
            'get_library_list': library_tools.get_library_list,
            'set_library_anime': lambda args: library_tools.set_library_anime(b, args),
            'get_watch_progress': library_tools.get_watch_progress,
            'set_episode_watched': lambda args: library_tools.set_episode_watched(b, args),
            'get_history': library_tools.get_history,
            'get_app_state': lambda args: playback_tools.get_app_state(b, args),
            'open_anime_in_app': lambda args: playback_tools.open_anime_in_app(b, args),
            'play_episode': lambda args: playback_tools.play_episode(b, args),
            'player_control': lambda args: playback_tools.player_control(b, args),
        }

    def resource_definitions(self) -> list[dict[str, Any]]:
        return _resource_definitions()

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri == 'anime://guide':
            return {
                'contents': [{
                    'uri': uri,
                    'mimeType': 'text/plain',
                    'text': SERVER_INSTRUCTIONS,
                }],
            }
        if uri == 'anime://state':
            data = playback_tools.get_app_state(self._bridge, {})
        elif uri == 'anime://library':
            data = library_tools.get_library_list({})
        elif uri == 'anime://history':
            data = library_tools.get_history({'limit': 50})
        else:
            raise KeyError(f'Recurso MCP desconhecido: {uri}')
        return {
            'contents': [{
                'uri': uri,
                'mimeType': 'application/json',
                'text': json.dumps(data, ensure_ascii=False, indent=2),
            }],
        }

    def prompt_definitions(self) -> list[dict[str, Any]]:
        return _prompt_definitions()

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return _get_prompt(name, arguments)

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request or notification and return response (None for notifications)."""
        if not isinstance(msg, dict):
            return {
                'jsonrpc': '2.0',
                'id': None,
                'error': {'code': -32600, 'message': 'Invalid Request'},
            }
        req_id = msg.get('id')
        is_notification = 'id' not in msg
        method = str(msg.get('method') or '')
        raw_params = msg.get('params')
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

        def ok(result: Any) -> dict[str, Any] | None:
            if is_notification:
                return None
            return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

        def err(code: int, message: str) -> dict[str, Any] | None:
            if is_notification:
                return None
            return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}

        if method == 'initialize':
            client_proto = str(params.get('protocolVersion') or MCP_PROTOCOL_VERSION)
            return ok({
                'protocolVersion': client_proto if client_proto in {'2024-11-05', '2025-03-26'} else MCP_PROTOCOL_VERSION,
                'capabilities': {
                    'tools': {'listChanged': False},
                    'resources': {'subscribe': False, 'listChanged': False},
                    'prompts': {'listChanged': False},
                },
                'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION},
                'instructions': SERVER_INSTRUCTIONS,
            })
        if method in ('notifications/initialized', 'notifications/cancelled'):
            return None
        if method == 'ping':
            return ok({})
        if method == 'tools/list':
            return ok({'tools': self.tool_definitions()})
        if method == 'tools/call':
            name = str(params.get('name') or '')
            raw_arguments = params.get('arguments')
            arguments: dict[str, Any] = raw_arguments if isinstance(raw_arguments, dict) else {}
            fn = self._tool_handlers().get(name)
            if fn is None:
                return err(-32601, f'Ferramenta desconhecida: {name}')
            # Unwrap single-key {'data': ...} envelopes returned by long-running extraction tools.
            try:
                out = fn(arguments)
                body = out.get('data') if (isinstance(out, dict) and set(out.keys()) == {'data'}) else out
                content: list[dict[str, Any]] = [{
                    'type': 'text',
                    'text': json.dumps(body, ensure_ascii=False, indent=2),
                }]
                return ok({'content': content, 'isError': False})
            except Exception as exc:
                return ok({
                    'content': [{'type': 'text', 'text': str(exc)}],
                    'isError': True,
                })
        if method == 'resources/list':
            return ok({'resources': self.resource_definitions()})
        if method == 'resources/read':
            uri = str(params.get('uri') or '')
            try:
                return ok(self.read_resource(uri))
            except KeyError as exc:
                return err(-32602, str(exc))
        if method == 'prompts/list':
            return ok({'prompts': self.prompt_definitions()})
        if method == 'prompts/get':
            prompt_name = str(params.get('name') or '')
            raw_prompt_args = params.get('arguments')
            prompt_args: dict[str, Any] = raw_prompt_args if isinstance(raw_prompt_args, dict) else {}
            try:
                return ok(self.get_prompt(prompt_name, prompt_args))
            except KeyError as exc:
                return err(-32602, str(exc))
        return err(-32601, f'Method not found: {method}')
