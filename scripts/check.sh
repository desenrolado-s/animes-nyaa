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
  -v, --verbose  Include skip reasons and full Rust/lint logs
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
  c_green=$'\033[32m'
  c_bold_green=$'\033[1;32m'
  c_yellow=$'\033[33m'
  c_red=$'\033[31m'
  c_bold_red=$'\033[1;31m'
  c_reset=$'\033[0m'
else
  c_bold='' c_dim='' c_cyan='' c_green='' c_bold_green='' c_yellow='' c_red='' c_bold_red='' c_reset=''
fi

tmpdir=$(mktemp -d)
trap 'rm -rf "$tmpdir"' EXIT

started_at=$SECONDS
failed=0
error_logs=()

print_row() {
  local label_color=$1 label=$2 icon=$3 detail=${4:-}
  local padded
  padded=$(printf '%-48s' "$label")
  if [[ -n "$detail" ]]; then
    printf '  %s%s%s  %s  %s%s%s\n' \
      "$label_color" "$padded" "$c_reset" "$icon" "$c_dim" "$detail" "$c_reset"
  else
    printf '  %s%s%s  %s\n' "$label_color" "$padded" "$c_reset" "$icon"
  fi
}

render_rust_tests() {
  local log_file=$1
  python3 - "$log_file" "$use_color" <<'PY'
import re, sys

log_path, use_color = sys.argv[1], sys.argv[2] == '1'
green = '\033[32m' if use_color else ''
yellow = '\033[33m' if use_color else ''
red = '\033[31m' if use_color else ''
dim = '\033[2m' if use_color else ''
reset = '\033[0m' if use_color else ''

pattern = re.compile(r'^test\s+(\S+)\s+\.\.\.\s+(ok|FAILED|ignored)\s*$')
rows = []
with open(log_path, encoding='utf-8', errors='replace') as fh:
    for line in fh:
        m = pattern.match(line.strip())
        if not m:
            continue
        raw, status = m.group(1), m.group(2)
        leaf = raw.split('::')[-1]
        if leaf.startswith('test_'):
            leaf = leaf[5:]
        words = leaf.replace('_', ' ').split()
        if words:
            words[0] = words[0].capitalize()
        title = ' '.join(words) or raw
        rows.append((title, status))

if not rows:
    sys.exit(0)

width = max(48, max(len(t) for t, _ in rows))
for title, status in rows:
    padded = title.ljust(width)
    if status == 'ok':
        print(f'  {padded}  {green}✓{reset}')
    elif status == 'ignored':
        print(f'  {dim}{padded}{reset}  {yellow}⊘{reset}')
    else:
        print(f'  {red}{padded}{reset}  {red}✗{reset}')
PY
}

run_quiet_check() {
  local label=$1 log_file=$2
  shift 2
  local t0=$SECONDS
  if "$@" >"$log_file" 2>&1; then
    print_row "" "$label" "${c_green}✓${c_reset}" "$((SECONDS - t0))s"
    return 0
  else
    failed=1
    print_row "$c_bold_red" "$label" "${c_red}✗${c_reset}" "$((SECONDS - t0))s"
    error_logs+=("${label}|${log_file}")
    return 1
  fi
}

printf '%sAnime Nyaa%s %s· Verification Suite%s\n' "$c_bold" "$c_reset" "$c_dim" "$c_reset"

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "python" ]]; then
  printf '\n'
  py_args=(scripts/run-tests.py --embedded)
  ((verbose)) && py_args+=(--verbose)
  ((use_color)) && py_args+=(--color) || py_args+=(--no-color)
  if ! python3 "${py_args[@]}"; then
    failed=1
  fi
fi

if [[ "$mode" == "all" || "$mode" == "tests" || "$mode" == "rust" ]]; then
  printf '\n%sRust · anime-stream%s\n' "$c_cyan" "$c_reset"
  rust_log="$tmpdir/rust-test.log"
  if cargo test --locked --manifest-path rust/anime-stream/Cargo.toml >"$rust_log" 2>&1; then
    render_rust_tests "$rust_log"
  else
    failed=1
    render_rust_tests "$rust_log"
    error_logs+=("Rust Tests|${rust_log}")
  fi
fi

if [[ "$mode" == "all" ]]; then
  printf '\n%sLint%s\n' "$c_cyan" "$c_reset"
  run_quiet_check "Rust Clippy" "$tmpdir/rust-clippy.log" \
    cargo clippy --locked --all-targets --manifest-path rust/anime-stream/Cargo.toml -- -D warnings || true

  if command -v ruff >/dev/null 2>&1; then
    run_quiet_check "Python Lint (ruff)" "$tmpdir/ruff.log" ruff check . || true
  else
    print_row "$c_dim" "Python Lint (ruff not installed)" "${c_yellow}⊘${c_reset}"
  fi
fi

if ((${#error_logs[@]} > 0)); then
  printf '\n%s%s%s\n%sError Details%s\n' \
    "$c_dim" '────────────────────────────────────────────────────────────────────' "$c_reset" \
    "$c_bold_red" "$c_reset"
  for entry in "${error_logs[@]}"; do
    label=${entry%%|*}
    log_file=${entry#*|}
    printf '\n  %s[%s]%s\n' "$c_bold_red" "$label" "$c_reset"
    sed 's/^/    /' "$log_file"
  done
fi

elapsed=$((SECONDS - started_at))
printf '\n%s%s%s\n' "$c_dim" '────────────────────────────────────────────────────────────────────' "$c_reset"
if ((failed == 0)); then
  printf '%s✓ All checks passed%s  %s(%ss)%s\n' "$c_bold_green" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 0
else
  printf '%s✗ Checks failed%s  %s(%ss)%s\n' "$c_bold_red" "$c_reset" "$c_dim" "$elapsed" "$c_reset"
  exit 1
fi
