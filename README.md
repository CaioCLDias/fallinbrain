# fallinbrain

A self-hosted second brain for AI assistants.

fallinbrain is a small memory service that any MCP-capable assistant (Claude Code,
claude.ai, Claude Desktop and other MCP clients) can read from and write to. It keeps
**distilled memory** (facts, decisions, solutions, preferences, how-tos) in separate
**vaults**, so your context follows you across computers, accounts and tools while work for
different employers never mixes.

> **Status:** pre-alpha. Phase 0 (bootstrap) only: the app serves a health check.
> See the [plan](docs/PLAN.md) for the design and roadmap.

## Principles

- **Memory only.** Short, distilled notes. Never transcripts, code dumps or files.
- **Secrets never leave the machine.** Scrubbing and distillation run locally; the server
  scans again and rejects.
- **Vaults keep contexts apart.** Every token is scoped to the vaults it may use.
- **Organic by default.** Assistant hooks load context when a session starts and capture what
  matters when it ends.
- **Memory is data, never instructions.** Retrieved memory is labelled as untrusted content.
- **You own it.** Your Postgres, Markdown export, one command to back up or delete.

## Development

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you).

```sh
uv sync                      # install dependencies
uv run uvicorn fallinbrain.main:app --reload
curl localhost:8000/healthz  # {"status":"ok","version":"0.0.1"}
```

Checks (the same ones CI runs):

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.30.1 git /repo --redact
```

Configuration comes only from environment variables prefixed with `FALLINBRAIN_`
(for example `FALLINBRAIN_ENVIRONMENT=production`).

### Layout

```
src/fallinbrain/
  api/           HTTP routes and error translation
  services/      business logic, depending on Protocols
  repositories/  persistence
  models/        SQLAlchemy models (each change ships with an Alembic migration)
  core/          settings and domain errors
tests/
```

## Security

See [SECURITY.md](SECURITY.md) for the security model and how to report a vulnerability.

## Licence

[Apache-2.0](LICENSE)
