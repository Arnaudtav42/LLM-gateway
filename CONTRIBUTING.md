# Contributing

Thank you for considering a contribution. This project is maintained on a best-effort basis; small, focused changes are the easiest to review.

## Prerequisites

- Git, [uv](https://docs.astral.sh/uv/) (CI uses uv 0.9.26) and Python 3.12. uv can install Python for you.
- Optional: Docker with Compose, for the container validation.

You do **not** need a provider account, a provider API key or any private service. The whole test suite is offline.

## Set up and check

The repository is [github.com/Arnaudtav42/LLM-gateway](https://github.com/Arnaudtav42/LLM-gateway). Fork it, or clone it directly:

```sh
git clone https://github.com/Arnaudtav42/LLM-gateway.git zerocost-gateway
cd zerocost-gateway
uv sync --locked --all-groups          # exact locked dependencies, including dev and examples
uv run --locked pytest -q              # full offline suite
uv run --locked ruff check .
uv run --locked ruff format --check .
uv lock --check                        # uv.lock matches pyproject.toml
docker compose config --quiet          # optional
sh scripts/validate_docker.sh          # optional: builds the image, runs offline synthetic checks
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the same commands. A pull request must pass all of them.

If you change dependencies, edit `pyproject.toml`, run `uv lock`, and commit both files.

## Tests use synthetic data only

- The suite blocks sockets and DNS. Provider calls go through fake providers or `httpx.MockTransport`.
- Use synthetic keys (for example `python -m zerocost_gateway.storage.keygen` output inside a test), temporary directories and temporary SQLite databases. The fixtures in `tests/conftest.py` show the patterns.
- Never add a test or example that needs a real key, contacts a real provider or reads files outside its temporary directory.
- Tests must not depend on the process umask or on files outside their temporary directories.

## Security-sensitive changes

Some code paths enforce cost and security: `security/`, `quotas/`, `routing/`, `providers/`, `storage/`, `audit/` and `core/service.py`. Changes there need:

- a regression test that fails without the change;
- no weakening of an existing check or assertion just to make a test pass;
- preserved invariants: fail closed, no paid fallback, a bound reservation for every provider attempt, no fallback after an ambiguous failure or streamed output, and the gateway never executes tools.

See [AGENTS.md](AGENTS.md) and [docs/SECURITY.md](docs/SECURITY.md) for the full list. Live provider tests are run only by the repository owner ([docs/LIVE_VALIDATION.md](docs/LIVE_VALIDATION.md)); never include live results you did not observe.

## Never commit secrets

- Settings come from `ZEROCOST_*` environment variables. Keep real values in ignored files (`.env.*`, `config/*.local.yaml`) or a secret manager, never in tracked files.
- Only `.env.example` and `config/*.example.yaml` are tracked; keep them illustrative and disabled.
- Databases (`*.sqlite3`), storage keys, recordings, audit exports and logs must not be committed. `.gitignore` covers the default locations; check `git status` before every commit.
- If a secret is committed by mistake, revoke it at the provider first; removing it from Git history is not enough.

## Reporting bugs

Open an issue with the gateway version (`GET /version`), the execution mode, the exact steps, and the expected and actual behaviour. Remove keys, prompts you consider private, and account identifiers from logs before you paste them.

Do **not** report security vulnerabilities in a public issue: see [docs/SECURITY.md](docs/SECURITY.md#reporting-a-vulnerability).

## Updating pinned CI actions and base images

- **GitHub Actions** are pinned by full commit SHA, with the release tag in a comment. To update one, resolve the new tag's commit from the action's repository (dereference annotated tags), update both the SHA and the comment, and validate with [actionlint](https://github.com/rhysd/actionlint).
- **Docker base images:** follow [docs/OPERATIONS.md](docs/OPERATIONS.md#6-updating-container-base-images).

## Licence

By contributing, you agree that your contribution is licensed under the [Apache License, Version 2.0](LICENSE).
