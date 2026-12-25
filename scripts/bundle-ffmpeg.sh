#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
bundle_root=${1:?Usage: bundle-ffmpeg.sh <bundle-internal-directory>}

ffmpeg_version="7.1.1"
ffmpeg_tar="ffmpeg-${ffmpeg_version}.tar.xz"
ffmpeg_url="https://ffmpeg.org/releases/${ffmpeg_tar}"
ffmpeg_sha256="733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1"

cache_dir="$repo_root/build/ffmpeg-${ffmpeg_version}"
cached_bin="$cache_dir/ffmpeg"

if [[ ! -x "$cached_bin" ]]; then
  work_dir="$(mktemp -d "${TMPDIR:-/tmp}/anime-nyaa-ffmpeg-XXXXXX")"
  trap 'rm -rf "$work_dir"' EXIT

  curl --fail --location --retry 3 "$ffmpeg_url" --output "$work_dir/$ffmpeg_tar"
  echo "$ffmpeg_sha256  $work_dir/$ffmpeg_tar" | sha256sum -c -
  tar -xf "$work_dir/$ffmpeg_tar" -C "$work_dir"

  src_dir="$work_dir/ffmpeg-${ffmpeg_version}"
  extra_asm=()
  if ! command -v nasm >/dev/null 2>&1 && ! command -v yasm >/dev/null 2>&1; then
    extra_asm+=(--disable-x86asm)
  fi

  pushd "$src_dir" >/dev/null
  ./configure \
    --disable-everything \
    --disable-doc \
    --disable-ffplay \
    --disable-ffprobe \
    --disable-network \
    --enable-protocol=file \
    --enable-demuxer=matroska,mov,ogg,wav,flac,srt,ass,webvtt \
    --enable-muxer=matroska,mp4,wav,flac,null,srt,ass,webvtt \
    --enable-parser=h264,hevc,aac,ac3,opus,flac,mpegaudio,vorbis \
    --enable-decoder=srt,subrip,ass,ssa,mov_text,aac,ac3,eac3,opus,flac,vorbis,mp3,pcm_s16le \
    --enable-encoder=srt,subrip,ass,ssa,mov_text,pcm_s16le,flac \
    --enable-filter=aresample,aformat,anull,silencedetect,volumedetect \
    --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,aac_adtstoasc \
    "${extra_asm[@]}"

  make -j"$(nproc)"
  strip ffmpeg
  popd >/dev/null

  mkdir -p "$cache_dir"
  install -m 755 "$src_dir/ffmpeg" "$cached_bin"
fi

mkdir -p "$bundle_root/bin"
install -m 755 "$cached_bin" "$bundle_root/bin/ffmpeg"
