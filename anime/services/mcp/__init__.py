"""Modular implementation of the Anime Nyaa MCP server."""
from .helpers import (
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
)
from .jobs import BoundedJobRunner
from .live_bridge import LiveAppBridge, LiveHandler
from .schemas import (
    MCP_PROTOCOL_VERSION,
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    UNTRUSTED_DATA_NOTICE,
    get_prompt,
    prompt_definitions,
    resource_definitions,
    tool_definitions,
)

__all__ = [
    'BoundedJobRunner',
    'LiveAppBridge',
    'LiveHandler',
    'MCP_PROTOCOL_VERSION',
    'SERVER_INSTRUCTIONS',
    'SERVER_NAME',
    'SERVER_VERSION',
    'UNTRUSTED_DATA_NOTICE',
    'get_prompt',
    'prompt_definitions',
    'resource_definitions',
    'tool_definitions',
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
