#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mode=all
verbose=0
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
    -v|--verbose)
      verbose=1
      ;;
    -h|--help)
      cat <<'EOF'
Usage: scripts/check.sh [--quick | --python-only | --rust-only] [-v|--verbose]

Runs the project's local verification suite:
  (default)      Python tests, Rust tests, Cargo Clippy, and Ruff (if installed)
  --quick        Python tests and Rust tests only
  --python-only  Python tests only
  --rust-only    Rust tests only
  -v, --verbose  Show full detailed output even when checks pass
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
  c_green=$'\033[32m'
  c_bold_green=$'\033[1;32m'
  c_yellow=$'\033[33m'
  c_red=$'\033[31m'
  c_bold_red=$'\033[1;31m'
  c_reset=$'\033[0m'
else
  c_bold='' c_dim='' c_green='' c_bold_green='' c_yellow='' c_red='' c_bold_red='' c_reset=''
fi

tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

started_at=$SECONDS
failed=0
error_logs=()

print_row() {
  local icon=$1 label_color=$2 label=$3 detail=$4 duration=${5:-}
  local padded
  padded=$(printf '%-12s' "$label")
  if [[ -n "$duration" ]]; then
    printf '  %s %s%s%s  %s  %s%s%s\n' \
      "$icon" "$label_color" "$padded" "$c_reset" "$detail" "$c_dim" "$duration" "$c_reset"
  else
    printf '  %s %s%s%s  %s\n' "$icon" "$label_color" "$padded" "$c_reset" "$detail"
  fi
}

run_quiet_check() {
  local label=$1 ok_detail=$2 log_file=$3
  shift 3
  local t0=$SECONDS
  if ((verbose)); then
    if "$@"; then
      print_row "${c_green}✓${c_reset}" "$c_bold" "$label" "${c_green}${ok_detail}${c_reset}" "$((SECONDS - t0))s"
      return 0
    else
      failed=1
      print_row "${c_red}✗${c_reset}" "$c_bold_red" "$label" "${c_red}failed${c_reset}" "$((SECONDS - t0))s"
      return 1
    fi
  fi

  if "$@" >"$log_file" 2>&1; then
    local detail=$ok_detail
    if [[ "$label" == "Rust Tests" ]]; then
      local passed
      passed=$(awk '/^test result: ok\./ { sum += $4 } END { print sum + 0 }' "$log_file")
      detail="${passed} passed"
    fi
    print_row "${c_green}✓${c_reset}" "$c_bold" "$label" "${c_green}${detail}${c_reset}" "$((SECONDS - t0))s"
    return 0
  else
    failed=1
    print_row "${c_red}✗${c_reset}" "$c_bold_red" "$label" "${c_red}failed${c_reset}" "$((SECONDS - t0))s"
    error_logs+=("${label}|${log_file}")
    return 1
  fi
}

printf '%sAnime Nyaa%s %s· Verification Suite%s\n' "$c_bold" "$c_reset" "$c_dim" "$c_reset"

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "python" ]]; then
  printf '\n%sPython%s\n' "$c_dim" "$c_reset"
  py_args=(scripts/run-tests.py --embedded)
  ((verbose)) && py_args+=(--verbose)
  ((use_color)) && py_args+=(--color) || py_args+=(--no-color)
  if ! python3 "${py_args[@]}"; then
    failed=1
  fi
fi

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "rust" ]]; then
  printf '\n%sRust & Lint%s\n' "$c_dim" "$c_reset"
  run_quiet_check "Rust Tests" "passed" "$tmpdir/rust-test.log" \
    cargo test --locked --manifest-path rust/anime-stream/Cargo.toml || true
fi

if [[ "$mode" == "all" ]]; then
  run_quiet_check "Rust Clippy" "clean" "$tmpdir/rust-clippy.log" \
    cargo clippy --locked --all-targets --manifest-path rust/anime-stream/Cargo.toml -- -D warnings || true

  if command -v ruff >/dev/null 2>&1; then
    run_quiet_check "Python Lint" "clean" "$tmpdir/ruff.log" ruff check . || true
  else
    print_row "${c_yellow}⊘${c_reset}" "$c_dim" "Python Lint" "${c_yellow}ruff not installed${c_reset}"
  fi
fi

if ((${#error_logs[@]} > 0)); then
  printf '\n%s%s%s\n%sError Details%s\n' \
    "$c_dim" '────────────────────────────────────────────────────────' "$c_reset" \
    "$c_bold_red" "$c_reset"
  for entry in "${error_logs[@]}"; do
    label=${entry%%|*}
    log_file=${entry#*|}
    printf '\n  %s[%s]%s\n' "$c_bold_red" "$label" "$c_reset"
    sed 's/^/    /' "$log_file"
  done
fi

elapsed=$((SECONDS - started_at))
printf '\n%s%s%s\n' "$c_dim" '────────────────────────────────────────────────────────' "$c_reset"
if ((failed == 0)); then
  printf '%s✓ All checks passed%s  %s(%ss)%s\n' "$c_bold_green" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 0
else
  printf '%s✗ Checks failed%s  %s(%ss)%s\n' "$c_bold_red" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 1
fi
