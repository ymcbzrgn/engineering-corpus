## What and why

<!-- The change, and the problem it solves. Link the issue if there is one. -->

## Checklist

- [ ] The new behaviour has a test that failed before the change.
- [ ] `uvx ruff@0.17.3 check python tests`, `uvx ruff@0.17.3 format --check python tests` and `uv run --no-sync pytest -q` pass.
- [ ] Rust changes: `cargo fmt --all --check`, `cargo clippy --workspace --all-targets --locked -- -D warnings` and
      `cargo test --workspace --locked --exclude engineering-corpus-py` pass (CI runs them too).
- [ ] A change to ranking keeps Recall@20 and nDCG@10 from falling on `corpus eval` (numbers in the Measurements section).
- [ ] No secret, token, private path, internal host or personal email is added.
- [ ] A new dependency has a reason here and a license compatible with MIT.
- [ ] Served text still follows the license policy: code for P, B, W and C files only, a location for the rest.

## Measurements

<!-- For a ranking or speed change: before and after, and how you measured. -->
