#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mode=all
while (($# > 0)); do
  case "$1" in
    --quick|--tests-only)
      mode=tests
      ;;
    --python-only)
      mode=python
      ;;
    --rust-only)
      mode=rust
      ;;
    -h|--help)
      cat <<'EOF'
Usage: scripts/check.sh [--quick | --python-only | --rust-only]

Runs the project's local verification suite:
  (default)      Python tests, Rust tests, Cargo Clippy, and Ruff (if installed)
  --quick        Python tests and Rust tests only
  --python-only  Python tests only
  --rust-only    Rust tests only
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
  shift
done

use_color=0
if [[ -z "${NO_COLOR:-}" ]]; then
  if [[ -t 1 || -n "${FORCE_COLOR:-}" || "${GITHUB_ACTIONS:-}" == "true" ]]; then
    use_color=1
  fi
fi

if ((use_color)); then
  c_bold=$'\033[1m'
  c_dim=$'\033[2m'
  c_cyan=$'\033[1;36m'
  c_green=$'\033[1;32m'
  c_yellow=$'\033[33m'
  c_red=$'\033[1;31m'
  c_reset=$'\033[0m'
else
  c_bold='' c_dim='' c_cyan='' c_green='' c_yellow='' c_red='' c_reset=''
fi

section() {
  printf '\n%s==> %s%s\n' "$c_cyan" "$1" "$c_reset"
}

started_at=$SECONDS
failed=0

run_step() {
  local title=$1
  shift
  section "$title"
  if "$@"; then
    return 0
  else
    failed=1
    return 1
  fi
}

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "python" ]]; then
  run_step "Python unit tests" python3 scripts/run-tests.py || true
fi

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "rust" ]]; then
  run_step "Rust unit tests" \
    cargo test --locked --manifest-path rust/anime-stream/Cargo.toml || true
fi

if [[ "$mode" == "all" ]]; then
  run_step "Rust clippy" \
    cargo clippy --locked --all-targets --manifest-path rust/anime-stream/Cargo.toml -- -D warnings || true

  section "Python lint (ruff)"
  if command -v ruff >/dev/null 2>&1; then
    ruff check . || failed=1
  else
    printf '  %s⊘ ruff not installed (skipped)%s\n' "$c_yellow" "$c_reset"
  fi
fi

elapsed=$((SECONDS - started_at))
printf '\n%s%s%s\n' "$c_dim" '────────────────────────────────────────────────────────────────────────' "$c_reset"
if ((failed == 0)); then
  printf '%sALL CHECKS PASSED%s %s(%ss)%s\n' "$c_green" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 0
else
  printf '%sCHECKS FAILED%s %s(%ss)%s\n' "$c_red" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 1
fi
