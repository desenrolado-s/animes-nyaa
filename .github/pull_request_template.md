## Summary

<!-- Briefly describe what changed and why. -->

## Screenshots <!-- Remove if not applicable -->

## Checklist

- [ ] Target branch is `dev`
- [ ] Ran Python tests (`python3 -m unittest discover -s tests -v`)
- [ ] Ran Rust checks if `rust/` changed (`cargo test --locked` and `cargo clippy --locked --all-targets -- -D warnings`)
- [ ] Recompiled Blueprints if `.blp` changed (`./scripts/compile-blueprints.sh`)
