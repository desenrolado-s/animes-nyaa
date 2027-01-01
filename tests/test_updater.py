"""Unit tests for the Windows GitHub Releases auto-updater."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tempfile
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

    def test_parse_sha256sums_and_download_verification(self) -> None:
        content = b'fake-installer-payload'
        good_hash = hashlib.sha256(content).hexdigest()
        sums_text = (
            f'{good_hash} *anime-nyaa-windows-x86_64-setup.exe\n'
            f'{"0" * 64}  anime-nyaa-windows-x86_64.zip\n'
        )
        self.assertEqual(
            updater.parse_sha256sums(sums_text, 'anime-nyaa-windows-x86_64-setup.exe'),
            good_hash,
        )
        self.assertIsNone(updater.parse_sha256sums(sums_text, 'missing.exe'))

        info = updater.UpdateInfo(
            version='1.6.0',
            tag='v1.6.0',
            notes='',
            download_url='https://example.com/setup.exe',
            asset_name='anime-nyaa-windows-x86_64-setup.exe',
            html_url='',
            checksums_url='https://example.com/SHA256SUMS-windows.txt',
        )

        def fake_opener(req, timeout=10.0):
            if req.full_url.endswith('.txt'):
                return _FakeResponse(sums_text.encode('utf-8'))
            return _FakeResponse(content, headers={'Content-Length': str(len(content))})

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = updater.download_update(info, dest_dir=tmp_path, opener=fake_opener)
            self.assertTrue(dest.is_file())
            self.assertEqual(updater.compute_sha256(dest), good_hash)

            bad_tmp = tmp_path / 'bad'
            with self.assertRaises(ValueError):
                updater.download_update(
                    info,
                    dest_dir=bad_tmp,
                    opener=lambda _req, timeout=10.0: _FakeResponse(b'corrupted'),
                    expected_sha256=good_hash,
                )
            self.assertFalse((bad_tmp / info.asset_name).exists())
            self.assertFalse((bad_tmp / f'{info.asset_name}.part').exists())


if __name__ == '__main__':
    unittest.main()
