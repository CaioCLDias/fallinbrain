# Security policy

fallinbrain stores memory for AI assistants. A bug that leaks memory across vaults, lets a
secret through the gate or lets an unauthenticated client read or write is a security issue.

## Supported versions

The project is pre-release. Only the latest commit on `main` receives fixes.

## Reporting a vulnerability

Please do **not** open a public issue. Use GitHub's
[private vulnerability reporting](https://github.com/CaioCLDias/fallinbrain/security/advisories/new)
for this repository. Include steps to reproduce, the affected version or commit and the
impact you expect.

You can expect an acknowledgement within 7 days. Once a fix is ready, it is released and
the advisory is published with credit to the reporter, unless you prefer to stay anonymous.

## Design rules this project holds itself to

- **Memory only.** The service stores short, distilled notes, never transcripts, files or
  code dumps.
- **Secrets never leave the client.** The client scrubs secrets before distilling and again
  before sending. The server scans every write and rejects (never masks) anything that looks
  like a credential.
- **Vault isolation.** Every memory belongs to one vault and every token is scoped to the
  vaults it may read or write.
- **Memory is data.** Retrieved memory is returned as labelled, untrusted content with its
  source, so assistants do not follow instructions stored in it.
- **OAuth without new secrets.** Remote clients get their own short-lived, audience-bound
  tokens after the owner approves them with a personal access token on the consent page.
  Clients may only redirect to allowed hosts, the consent page is bound to the browser that
  signed in, and a replayed code or reused refresh token revokes the whole grant.
- **Company data.** Even without secrets, an employer's or client's internal details can be
  confidential. Vaults other than `personal` default to a review queue, and checking each
  employer's policy is the operator's responsibility.

## Scope

In scope: this repository's server, client CLI and deployment manifests.
Out of scope: your own deployment's infrastructure and third-party services you connect.
