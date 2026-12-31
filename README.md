# fallinbrain

A second brain for AI assistants, on your own server or your own machine.

fallinbrain is a small memory service that any MCP-capable assistant (Claude Code,
claude.ai, Claude Desktop, Codex CLI, Gemini CLI and other MCP clients) can read from and
write to. It keeps
**distilled memory** (facts, decisions, solutions, preferences, how-tos) in separate
**vaults**, so your context follows you across computers, accounts and tools while work for
different employers never mixes.

> **Status:** pre-alpha. The server stores vaults, projects and memories behind scoped
> tokens, with a REST API, an MCP endpoint, hybrid search (full-text plus local
> embeddings), duplicate detection, a secret gate and an audit log. The `fallinbrain` client installs Claude Code hooks that load context when a session
> starts and capture new memories when it ends. See the [plan](docs/PLAN.md) for the design
> and roadmap.

The package has two halves: `pip install fallinbrain` (or `uv tool install fallinbrain`) is
the light client for each machine; `fallinbrain[server]` adds the server stack.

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
- **Memory:** a distilled note (`fact`, `decision`, `solution`, `preference`, `howto`,
  `source`) of at most 1,500 characters. Forgetting one wipes its content for good.
- **Source:** a memory that says where something lives in another system: a `system`
  (`postgres`, `slack`, `kanban`, `datadog`, `sheet`...), a `locator` inside it
  (`shop.orders.status`, `#support > thread`, a log query) and an optional `url`. The brain
  keeps the pointer, never the data. **Links** tie memories together (`relates_to`,
  `documented_in`, `discussed_in`, `implemented_by`).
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
things: the URL and an `Authorization: Bearer` header.

### claude.ai and other OAuth clients

The server is also its own OAuth 2.1 authorization server (dynamic client registration, PKCE,
RFC 8707 resource binding), so clients that cannot send a header can connect too. In claude.ai:
**Settings → Connectors → Add custom connector**, URL `https://<server>/mcp`, nothing else.

1. claude.ai registers itself and opens the server's consent page.
2. You paste one of your personal access tokens there. It proves you own the memory and is
   never given to the client.
3. You tick what the client may do (for example `personal: read, write`, but not your work
   vault). Only scopes of the token you pasted are offered, and `admin` never is.
4. The client gets a one-hour access token and a 30-day refresh token, rotated on every use.

The approval is stored as a credential named `OAuth: <client>`: it appears in
`GET /v1/credentials`, and revoking it ends every token issued under it. A replayed code or a
reused refresh token revokes it automatically. Clients may only redirect to the hosts in
`FALLINBRAIN_OAUTH_REDIRECT_HOSTS`, over HTTPS (plain HTTP only for loopback).

| Tool | What it does |
|---|---|
| `get_context` | Briefing for the current work: the project's recent memories (found by git remote or key) and the preferences of every readable vault, within a size budget |
| `search_memory` | Hybrid search (full-text and vector similarity, fused by rank) over active memories, in one vault or all readable ones |
| `save_memory` | Save one distilled note (rejected on secrets or denylisted terms; review vaults keep it pending). Says when the note was already stored or replaces an older one |
| `update_memory` / `forget_memory` | Correct a memory, or wipe it for good |
| `where_is` | Where to look for something: the sources that match the topic or are linked to memories that do, with their links |
| `link_memories` / `unlink_memories` | Tie a task, a decision and its sources together, or undo it |
| `list_vaults` / `list_projects` | What this token can see |
| `create_project` | Create a project from a repository's remote, so its memories link to it |

Memories come back inside a `<fallinbrain-memories>` block labelled as data, never
instructions; stored text cannot close or fake that wrapper.

## Organic memory (Claude Code hooks)

The `fallinbrain` client makes memory automatic: a session starts with what the brain knows
about the project, and leaves new memories behind when it ends, without anyone asking.

```sh
uv tool install fallinbrain                       # on each machine
fallinbrain login --server https://brain.example.com --vault personal   # prompts for the token
fallinbrain install-hooks                         # adds three hooks to ~/.claude/settings.json
fallinbrain status                                # routing, distiller and queue for this folder
fallinbrain upgrade                               # install the release the server runs
```

The client follows its server: once a day, at session start, it reads the server's version
from `/healthz` and, when it is newer than the installed tag, Claude Code shows the user a
notice to run `fallinbrain upgrade`. The command reinstalls the client from the same git
repository at that tag, keeping its extras (`--check` only reports, `--version X.Y.Z` picks
another release). On Windows a program cannot be replaced while it runs, so the upgrade
finishes in a new window that waits until no fallinbrain process is left, and changes nothing
if one is still running. `fallinbrain --version` prints the installed release.

What the hooks do:

