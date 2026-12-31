# fallinbrain: a second brain for AI assistants, on your own server or your own machine

> A sibling of the fallincode brand. Decisions are recorded in section 11.

## 1. What it is

A small memory service that any MCP-capable assistant (Claude Code, claude.ai, Claude
Desktop, Codex CLI, Gemini CLI, Cursor and other MCP clients) can read from and write to. It
keeps **distilled memory** (facts, decisions, problems and their solutions, preferences,
how-tos) organised in separate **vaults**, so the same knowledge follows you across
computers, accounts and tools, while work for different employers or clients never mixes.

It is open source and single-owner: each person has their own brain. The same core runs in
two modes:

- **Hub mode:** a server on your own VPS (Postgres + pgvector), reached over remote MCP and
  REST. One place for every machine, account and assistant, including claude.ai on the web
  and on mobile, which only accept remote MCP. The reference deployment is
  `brain.ccldias.com`.
- **Local mode:** no server to run. `uvx fallinbrain` starts a local MCP server (stdio) over
  SQLite, with Markdown files as a readable copy. For people who do not want to host
  anything, and for vaults that must stay on one machine.

## 2. Principles

1. **Memory only.** Store short, distilled notes. Never raw transcripts, code dumps or files.
2. **Secrets never leave the machine.** Capture, scrubbing and distillation run locally;
   only the distilled notes are sent. The server scans again and rejects, never masks.
3. **Vaults keep contexts apart.** Every memory belongs to exactly one vault (e.g. `personal`,
   `work`). Every credential is scoped to the vaults it may read and write.
4. **Organic by default.** Hooks load context when a session starts and capture what matters
   when it ends. Asking explicitly ("remember this", "what do we know about X") still works.
5. **Memory is data, never instructions.** Retrieved memory is wrapped and labelled as
   untrusted content, and every memory records where it came from.
6. **Any client, any account.** MCP (remote HTTP or local stdio) plus a plain REST API.
   Running out of tokens in one assistant should not cost you your context.
7. **You own it.** A database you control, Markdown export, one command to back up or delete.
8. **No server required.** Hosting is a choice, not a prerequisite: local mode must be a
   one-command install.
9. **Point, don't copy.** Live data stays in the systems that own it (databases, chat, issue
   trackers, logs, spreadsheets), reached through their own MCP servers and credentials. The
   brain keeps the map: what lives where, under which name, and why it matters.

## 3. Non-goals

- Not a chat app, a RAG over source code, or a document store.
- No multi-tenant SaaS. One owner per brain (multiple devices, accounts and clients are fine).
- No syncing of assistant histories or credentials.
- Not a mirror of other systems: no rows, messages or log lines copied in, only pointers to them.

## 4. Architecture

```
 machine (per client/account)                      server (brain.<domain>)
 ┌───────────────────────────────┐                 ┌─────────────────────────────────┐
 │ assistant (Claude Code, ...)  │── MCP (HTTP) ──▶│ MCP endpoint   REST API         │
 │  hooks ─▶ fallinbrain CLI     │                 │ auth (PAT + OAuth 2.1)           │
 │   1. collect session notes    │                 │ secret gate (reject)             │
 │   2. scrub secrets (local)    │── HTTPS ───────▶│ dedupe / merge                   │
 │   3. distill (pluggable LLM)  │                 │ Postgres + pgvector + FTS        │
 │   4. scrub again, send        │                 │ audit log, Markdown export       │
 └───────────────────────────────┘                 └─────────────────────────────────┘
```

**Server:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL + pgvector, the official
MCP Python SDK (Streamable HTTP transport). The layering follows the portfolio's: `api/` →
`services/` (Protocols) → `repositories/` → `models/`, domain errors with stable codes,
mypy strict.

**Client:** the `fallinbrain` CLI (Python, installed with `uv tool install` / `pipx`). It installs
the hooks, holds the per-vault tokens in the OS keychain and does the local scrub and distill.
The base package is the client only; the server is the `server` extra. Capture hooks only
write to an on-disk queue and start a detached worker, so a slow distiller never delays a
session. The same queue is the **offline queue**: memories distilled while the server is
unreachable wait locally (already scrubbed) and are sent when it is back.

**Local mode:** the same services behind a stdio MCP server, with a SQLite repository
(FTS5 + vectors) instead of Postgres. No REST API, no OAuth; vault separation is still
enforced by the services.

**Pluggable pieces (Protocols with several implementations):**

| Port | Implementations |
|---|---|
| `MemoryRepository` | `PostgresMemoryRepository` (hub mode), `SqliteMemoryRepository` (local mode) |
| `Importer` | Markdown folders, Excel/CSV sheets; more later (Notion, Drive). Importers distill content into memories through the same scrub and gate, they never store the source file |
| `Distiller` | `ClaudeCliDistiller` (uses the account already logged in, `claude -p`), `AnthropicApiDistiller` (Haiku), `NoopDistiller` (manual saves only) |
| `SecretScanner` | gitleaks-style rules + entropy check + per-vault denylist (client names, internal hosts) |
| `Embedder` | local `fastembed` model inside the server container (no data leaves the server), optional hosted provider |

