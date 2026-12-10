.PHONY: help test test-py test-rs check

help:
	@echo "Available targets:"
	@echo "  make test     Run Python and Rust unit tests"
	@echo "  make test-py  Run Python unit tests only"
	@echo "  make test-rs  Run Rust unit tests only"
	@echo "  make check    Run full suite (tests + clippy + ruff)"

test:
	@bash scripts/check.sh --quick

test-py:
	@bash scripts/check.sh --python-only

test-rs:
	@bash scripts/check.sh --rust-only

check:
	@bash scripts/check.sh
