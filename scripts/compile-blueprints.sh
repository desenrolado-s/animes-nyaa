#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

blp_dir="anime/ui/blueprints"
out_dir="anime/ui/compiled"

mkdir -p "$out_dir"
shopt -s nullglob
blp_files=("$blp_dir"/*.blp)
if [ ${#blp_files[@]} -eq 0 ]; then
  echo "No Blueprint (.blp) files found in $blp_dir" >&2
  exit 1
fi

blueprint-compiler batch-compile "$out_dir" "$blp_dir" "${blp_files[@]}"
