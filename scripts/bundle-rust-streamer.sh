#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
bundle_root=${1:?Usage: bundle-rust-streamer.sh <bundle-internal-directory>}
manifest="$repo_root/rust/anime-stream/Cargo.toml"

cargo build --release --locked --manifest-path "$manifest"

binary="$repo_root/rust/anime-stream/target/release/anime-stream"
dest_name="anime-stream"
if [[ -f "${binary}.exe" ]]; then
  binary="${binary}.exe"
  dest_name="anime-stream.exe"
fi
test -f "$binary"

mkdir -p "$bundle_root/bin"
install -m 755 "$binary" "$bundle_root/bin/$dest_name"

cat > "$bundle_root/ANIME-STREAM.txt" <<'EOF'
Bundled streaming helper

anime-stream (Rust, powered by librqbit, MIT License)

mpv, GTK 4 and Libadwaita are provided by the host system.
EOF