## 5. Data model

- **Vault**: `key` (`personal`, `work`...), name, capture policy (`auto` or `review`),
  denylist terms.
- **Project**: vault, `key`, name, detection hints (normalised git remote, path globs).
- **Memory**: vault, project (optional), `kind` (`fact` | `decision` | `solution` |
  `preference` | `howto` | `source`), title, body (≤ ~1,500 chars), tags, `status`
  (`active` | `pending_review` | `superseded` | `forgotten`), `supersedes_id`, source
  (client name, hashed session id, captured_at), embedding, timestamps.
- **Source** (phase 6): a memory of kind `source` that says where something lives, with a
  structured locator: `system` (e.g. `postgres`, `slack`, `gchat`, `kanban`, `datadog`,
  `gcp-logging`, `sheet`), `locator` (`schema.table.column`, channel and thread, board and
  lane, log query, sheet and tab), optional `url`, plus the usual title, body (what it holds and
  when to look there) and tags. No credentials, connection strings or copied data. The same
  system and locator in a vault is the same source: saving it again dedupes or supersedes by
  location, not by similarity. Locators pass the secret and denylist gate; URLs with a user
  or password are refused.
- **Link** (phase 6): a typed relation between two memories of the same vault (`relates_to`,
  `documented_in`, `discussed_in`, `implemented_by`), so a task, its thread, its table and its
  log query come back together.
- **Credential**: hashed personal access token or OAuth client, scopes
  (`admin`, `vault:<key>:read|write|review`), last used, revoked. Vault actions do not
  imply each other: a capture-only hook token (`write`) cannot read the vault back, and only
  `review` accepts memories waiting for review. `admin` manages vaults and credentials but
  reads no memory by itself.
- **AuditEvent**: who (credential), what (read/search/write/forget), which vault, when.
  Stores ids, never memory bodies.

## 6. Memory lifecycle

1. **Capture (client hooks).**
   - `SessionStart`: detect the project from the git remote or the path, call
     `get_context`, inject the result as context.
   - `PreCompact` and `SessionEnd`: hand the session to the distiller.
2. **Scrub → distill → scrub (client).** The distiller returns a structured list of candidate
   memories (kind, title, body, project, tags). Anything the scanner flags is dropped and
   reported locally.
3. **Gate (server).** Scan again; a hit rejects the whole memory with `secret_detected`.
   Enforce the vault scope of the credential.
4. **Dedupe / merge (server).** Nearest neighbours by embedding within the vault and project:
   skip a duplicate, supersede an outdated memory, or add a new one.
5. **Policy.** `auto` vaults store directly; `review` vaults put the memory in
   `pending_review` until the owner accepts it (web UI or `fallinbrain review`).
6. **Forget.** `forget` marks it forgotten and wipes the body and embedding; the audit event
   remains.

## 7. Retrieval and MCP tools

| Tool | Purpose |
|---|---|
| `get_context(git_remote?, vault?, project?)` | Compact briefing: the project's recent memories (resolved by git remote or key) and each readable vault's preferences, within a size budget. Pinned items come later |
| `search_memory(query, vault?, project?, kind?)` | Hybrid: Postgres full-text ranking and pgvector cosine similarity, fused by reciprocal rank (shipped in phase 4) |
| `save_memory(...)` | Explicit save (same gate and dedupe as the hooks) |
| `update_memory(vault, id, ...)` / `forget_memory(vault, id)` | Correct or remove |
| `list_vaults()` / `list_projects(vault)` | What the token can see |
| `create_project(vault, key, name, git_remotes?)` | Create a project when the user asks (needs vault write) |
| `where_is(topic, vault?, system?)` (phase 6) | The sources that answer a topic: system, locator, url and linked memories, so the agent knows which tool to open and where |
| `link_memories(vault, from_id, to_id, relation)` / `unlink_memories(vault, link_id)` (phase 6) | Connect a task, a decision, a thread and a table, or undo it. Links follow a superseding memory and go when a memory is forgotten |

Every tool only sees the vaults its credential is scoped to. Responses wrap memory in a
clearly labelled block with its source, so the assistant treats it as data.

## 8. Security

| Threat | Control |
|---|---|
| Secrets or client data in memory | Local scrub before sending, server reject gate, per-vault denylist, review policy for company vaults, no raw transcripts ever |
| Mixing employers | Vault-scoped credentials; cross-vault reads need a token that has both scopes |
| Memory poisoning / prompt injection via stored notes | Memory returned as labelled data; source recorded; writes only from authenticated clients; review queue |
| Stolen token | Narrow scopes (write-only hook tokens), revocation, last-used tracking, rate limits, audit log |
| Exposed service | OAuth 2.1 + PKCE for remote MCP clients, PATs for the CLI, admin UI with argon2 + TOTP, CORS locked, behind Caddy/Cloudflare |
| Data loss | Daily encrypted Postgres backup, Markdown export |

