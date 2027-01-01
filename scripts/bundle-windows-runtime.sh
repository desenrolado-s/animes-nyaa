#!/usr/bin/env bash
set -euo pipefail

bundle_root=${1:?Usage: bundle-windows-runtime.sh <bundle-internal-directory>}
mingw_prefix=${MINGW_PREFIX:-/ucrt64}

if [[ ! -d "$mingw_prefix/bin" ]]; then
  echo "MSYS2 MinGW prefix not found at $mingw_prefix" >&2
  exit 1
fi

mkdir -p "$bundle_root" "$bundle_root/bin"

# 1. Bundle mpv, ffmpeg, and ffprobe directly into _internal so they sit next to the shared UCRT64 DLL set.
for tool in mpv.exe ffmpeg.exe ffprobe.exe; do
  if [[ -f "$mingw_prefix/bin/$tool" ]]; then
    install -m 755 "$mingw_prefix/bin/$tool" "$bundle_root/$tool"
  else
    echo "Missing $mingw_prefix/bin/$tool" >&2
    exit 1
  fi
done

# 2. Bundle GdkPixbuf loaders and rewrite loaders.cache to relative paths for portability.
pixbuf_subdir="lib/gdk-pixbuf-2.0/2.10.0"
if [[ -d "$mingw_prefix/$pixbuf_subdir/loaders" ]]; then
  mkdir -p "$bundle_root/$pixbuf_subdir/loaders"
  cp -f "$mingw_prefix/$pixbuf_subdir/loaders/"*.dll "$bundle_root/$pixbuf_subdir/loaders/"
  GDK_PIXBUF_MODULEDIR="$mingw_prefix/$pixbuf_subdir/loaders" \
    "$mingw_prefix/bin/gdk-pixbuf-query-loaders.exe" --update-cache || true
  if [[ -f "$mingw_prefix/$pixbuf_subdir/loaders.cache" ]]; then
    python3 - "$mingw_prefix/$pixbuf_subdir/loaders.cache" "$bundle_root/$pixbuf_subdir/loaders.cache" <<'PY'
import re, sys
src, dst = sys.argv[1], sys.argv[2]
text = open(src, 'r', encoding='utf-8').read()
text = re.sub(
    r'"[^"]*?/lib/gdk-pixbuf-2\.0/2\.10\.0/loaders/([^"]+)"',
    r'"lib/gdk-pixbuf-2.0/2.10.0/loaders/\1"',
    text.replace('\\', '/'),
)
open(dst, 'w', encoding='utf-8', newline='\n').write(text)
PY
  fi
fi

# 3. Collect all required UCRT64 DLLs for GTK4, Libadwaita, Librsvg, GdkPixbuf loaders, mpv, and ffmpeg.
roots=(
  "$mingw_prefix/bin/libgtk-4-1.dll"
  "$mingw_prefix/bin/libadwaita-1-0.dll"
  "$mingw_prefix/bin/librsvg-2-2.dll"
  "$mingw_prefix/bin/libgdk_pixbuf-2.0-0.dll"
  "$mingw_prefix/bin/mpv.exe"
  "$mingw_prefix/bin/ffmpeg.exe"
  "$mingw_prefix/bin/ffprobe.exe"
)
if [[ -d "$bundle_root/$pixbuf_subdir/loaders" ]]; then
  for loader in "$bundle_root/$pixbuf_subdir/loaders/"*.dll; do
    [[ -f "$loader" ]] && roots+=("$loader")
  done
fi

for target in "${roots[@]}"; do
  if [[ -f "$target" && "$target" == *.dll && "$target" == "$mingw_prefix/bin/"* ]]; then
    cp -f "$target" "$bundle_root/"
  fi
  while IFS= read -r dep; do
    if [[ -n "$dep" && -f "$dep" ]]; then
      cp -f "$dep" "$bundle_root/"
    fi
  done < <(
    ldd "$target" 2>/dev/null \
      | awk '/=>/ { print $3 }' \
      | grep -E "^(${mingw_prefix}|/ucrt64|/mingw64)/bin/.*\.dll$" \
      | sort -u
  )
done

# 4. Compile GSettings schemas so GTK4 and Libadwaita have org.gtk.* and org.gnome.desktop.interface.
schema_src="$mingw_prefix/share/glib-2.0/schemas"
schema_dst="$bundle_root/share/glib-2.0/schemas"
if [[ -d "$schema_src" ]]; then
  mkdir -p "$schema_dst"
  cp -f "$schema_src/"*.xml "$schema_dst/" 2>/dev/null || true
  cp -f "$schema_src/"*.override "$schema_dst/" 2>/dev/null || true
  "$mingw_prefix/bin/glib-compile-schemas.exe" "$schema_dst"
  test -s "$schema_dst/gschemas.compiled"
else
  echo "Missing GSettings schemas directory at $schema_src" >&2
  exit 1
fi

# 5. Bundle fontconfig configuration when present so Pango/Cairo work cleanly without MSYS2 installed.
if [[ -d "$mingw_prefix/etc/fonts" ]]; then
  mkdir -p "$bundle_root/etc"
  cp -rf "$mingw_prefix/etc/fonts" "$bundle_root/etc/"
fi

# 6. Bundle Adwaita icon theme metadata + symbolic icons so GTK4 never falls back to Win32 ExtractIconExW recursion.
if [[ -d "$mingw_prefix/share/icons/Adwaita" ]]; then
  mkdir -p "$bundle_root/share/icons/Adwaita"
  cp -f "$mingw_prefix/share/icons/Adwaita/index.theme" "$bundle_root/share/icons/Adwaita/" 2>/dev/null || true
  if [[ -d "$mingw_prefix/share/icons/Adwaita/symbolic" ]]; then
    cp -rf "$mingw_prefix/share/icons/Adwaita/symbolic" "$bundle_root/share/icons/Adwaita/"
  fi
fi

echo "Bundled Windows GTK4, Libadwaita, GdkPixbuf, GSettings schemas, mpv, ffmpeg and ffprobe into $bundle_root."
