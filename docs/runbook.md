# Runbook

Operations for the reference deployment, `https://brain.ccldias.com`: single-node k3s on the
VPS, behind the host's Caddy, with Cloudflare in front. It shares the cluster, Traefik, Sealed
Secrets and Argo CD with the portfolio (their setup lives in the portfolio's runbook).

```
assistant → Cloudflare (DNS, proxy, WAF) → Caddy :443 (Origin CA cert, Cloudflare IPs only,
            Authenticated Origin Pulls) → Traefik 127.0.0.1:8081 → k3s namespace fallinbrain:
            api (REST + MCP + OAuth) → postgres (pgvector)
GitHub tag vX.Y.Z → Actions: tests → image + Trivy → approval → commit tag to deploy/k8s/overlays/prod
                  → Argo CD syncs (migration job, api, smoke test) → version check → rollback if it fails
```

Never touched by this project: Ollama (`127.0.0.1:11434`), the `ia-hml.ccldias.com` block in
`/etc/caddy/Caddyfile`, and anything in the portfolio's namespaces.

| What | Where |
| --- | --- |
| Manifests | `deploy/k8s/base`, `deploy/k8s/overlays/prod` (kustomize) |
| Argo CD project and app | `deploy/argocd/` |
| Caddy site | `deploy/caddy/brain.ccldias.com.caddy` → `/etc/caddy/sites/` |
| Secrets | `deploy/scripts/seal-secrets.sh` → `deploy/k8s/overlays/prod/sealed-secrets/` |
| Backups | `/opt/backups/fallinbrain` on the VPS, daily at 04:45 (São Paulo), 14 days kept |

## Go live (once)

Every step on the VPS, in Cloudflare or in GitHub settings is done by the owner, or with the
owner's explicit OK.

### 1. Cloudflare

1. DNS: `brain` → the VPS address, **Proxied**.
2. SSL/TLS → Origin Server → **Create certificate** for `brain.ccldias.com` only (no wildcard:
   it would replace `ia-hml`'s certificate in Caddy). Keep the key for step 2.4 only.
3. Security → Security rules → Create rule → Rate limiting rules. The free plan's form has no
   Hostname field: use **Edit expression** with `(http.host eq "brain.ccldias.com")` and do not
   switch back to the builder (it discards the expression). 120 requests per 10 seconds per IP
   → block for 10 seconds. The free plan has a single rate limiting rule.
4. Do **not** put Cloudflare Access in front of `/mcp`, `/token`, `/register`, `/revoke` or
   `/.well-known/*`: claude.ai's servers call them. `/oauth/consent` may be behind Access
   (owner's e-mail) as an extra lock.

### 2. VPS

1. Backups folder: `sudo install -d -o 10010 -g 10010 -m 700 /opt/backups/fallinbrain`.
   The backup job runs as uid 10010; check first that no host user or group has it
   (`getent passwd 10010; getent group 10010` print nothing). Not 999: the pgvector image's
   postgres uid can belong to another service on the host (on this VPS, Ollama).
2. Secrets: `bash deploy/scripts/seal-secrets.sh /tmp/sealed-brain`, copy the two files into
   `deploy/k8s/overlays/prod/sealed-secrets/`, uncomment them in its `kustomization.yaml`,
   commit. Sealed files are safe in git.
3. GitHub (owner): Settings → Environments → **production**, required reviewer, deployment
   tags `v*`, variable `SITE_URL` = `https://brain.ccldias.com`.
4. Caddy: certificate and key from 1.2 to `/etc/caddy/certs/brain-origin.pem` / `.key`
   (`root:caddy`, `640`); copy `deploy/caddy/brain.ccldias.com.caddy` to `/etc/caddy/sites/`;
   validate as the caddy user
   (`sudo -u caddy HOME=/var/lib/caddy caddy validate --config /etc/caddy/Caddyfile`) and only if
   it passes `sudo systemctl reload caddy`. Then check `ia-hml` still serves its own
   certificate (`openssl s_client -servername ia-hml.ccldias.com -connect 127.0.0.1:443`).

### 3. First release

1. Tag on `main`: `git tag v0.1.0 && git push origin v0.1.0`. Approve the `production`
   deployment in Actions when asked. The first run fails the version check (Argo CD does not
   know the app yet); that is expected.
2. After the first release, make the package public (GitHub → Packages → `fallinbrain` →
   Package settings → Public), so the cluster pulls it without credentials.
3. Register the app with Argo CD: `kubectl apply -f deploy/argocd/`. It syncs the overlay:
   postgres, the migration job, the API and the smoke test.
4. Bootstrap the data (once). Real vault names and denylist terms are typed here, never
   committed:

   ```bash
   kubectl -n fallinbrain exec deploy/api -- fallinbrain-admin create-vault personal Personal --policy auto
   kubectl -n fallinbrain exec deploy/api -- fallinbrain-admin create-vault <employer> "<Name>" --policy review --deny <term>
   kubectl -n fallinbrain exec deploy/api -- fallinbrain-admin issue-token owner --scope admin \
     --scope vault:personal:read --scope vault:personal:write --scope vault:personal:review
   ```

   Store the token in a password manager. Issue narrower tokens per machine and per vault.
5. Check: `curl https://brain.ccldias.com/readyz` reports the version.

### 4. Connect the assistants

- **Claude Code** (each account and machine): `fallinbrain login --server https://brain.ccldias.com --vault personal`
  (one token per machine may serve several vaults: log in once per vault). For the MCP tools,
  `claude mcp add --transport http --scope user fallinbrain https://brain.ccldias.com/mcp`, then
  `/mcp` in Claude Code to authenticate (OAuth; tick only that profile's vaults). With several
  Claude profiles, repeat it with each profile's `CLAUDE_CONFIG_DIR`.
- **Past sessions and projects:** `fallinbrain project add` in each repository, then
  `fallinbrain import` (dry run), a one-session pilot with `--send --limit 1`, review, and
  `fallinbrain import --send` (`--projects <dir>/projects` for another profile). Finish with
  `fallinbrain install-hooks` (`--settings <dir>/settings.json` per profile).
- **claude.ai** (web, desktop, mobile): Settings → Connectors → Add custom connector →
  `https://brain.ccldias.com/mcp`. Paste a personal token on the consent page and tick the vaults.
- **Codex CLI, Gemini CLI, others:** the MCP URL with an `Authorization: Bearer` header.

## Deploy

1. Merge to `main` with CI green.
2. `git tag vX.Y.Z && git push origin vX.Y.Z`, then approve the `production` deployment.
3. The workflow commits the tag to the overlay; Argo CD runs the migration, rolls the API and
   runs the smoke test. The workflow waits until `/readyz` reports the version, and commits
   the previous tag back if it does not within 15 minutes.
4. Clients: run `fallinbrain upgrade` on each machine. Claude Code shows a notice at session
   start within a day of the release.

## Rollback

- Actions → Rollback → Run workflow with the earlier version (approval and version check as
  usual).
- Migrations are not reversed. If a release changed the schema in a way the older version
  cannot use, restore the backup taken before the release.

## Restore a backup

```bash
kubectl -n fallinbrain scale deploy/api --replicas=0
kubectl -n fallinbrain exec -i statefulset/postgres -- \
  pg_restore -U fallinbrain -d fallinbrain --clean --if-exists < /opt/backups/fallinbrain/<file>.dump
kubectl -n fallinbrain scale deploy/api --replicas=1
```

## Revoke access

- One client (for example a claude.ai connector): `GET /v1/credentials` with the admin token,
  find `OAuth: <client>`, `DELETE /v1/credentials/<id>`. Its tokens stop working at once.
- A personal token: the same call with its id. Hooks on that machine stop until a new login.

## Rotate the database password

Run `seal-secrets.sh` again, commit both sealed files, then change the password inside
postgres to the new value (`ALTER USER fallinbrain PASSWORD '...'`) before Argo CD restarts the
API. Back up first.