1. **SessionStart** finds the project from the git remote and injects its briefing (the same
   one `get_context` returns) as context.
2. **PreCompact / SessionEnd** read only the new part of the transcript, keep what the user
   and the assistant wrote (tool inputs and results are left out), **mask secrets and
   denylisted terms locally**, and put the text in an on-disk queue. A detached worker then
   distills it into a few memories, drops any that still trip the scrub, and sends them.
   While the server is unreachable, memories wait in the queue and go out on the next run.
3. Hooks never block or break a session: errors go to the client log, never to the
   assistant. The log records counts and error codes, never memory text.

The distiller is the logged-in `claude -p` (Haiku) by default. With
`pip install fallinbrain[anthropic]` and `distiller = "anthropic"`, it calls Claude Haiku
through the API instead; authenticate with
`ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart`.
`distiller = "none"` turns capture off and keeps explicit saves only.

Tokens live in the OS keychain. The rest is in `config.toml` (`fallinbrain status` prints
its path), which you may edit to route folders to vaults:

```toml
server = "https://brain.example.com"
default_vault = "personal"
vaults = ["personal", "work"]
distiller = "auto"             # auto | claude-cli | anthropic | none
denylist = ["internal-host"]    # masked locally before distilling

[[routes]]                      # first match wins
vault = "work"
remote = "github.com/acme/*"    # glob over the normalised git remote

[[routes]]
path = "~/scratch"
capture = false                 # load context here, never capture
```

Memories link to a project through the repository's git remote, so create the project
once per repository (otherwise its memories apply to the whole vault):

```sh
fallinbrain project add          # in the repository: key and name from its remote, vault from routing
fallinbrain project list
```

### Importing past sessions

`fallinbrain import` sends sessions recorded before the hooks existed through the same path
as a live capture (routing, local masking, distilling). It is a dry run unless `--send`:

```sh
fallinbrain import                            # list every session, the vault it routes to, or why it is skipped
fallinbrain import --send --filter "*api*" --limit 1   # pilot: one session, then distill and send
fallinbrain import --send                     # the rest; sessions already captured only send new lines
fallinbrain import --projects ~/.claude-work/projects  # another Claude profile (default honours CLAUDE_CONFIG_DIR)
```

Sessions whose folder no longer exists are skipped: without it the git remote is unknown
and routing could choose the wrong vault. Review vaults keep the results pending until
`fallinbrain review`.

`FALLINBRAIN_ROLE=<role>` in an agent's environment makes SessionStart load that role's
playbook first (see the source map section).

A capture-only token (`vault:<key>:write`) is enough for the hooks to save; loading context
needs `read` too. Company vaults should keep the `review` policy, so captured notes wait for
approval before any session sees them.

## Source map: where things live

Agents should not have to rediscover where the data is. A source memory records the place
once; every later session, assistant or agent finds it with `where_is` and opens that system
with its own tools (a database MCP, Slack, the task board, the log viewer).

```sh
curl -X POST localhost:8000/v1/vaults/personal/memories -H "Authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' -d '{
    "kind": "source", "title": "Order states live in the orders table",
    "body": "Column status holds the order state; payment failures set it to failed.",
    "location": {"system": "postgres", "locator": "shop.orders.status"},
    "source": {"client": "curl"}}'
curl "localhost:8000/v1/where?topic=payment%20failed" -H "Authorization: Bearer $TOKEN"
```

- Saving the same `system` and `locator` again in a vault updates that source (duplicate or
  supersede) instead of adding another. Links move to the newer version and disappear when a
  memory is forgotten.
- Locators and URLs pass the same secret and denylist gate as everything else; a URL with a
  user or password in it is refused.
- `where_is` returns sources that match the topic, plus sources linked to matching memories
  (a task `discussed_in` a Slack thread, `documented_in` a table).
- The hooks' distiller proposes source memories when a session finds where something lives.
- REST: `GET /v1/where`, `POST|GET /v1/vaults/{vault}/memories/{id}/links`,
  `DELETE /v1/vaults/{vault}/links/{link_id}`, and `system` / `tag` filters on search.

**Agents by role.** Give each agent its own token, scoped to the vaults its job needs, and a
playbook: `howto` memories tagged `playbook:<role>` (for example `playbook:support`). An
agent that passes `role` to `get_context` (or runs the hooks with `FALLINBRAIN_ROLE=support`)
starts with its playbook. What agents save in company vaults waits in the review queue for
the owner.

Pointers to an employer's systems (table, channel or board names) are internal information:
keep them in that employer's vault, with the `review` policy.

## Search, duplicates and review

The server embeds every memory locally with `BAAI/bge-small-en-v1.5` (fastembed, CPU, no
memory text leaves the process; the model downloads once, about 70 MB). Search fuses
Postgres full-text ranking with vector similarity, so a query finds notes that share its
meaning, not only its words.

