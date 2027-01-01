"""Shared typed dataclasses for Nyaa, Internet Archive, and torrent batch sources."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

SourceType = Literal['torrent', 'archive', 'local', 'http', 'unknown']

_VALID_SOURCE_TYPES: frozenset[str] = frozenset({'torrent', 'archive', 'local', 'http', 'unknown'})


def _coerce_source_type(value: Any) -> SourceType:
    text = str(value or '').strip().lower()
    if text in _VALID_SOURCE_TYPES:
        return cast(SourceType, text)
    return 'torrent'


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _str_or_empty(value: Any) -> str:
    if value is None:
        return ''
    return str(value)


@dataclass(slots=True)
class BatchFile:
    """Single playable video file inside a torrent or Internet Archive batch."""

    index: int
    name: str
    size: str = ''
    url: str | None = None
    size_bytes: int | None = None
    stream_url: str | None = None

    @property
    def effective_url(self) -> str | None:
        return self.stream_url or self.url

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'index': self.index,
            'name': self.name,
            'size': self.size,
        }
        if self.url is not None:
            payload['url'] = self.url
        if self.size_bytes is not None:
            payload['size_bytes'] = self.size_bytes
        if self.stream_url is not None:
            payload['stream_url'] = self.stream_url
        return payload

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | BatchFile) -> BatchFile:
        if isinstance(data, BatchFile):
            return data
        raw_index = data.get('index', 0)
        raw_size_bytes = data.get('size_bytes')
        size_bytes: int | None
        if raw_size_bytes is None:
            size_bytes = None
        else:
            try:
                size_bytes = int(raw_size_bytes)
            except (TypeError, ValueError):
                size_bytes = None
        return cls(
            index=int(raw_index or 0),
            name=str(data.get('name') or ''),
            size=_str_or_empty(data.get('size')),
            url=_opt_str(data.get('url')),
            size_bytes=size_bytes,
            stream_url=_opt_str(data.get('stream_url')),
        )


@dataclass(slots=True)
class BatchItem:
    """Unified release/batch entry from Nyaa, Internet Archive, or saved favorites."""

    title: str
    magnet: str
    source_type: SourceType = 'torrent'
    size: str = ''
    seeders: str = ''
    leechers: str = ''
    downloads: str = ''
    date: str = ''
    torrent_url: str | None = None
    description: str = ''
    is_batch: bool = False
    is_favorite: bool = False
    file_count: int | None = None
    archive_files: tuple[BatchFile, ...] = ()

    @property
    def source_url(self) -> str:
        return self.magnet

    def to_dict(self, *, include_archive_files: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'title': self.title,
            'magnet': self.magnet,
            'source_type': self.source_type,
            'size': self.size,
            'seeders': self.seeders,
            'leechers': self.leechers,
            'downloads': self.downloads,
            'date': self.date,
            'is_batch': self.is_batch,
            'is_favorite': self.is_favorite,
        }
        if self.torrent_url is not None:
            payload['torrent_url'] = self.torrent_url
        if self.description:
            payload['description'] = self.description
        if self.file_count is not None:
            payload['file_count'] = self.file_count
        if include_archive_files and self.archive_files:
            payload['archive_files'] = [entry.to_dict() for entry in self.archive_files]
        return payload

    def to_favorite_dict(self) -> dict[str, Any]:
        """Serialize for library persistence without caching archive file lists."""
        return self.to_dict(include_archive_files=False)

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any] | BatchItem,
        *,
        default_title: str = '',
    ) -> BatchItem:
        if isinstance(data, BatchItem):
            return data
        raw_files = data.get('archive_files') or ()
        parsed_files = tuple(
            BatchFile.from_mapping(entry)
            for entry in raw_files
            if isinstance(entry, (BatchFile, Mapping))
        )
        raw_count = data.get('file_count')
        file_count: int | None
        if raw_count is None:
            file_count = None
        else:
            try:
                file_count = int(raw_count)
            except (TypeError, ValueError):
                file_count = None
        raw_title = _str_or_empty(data.get('title'))
        return cls(
            title=raw_title or default_title,
            magnet=_str_or_empty(data.get('magnet')),
            source_type=_coerce_source_type(data.get('source_type')),
            size=_str_or_empty(data.get('size')),
            seeders=_str_or_empty(data.get('seeders')),
            leechers=_str_or_empty(data.get('leechers')),
            downloads=_str_or_empty(data.get('downloads')),
            date=_str_or_empty(data.get('date')),
            torrent_url=_opt_str(data.get('torrent_url')),
            description=_str_or_empty(data.get('description')),
            is_batch=bool(data.get('is_batch', False)),
            is_favorite=bool(data.get('is_favorite', False)),
            file_count=file_count,
            archive_files=parsed_files,
        )


def item_get(
    item: BatchItem | Mapping[str, Any] | None,
    key: str,
    default: Any = None,
) -> Any:
    """Read a field from either a BatchItem dataclass or a plain mapping."""
    if isinstance(item, BatchItem):
        return getattr(item, key, default)
    if isinstance(item, Mapping):
        return item.get(key, default)
    return default
