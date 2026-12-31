"""Unit tests for the Windows GitHub Releases auto-updater."""
from __future__ import annotations

import io
import json
import unittest

from anime.services import updater


class _FakeResponse:
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        self._buf = io.BytesIO(payload)
        self.headers = headers or {}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class UpdaterTests(unittest.TestCase):
    def test_parse_and_compare_versions(self) -> None:
        self.assertEqual(updater.parse_version('v1.5.2'), (1, 5, 2))
        self.assertEqual(updater.parse_version('2.0'), (2, 0, 0))
        self.assertIsNone(updater.parse_version('invalid'))
        self.assertTrue(updater.is_newer_version('v1.5.2', 'v1.5.1'))
        self.assertTrue(updater.is_newer_version('v2.0.0', '1.9.9'))
        self.assertFalse(updater.is_newer_version('v1.5.1', '1.5.1'))
        self.assertFalse(updater.is_newer_version('v1.4.0', '1.5.0'))

    def test_find_windows_installer_asset_prefers_setup_exe(self) -> None:
        release = {
            'assets': [
                {'name': 'anime-nyaa-linux.AppImage', 'browser_download_url': 'https://example.com/a.AppImage'},
                {'name': 'anime-nyaa-windows-x86_64.zip', 'browser_download_url': 'https://example.com/a.zip'},
                {'name': 'other-tool.exe', 'browser_download_url': 'https://example.com/other.exe'},
                {
                    'name': 'anime-nyaa-windows-x86_64-setup-v1.6.0.exe',
                    'browser_download_url': 'https://example.com/setup.exe',
                },
            ]
        }
        self.assertEqual(
            updater.find_windows_installer_asset(release),
            ('anime-nyaa-windows-x86_64-setup-v1.6.0.exe', 'https://example.com/setup.exe'),
        )

    def test_check_for_update_returns_info_when_newer(self) -> None:
        payload = json.dumps({
            'tag_name': 'v1.6.0',
            'draft': False,
            'prerelease': False,
            'body': 'Bug fixes',
            'html_url': 'https://github.com/desenrolado-s/animes-nyaa/releases/tag/v1.6.0',
            'assets': [
                {
                    'name': 'anime-nyaa-windows-x86_64-setup-v1.6.0.exe',
                    'browser_download_url': 'https://example.com/setup.exe',
                }
            ],
        }).encode('utf-8')
        info = updater.check_for_update(
            current_version='1.5.0',
            opener=lambda _req, timeout=10.0: _FakeResponse(payload),
        )
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.tag, 'v1.6.0')
        self.assertEqual(info.version, '1.6.0')
        self.assertEqual(info.download_url, 'https://example.com/setup.exe')

    def test_check_for_update_ignores_older_and_prerelease(self) -> None:
        old_payload = json.dumps({'tag_name': 'v1.5.0', 'assets': []}).encode('utf-8')
        self.assertIsNone(
            updater.check_for_update(
                current_version='1.5.0',
                opener=lambda _req, timeout=10.0: _FakeResponse(old_payload),
            )
        )
        pre_payload = json.dumps({'tag_name': 'v2.0.0', 'prerelease': True, 'assets': []}).encode('utf-8')
        self.assertIsNone(
            updater.check_for_update(
                current_version='1.5.0',
                opener=lambda _req, timeout=10.0: _FakeResponse(pre_payload),
            )
        )


if __name__ == '__main__':
    unittest.main()