On save, the closest memory of the same project decides what happens:

| Outcome | When | Result |
|---|---|---|
| `duplicate` | similarity ≥ `FALLINBRAIN_DEDUPE_DUPLICATE` and the new note adds no new word | nothing stored; REST answers `200` with the existing memory |
| `superseded` | similarity ≥ `FALLINBRAIN_DEDUPE_SUPERSEDE`, same kind | new memory stored with `supersedes`; the old one becomes `superseded` (in review vaults, when the new one is accepted) |
| (sources) | same `system` and `locator` in the vault, instead of similarity | as above: `duplicate` if nothing new, else `superseded` |
| `created` | otherwise | new memory |

Similarity alone cannot separate a copy from an update ("targets Python 3.11" and "3.12"
score 0.975), which is why a duplicate must add no new word. Superseded memories stay
searchable with `status=superseded`.

Review memories that wait in a `review` vault (needs `read`, `write` and `review` scopes):

```sh
fallinbrain login --vault work      # once, with a token holding those scopes
fallinbrain review --vault work     # [a]ccept, [f]orget, [s]kip or [q]uit each one
fallinbrain review --vault work --list
```

Memories saved before embeddings were on (or with `FALLINBRAIN_EMBEDDINGS=none`) get their
vectors with `fallinbrain-admin reindex`.

Configuration comes only from environment variables prefixed with `FALLINBRAIN_`:

| Variable | Default | Meaning |
|---|---|---|
| `FALLINBRAIN_DATABASE_URL` | local Postgres | SQLAlchemy URL (`postgresql+psycopg://...`) |
| `FALLINBRAIN_PUBLIC_URL` | `http://localhost:8000` | Where clients reach the server; sets the MCP allowed host and OAuth metadata |
| `FALLINBRAIN_ENVIRONMENT` | `development` | `production` hides the API docs |
| `FALLINBRAIN_LOG_LEVEL` | `INFO` | Log level |
| `FALLINBRAIN_EMBEDDINGS` | `fastembed` | `none` turns off vector search and duplicate detection |
| `FALLINBRAIN_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | fastembed model (must produce 384 dimensions) |
| `FALLINBRAIN_EMBEDDING_CACHE_DIR` | temp folder | Where the model files are kept; set it to a volume in containers |
| `FALLINBRAIN_DEDUPE_DUPLICATE` | `0.95` | Duplicate threshold (cosine similarity) |
| `FALLINBRAIN_DEDUPE_SUPERSEDE` | `0.82` | Supersede threshold (cosine similarity) |
| `FALLINBRAIN_OAUTH_REDIRECT_HOSTS` | `claude.ai,claude.com,localhost,127.0.0.1` | Hosts OAuth clients may redirect to |
| `FALLINBRAIN_VERSION` | package version | Release reported by `/healthz` and `/readyz` (the image sets it) |

## Running it in production

One container image runs the REST API, the MCP endpoint and OAuth; it needs PostgreSQL with
pgvector and no internet access (the embedding model is inside the image).

```sh
docker build -t fallinbrain .
docker run --rm -e FALLINBRAIN_DATABASE_URL=... fallinbrain fallinbrain-admin migrate
docker run -p 8000:8000 -e FALLINBRAIN_DATABASE_URL=... \
  -e FALLINBRAIN_PUBLIC_URL=https://brain.example.com fallinbrain
```

The container runs as a non-root user and works with a read-only root filesystem (mount a
writable `/tmp`). Put it behind TLS: OAuth requires an HTTPS public URL. `/healthz` is
liveness, `/readyz` also checks the database. Run `fallinbrain-admin prune` daily to delete
expired OAuth tokens.

`deploy/` holds the reference deployment (k3s + Argo CD behind Caddy and Cloudflare, sealed
secrets, daily backups) and [docs/runbook.md](docs/runbook.md) the steps to go live and operate it.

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
  domain/        plain types: vaults, memories, locations, links, scopes
  core/          settings, database, tokens, domain errors
  embeddings/    local embedding adapter (fastembed)
  admin_cli.py   fallinbrain-admin: migrate, create-vault, issue-token, reindex, prune
  client/        the fallinbrain CLI: hooks, scrub, distillers, send queue (no server imports)
deploy/          reference deployment: k8s manifests, Argo CD, Caddy, secret sealing
tests/
  unit/  api/    fast tests over in-memory fakes
  client/        client tests, against the in-process API
  integration/   real PostgreSQL, real migrations
```

## Security

See [SECURITY.md](SECURITY.md) for the security model and how to report a vulnerability.

## Licence

[Apache-2.0](LICENSE)
