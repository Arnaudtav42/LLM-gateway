## Summary

<!-- What changes and why. -->

## Checklist

- [ ] `uv run --locked pytest -q`, `ruff check .` and `ruff format --check .` pass locally.
- [ ] Tests use synthetic data only: no real keys, no network, no files outside temporary directories.
- [ ] No secrets, databases, storage keys, recordings or logs are included.
- [ ] Security-sensitive paths keep their invariants (fail closed, no paid fallback, bound reservations, no tool execution), and the change has a regression test.
- [ ] Documentation and `CHANGELOG.md` are updated where behaviour changes.