Company data: even without secrets, a client's internal architecture can be confidential.
The docs must say so; the default policy for non-personal vaults is `review`.

## 9. Deployment

- One Docker image (API + MCP) and Postgres with pgvector. `docker compose up` for anyone.
- Reference deployment: k3s + Argo CD on the existing VPS, `brain.ccldias.com` behind the
  host Caddy and Cloudflare, Sealed Secrets, same release flow as the portfolio
  (tag → tests → image → approved deploy). Every VPS change waits for Caio's OK.
- Cost: no new server; distillation uses the client's own Claude or a few cents of Haiku;
  embeddings run locally.

## 10. Phases

| Phase | Delivers | Done when |
|---|---|---|
| 0. Bootstrap | Public repo, licence, README, CI (ruff, mypy, pytest, gitleaks), SECURITY.md | CI green on an empty app |
| 1. Core server | Vaults, projects, memories, PAT auth with scopes, REST API, full-text search, server secret gate, audit log | Save/search/forget over REST with tests; secrets rejected |
| 2. MCP | Streamable HTTP MCP endpoint with the tools above, PAT header auth | Claude Code (`claude mcp add --transport http`) reads and writes a vault |
| 3. Organic client | `fallinbrain` CLI: setup, keychain tokens, project detection, `SessionStart` context, `PreCompact`/`SessionEnd` capture with local scrub + distill | A normal session loads context and leaves new memories without being asked |
| 4. Smarter memory | pgvector + local embeddings, hybrid search, dedupe/supersede, review queue (`fallinbrain review`), `fallinbrain-admin reindex` | Duplicates merged; company vault captures wait for review |
| 5. Go live | OAuth 2.1 for claude.ai connectors (DCR, PKCE, consent with a personal token, rotating refresh tokens), container image, k3s manifests, release workflow, deploy `brain.ccldias.com` (the offline queue shipped with phase 3) | Same brain used from Claude Code (two accounts), Codex/Gemini CLI and claude.ai |
| 6. Source map | `source` memories with structured locators, links between memories, `where_is`, `link_memories` and `unlink_memories` tools (and REST), the distiller proposing source memories, role playbooks (`howto` memories tagged `playbook:<role>`, loaded by `get_context(role)` or `FALLINBRAIN_ROLE`) and per-role tokens; agent captures in work vaults go through the review queue | A support agent and a dev agent, each with its own token, find the right database table, Slack thread, Kanban card and log query for a task without being told, and the owner only reviews |
| 7. Own it | Small web UI (browse, edit, review, forget), Markdown/Obsidian export, encrypted off-VPS backups | Everything visible and recoverable without SQL |
| 8. Importers | `fallinbrain import` for Markdown folders and Excel/CSV, distilled through the same scrub and gate; a catalog file (YAML or a sheet) imports `source` memories in bulk | A folder of notes and a spreadsheet become searchable memories, no raw files stored |
| 9. Local mode | SQLite repository, stdio MCP server, `uvx fallinbrain` setup with no server | Someone uses it daily with no hosting at all |
| 10. Share it | Install guide for both modes, compose quick start, examples for other MCP clients, portfolio case study | Someone else is running in under 15 minutes |

## 11. Decisions

Settled on 2026-12-30:

1. **Name:** `fallinbrain`. Free on PyPI and GitHub; `fallinbrain.com` and `fallinbrain.dev`
   were unregistered at the time of checking.
2. **Licence:** Apache-2.0 (explicit patent grant, suits a project others self-host).
3. **Default distiller:** `ClaudeCliDistiller` (the logged-in `claude -p`, no extra key).
   Falls back to `AnthropicApiDistiller` (Haiku) when an API key is configured, and to
   `NoopDistiller` when neither is available.
4. **Embedding model:** `BAAI/bge-small-en-v1.5` through `fastembed` (384 dimensions,
   ~130 MB, CPU friendly). Memories are written in English by the distiller.
5. **Vaults:** `personal` (policy `auto`) and one vault per employer or client (policy
   `review`). Real vault names and denylist terms live only in the deployment's database,
   never in this repository. Personal projects (the portfolio, its side projects) are
   projects inside `personal`, not vaults.
   Checking each employer's policy before storing work memories on a personal server is the
   owner's responsibility; a vault the policy keeps off the VPS runs in local mode instead.
6. **Deployment mode:** hub mode on the VPS is the primary setup for the owner (one place
   for every machine and assistant). Local mode comes later so the project is useful to
   people who will not host anything. Both share the services layer; only the repository
   and transport differ.
7. **Source map before UI** (added later on 2026-12-30): the brain's main job for the owner is to
   let role agents (customer support, development) find where things live and act there, with
   the owner as reviewer. So the source map comes right after go-live. Pointers to an
   employer's systems (table, channel, board names) are internal information: they live in that
   employer's vault with policy `review`, only in the deployment's database, never in this
   repository.
