"""Expose bundled streaming tools (anime-stream, ffmpeg, mpv) and GTK runtime to the packaged app."""
import os
import sys

bundle = getattr(sys, '_MEIPASS', None)
if bundle:
    icon_data_dir = os.path.join(bundle, 'share')
    bundled_icon_theme = os.path.join(icon_data_dir, 'icons', 'hicolor', 'index.theme')
    if os.path.isfile(bundled_icon_theme):
        if sys.platform == 'win32':
            existing_data_dirs = os.environ.get('XDG_DATA_DIRS', '')
            os.environ['XDG_DATA_DIRS'] = (
                os.pathsep.join((icon_data_dir, existing_data_dirs))
                if existing_data_dirs else icon_data_dir
            )
        else:
            data_dirs = os.environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share'
            os.environ['XDG_DATA_DIRS'] = os.pathsep.join((icon_data_dir, data_dirs))

    if sys.platform == 'win32':
        schemas_dir = os.path.join(bundle, 'share', 'glib-2.0', 'schemas')
        if os.path.isfile(os.path.join(schemas_dir, 'gschemas.compiled')):
            os.environ.setdefault('GSETTINGS_SCHEMA_DIR', schemas_dir)

        typelib_candidates = (
            os.path.join(bundle, 'gi_typelibs'),
            os.path.join(bundle, 'lib', 'girepository-1.0'),
        )
        typelib_dirs = [path for path in typelib_candidates if os.path.isdir(path)]
        if typelib_dirs:
            existing_typelibs = os.environ.get('GI_TYPELIB_PATH', '')
            os.environ['GI_TYPELIB_PATH'] = os.pathsep.join(
                typelib_dirs + ([existing_typelibs] if existing_typelibs else [])
            )

        pixbuf_loaders_dir = os.path.join(bundle, 'lib', 'gdk-pixbuf-2.0', '2.10.0', 'loaders')
        pixbuf_cache = os.path.join(bundle, 'lib', 'gdk-pixbuf-2.0', '2.10.0', 'loaders.cache')
        if os.path.isdir(pixbuf_loaders_dir):
            os.environ.setdefault('GDK_PIXBUF_MODULEDIR', pixbuf_loaders_dir)
        if os.path.isfile(pixbuf_cache):
            try:
                import tempfile
                raw_cache = open(pixbuf_cache, 'r', encoding='utf-8').read()
                if '"lib/gdk-pixbuf-2.0/2.10.0/loaders/' in raw_cache:
                    abs_loaders = pixbuf_loaders_dir.replace('\\', '/')
                    resolved_cache = raw_cache.replace(
                        '"lib/gdk-pixbuf-2.0/2.10.0/loaders/',
                        f'"{abs_loaders}/',
                    )
                    runtime_cache = os.path.join(tempfile.gettempdir(), 'anime-nyaa-loaders.cache')
                    with open(runtime_cache, 'w', encoding='utf-8', newline='\n') as fh:
                        fh.write(resolved_cache)
                    os.environ.setdefault('GDK_PIXBUF_MODULE_FILE', runtime_cache)
                else:
                    os.environ.setdefault('GDK_PIXBUF_MODULE_FILE', pixbuf_cache)
            except OSError:
                os.environ.setdefault('GDK_PIXBUF_MODULE_FILE', pixbuf_cache)

        fontconfig_dir = os.path.join(bundle, 'etc', 'fonts')
        if os.path.isdir(fontconfig_dir):
            os.environ.setdefault('FONTCONFIG_PATH', fontconfig_dir)
            fontconfig_file = os.path.join(fontconfig_dir, 'fonts.conf')
            if os.path.isfile(fontconfig_file):
                os.environ.setdefault('FONTCONFIG_FILE', fontconfig_file)

        if hasattr(os, 'add_dll_directory'):
            for dll_dir in (bundle, os.path.join(bundle, 'bin')):
                if os.path.isdir(dll_dir):
                    try:
                        os.add_dll_directory(dll_dir)
                    except OSError:
                        pass

    bundled_paths = (
        bundle if sys.platform == 'win32' else '',
        os.path.join(bundle, 'bin'),
    )
    paths = [path for path in bundled_paths if path and os.path.isdir(path)]
    if paths:
        current_path = os.environ.get('PATH', '')
        os.environ['PATH'] = os.pathsep.join(paths + ([current_path] if current_path else []))
