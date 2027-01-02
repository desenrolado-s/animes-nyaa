# PyInstaller spec for the host GTK/Libadwaita runtime bundle.
import sys

_extra_datas = [
    ('anime/ui/compiled/*.ui', 'anime/ui/compiled'),
    ('anime/ui/styles/*.css', 'anime/ui/styles'),
]
if sys.platform == 'win32':
    _extra_datas.append(('packaging/windows/anime-nyaa.ico', '.'))

a = Analysis(
    ['anime_app.py'],
    pathex=[],
    binaries=[],
    datas=_extra_datas,
    hiddenimports=[
        'gi.repository.Gtk',
        'gi.repository.Adw',
        'gi.repository.Gio',
        'gi.repository.GLib',
    ],
    hookspath=[],
    hooksconfig={
        'gi': {
            'icons': [],
            'themes': [],
            'languages': [],
            'module-versions': {'Gtk': '4.0', 'Gdk': '4.0'},
        }
    },
    runtime_hooks=[
        'scripts/pyi_rth_ca_bundle.py',
        'scripts/pyi_rth_bundled_tools.py',
    ],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='anime-nyaa',
    icon='packaging/windows/anime-nyaa.ico' if sys.platform == 'win32' else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # Disable UPX on Windows to avoid corrupting the PyInstaller bootloader or GTK/UCRT64 DLLs.
    upx=(sys.platform != 'win32'),
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=(sys.platform != 'win32'),
    name='anime-nyaa',
)
