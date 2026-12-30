# fallinbrain

A second brain for AI assistants, on your own server or your own machine.

fallinbrain is a small memory service that any MCP-capable assistant (Claude Code,
claude.ai, Claude Desktop, Codex CLI, Gemini CLI and other MCP clients) can read from and
write to. It keeps
**distilled memory** (facts, decisions, solutions, preferences, how-tos) in separate
**vaults**, so your context follows you across computers, accounts and tools while work for
different employers never mixes.

> **Status:** pre-alpha. The server stores vaults, projects and memories behind scoped
> tokens, with a REST API, an MCP endpoint, full-text search, a secret gate and an audit
> log. The organic client (hooks that load and capture context on their own) comes next.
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

## Concepts

- **Vault:** a separate context (`personal`, one per employer...). Policy `auto` stores
  memories directly; `review` holds them until someone with the `review` scope accepts them.
  A vault can carry denylisted terms (client names, internal hosts) that reject a write.
- **Project:** a group of memories inside a vault, matched by its normalised git remotes.
- **Memory:** a distilled note (`fact`, `decision`, `solution`, `preference`, `howto`) of at
  most 1,500 characters. Forgetting one wipes its content for good.
- **Token:** a personal access token (`fb_...`) with scopes: `admin` (manage vaults and
  tokens) and `vault:<key>:read`, `vault:<key>:write`, `vault:<key>:review`. Scopes do not
  imply each other, so a hook can hold a write-only token that cannot read the vault back.

Every write is scanned for credentials and rejected (never masked) on a hit. Every read,
search and write lands in an audit trail that stores ids only.

## Quick start (development)

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.12) and Docker.

```sh
uv sync
docker compose up -d --wait          # Postgres on 127.0.0.1:5433 (+ a *_test database)
export FALLINBRAIN_DATABASE_URL=postgresql+psycopg://fallinbrain:fallinbrain@localhost:5433/fallinbrain

uv run fallinbrain-admin migrate
uv run fallinbrain-admin create-vault personal "Personal" --policy auto
uv run fallinbrain-admin issue-token "laptop" \
  --scope vault:personal:read --scope vault:personal:write
uv run uvicorn fallinbrain.main:app --reload
```

```sh
TOKEN=fb_...   # printed once by issue-token
curl -X POST localhost:8000/v1/vaults/personal/memories \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind":"decision","title":"Search","body":"Full-text first, vectors later.",
       "source":{"client":"curl"}}'
curl "localhost:8000/v1/vaults/personal/memories?q=vectors" -H "Authorization: Bearer $TOKEN"
```

The interactive API docs are at `/docs` outside production.

## Connecting an assistant (MCP)

The MCP endpoint is `<server>/mcp` (Streamable HTTP, stateless). It takes the same
`fb_...` tokens as the REST API, so a token only reaches the vaults in its scopes.

```sh
# Claude Code
claude mcp add --transport http fallinbrain http://localhost:8000/mcp \
  --header "Authorization: Bearer $TOKEN"
```

Other clients that speak Streamable HTTP (Codex CLI, Gemini CLI, Cursor...) need the same two
things: the URL and an `Authorization: Bearer` header. claude.ai connectors need OAuth,
which arrives with the go-live phase.

| Tool | What it does |
|---|---|
| `get_context` | Briefing for the current work: the project's recent memories (found by git remote or key) and the preferences of every readable vault, within a size budget |
| `search_memory` | Full-text search over active memories, in one vault or all readable ones |
| `save_memory` | Save one distilled note (rejected on secrets or denylisted terms; review vaults keep it pending) |
| `update_memory` / `forget_memory` | Correct a memory, or wipe it for good |
| `list_vaults` / `list_projects` | What this token can see |

Memories come back inside a `<fallinbrain-memories>` block labelled as data, never
instructions; stored text cannot close or fake that wrapper.

Configuration comes only from environment variables prefixed with `FALLINBRAIN_`:

| Variable | Default | Meaning |
|---|---|---|
| `FALLINBRAIN_DATABASE_URL` | local Postgres | SQLAlchemy URL (`postgresql+psycopg://...`) |
| `FALLINBRAIN_PUBLIC_URL` | `http://localhost:8000` | Where clients reach the server; sets the MCP allowed host and OAuth metadata |
| `FALLINBRAIN_ENVIRONMENT` | `development` | `production` hides the API docs |
| `FALLINBRAIN_LOG_LEVEL` | `INFO` | Log level |

## Checks

The same ones CI runs:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
RUN_DB_TESTS=1 \
FALLINBRAIN_DATABASE_URL=postgresql+psycopg://fallinbrain:fallinbrain@localhost:5433/fallinbrain_test \
uv run pytest                        # without RUN_DB_TESTS the Postgres tests are skipped
docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.30.1 git /repo --redact
```

### Layout

```
src/fallinbrain/
  api/           HTTP routes, schemas, dependency wiring, error translation
  mcp_server/    MCP tools and rendering, over the same services as the REST API
  services/      business logic, depending on Protocols (ports.py)
  repositories/  SQLAlchemy implementations of the ports
  models/        SQLAlchemy models
  migrations/    Alembic migrations (every model change ships with one)
  domain/        plain types: vaults, memories, scopes
  core/          settings, database, tokens, domain errors
  admin_cli.py   fallinbrain-admin: migrate, create-vault, issue-token
tests/
  unit/  api/    fast tests over in-memory fakes
  integration/   real PostgreSQL, real migrations
```

## Security

See [SECURITY.md](SECURITY.md) for the security model and how to report a vulnerability.

## Licence

[Apache-2.0](LICENSE)
