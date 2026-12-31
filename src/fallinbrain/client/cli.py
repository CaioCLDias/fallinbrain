"""fallinbrain: log in to a server, install the assistant hooks, and run them."""

import argparse
import dataclasses
import getpass
import json
import logging
import logging.handlers
import re
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fallinbrain.client import hooks, importer, install, updates
from fallinbrain.client.api import BrainClient, RejectedError, ServerUnavailableError
from fallinbrain.client.config import (
    ClientConfig,
    ConfigError,
    Paths,
    default_paths,
    load_config,
    save_config,
)
from fallinbrain.client.distill import HOOKS_ENV, DistillError, choose_distiller
from fallinbrain.client.queue import QueueWorker, pending_jobs
from fallinbrain.client.routing import detect_git_remote, resolve
from fallinbrain.client.tokens import KeyringTokenStore, TokenStore
from fallinbrain.domain.memory import normalise_git_remote

log = logging.getLogger("fallinbrain.client")
LOG_BYTES = 1_000_000
FOLDER_WIDTH = 40


@dataclasses.dataclass
class App:
    paths: Paths
    tokens: TokenStore
    client_factory: Callable[..., BrainClient] = BrainClient
    out: Callable[[str], None] = print
    ask: Callable[[str], str] = input
    installed: Callable[[], updates.Installed | None] = updates.installed
    server_version: Callable[[str], str | None] = updates.fetch_server_version
    upgrader: Callable[[list[str]], updates.Outcome] = updates.run_upgrade

    def config(self) -> ClientConfig:
        return load_config(self.paths)


def _configure_logging(paths: Paths) -> None:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        paths.log_file, maxBytes=LOG_BYTES, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("fallinbrain")
    root.handlers = [handler]
    root.setLevel(logging.INFO)


def _read_token(args: argparse.Namespace) -> str:
    if args.token_stdin:
        return sys.stdin.readline().strip()
    return getpass.getpass("Token (fb_...): ").strip()


def cmd_login(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    server = (args.server or config.server or "").rstrip("/")
    if not server:
        app.out("Pass --server the first time you log in.")
        return 2
    token = _read_token(args)
    try:
        with app.client_factory(server, token) as client:
            visible = {vault["key"] for vault in client.list_vaults()}
    except (RejectedError, ServerUnavailableError) as error:
        app.out(f"Login failed: {error}")
        return 1
    if args.vault not in visible:
        app.out(f"This token cannot reach vault '{args.vault}'.")
        return 1
    app.tokens.set(server, args.vault, token)
    vaults = config.vaults if args.vault in config.vaults else (*config.vaults, args.vault)
    default = args.vault if args.default or not config.default_vault else config.default_vault
    save_config(
        app.paths,
        dataclasses.replace(config, server=server, vaults=vaults, default_vault=default),
    )
    app.out(f"Token for vault '{args.vault}' stored in the OS keychain.")
    return 0


def cmd_logout(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    app.tokens.delete(config.require_server(), args.vault)
    vaults = tuple(vault for vault in config.vaults if vault != args.vault)
    default = None if config.default_vault == args.vault else config.default_vault
    save_config(app.paths, dataclasses.replace(config, vaults=vaults, default_vault=default))
    app.out(f"Token for vault '{args.vault}' removed.")
    return 0


def cmd_status(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    app.out(f"config: {app.paths.config_file}")
    app.out(f"server: {config.server or '(not set)'}")
    app.out(f"client: {_client_line(app, config.server)}")
    for vault in config.vaults:
        has_token = bool(config.server and app.tokens.get(config.server, vault))
        mark = " (default)" if vault == config.default_vault else ""
        app.out(f"vault {vault}{mark}: token {'stored' if has_token else 'missing'}")
    cwd = Path(args.cwd).resolve()
    remote = detect_git_remote(cwd)
    try:
        target = resolve(config, cwd, remote)
        capture = "on" if target.capture else "off"
        app.out(f"here: vault {target.vault}, capture {capture}, remote {remote or '(none)'}")
    except ConfigError as error:
        app.out(f"here: {error}")
    try:
        app.out(f"distiller: {choose_distiller(config.distiller).name}")
    except DistillError as error:
        app.out(f"distiller: {error}")
    jobs = pending_jobs(app.paths)
    sends = sum(1 for job in jobs if job.stage == "send")
    app.out(f"queue: {len(jobs) - sends} to distill, {sends} to send")
    return 0


def _client_line(app: App, server: str | None) -> str:
    record = app.installed()
    if record is None:
        return "development checkout"
    latest = updates.latest_version(app.paths, server, app.server_version) if server else None
    target = updates.newer(record, latest)
    if target is None:
        return record.label
    return f"{record.label} ({updates.tag(target)} available: run fallinbrain upgrade)"


def cmd_upgrade(app: App, args: argparse.Namespace) -> int:
    record = app.installed()
    if record is None:
        app.out("This fallinbrain was not installed from a git tag with uv (a development")
        app.out("checkout?). Upgrade it the way it was installed.")
        return 1
    latest = args.version or app.server_version(app.config().require_server())
    target = updates.parse_version(latest)
    if target is None:
        app.out("Could not read the server's version. Pass --version X.Y.Z.")
        return 1
    current = record.version
    if current == target:
        app.out(f"Up to date: {record.label}.")
        return 0
    if current and target < current and not args.version:
        app.out(f"The server runs {updates.tag(target)}, older than this client ({record.label}).")
        return 0
    command = updates.install_command(record, target, updates.installed_extras())
    if args.check:
        app.out(f"{updates.tag(target)} is available (installed: {record.label}).")
        app.out("Run: fallinbrain upgrade")
        return 0
    shown = updates.display(command)
    app.out(f"Upgrading {record.label} -> {updates.tag(target)}: {shown}")
    code, message = {
        updates.Outcome.DONE: (0, f"Upgraded to {updates.tag(target)}. New sessions use it."),
        updates.Outcome.STARTED: (0, "A new window finishes once fallinbrain exits; see it."),
        updates.Outcome.FAILED: (1, f"The upgrade failed. Run it yourself: {shown}"),
    }[app.upgrader(command)]
    app.out(message)
    return code


def cmd_context(app: App, args: argparse.Namespace) -> int:
    deps = hooks.HookDeps(app.config(), app.paths, app.tokens, app.client_factory, lambda: None)
    output = hooks.session_start({"cwd": str(Path(args.cwd).resolve())}, deps)
    app.out(output["hookSpecificOutput"]["additionalContext"] if output else "No memories.")
    return 0


def _work_queue(app: App, quiet: bool) -> None:
    config = app.config()
    worker = QueueWorker(
        config, app.paths, app.tokens, choose_distiller(config.distiller), app.client_factory
    )
    stats = worker.run()
    log.info(
        "flush: distilled %s, sent %s, duplicates %s, rejected %s, dropped %s, waiting %s",
        stats.distilled,
        stats.sent,
        stats.duplicates,
        stats.rejected,
        stats.dropped,
        stats.waiting,
    )
    if not quiet:
        reasons = f" ({', '.join(sorted(set(stats.rejections)))})" if stats.rejections else ""
        app.out(
            f"distilled {stats.distilled}, sent {stats.sent}, duplicates {stats.duplicates},"
            f" rejected {stats.rejected}{reasons},"
            f" dropped {stats.dropped}, waiting {stats.waiting}"
        )


def cmd_flush(app: App, args: argparse.Namespace) -> int:
    _work_queue(app, args.quiet)
    return 0


def _client_for(app: App, vault: str) -> BrainClient | None:
    server = app.config().require_server()
    token = app.tokens.get(server, vault)
    if token is None:
        app.out(f"No token for vault '{vault}'. Run `fallinbrain login --vault {vault}` first.")
        return None
    return app.client_factory(server, token)


def _vault_here(app: App, args: argparse.Namespace, cwd: Path, remote: str | None) -> str:
    return str(args.vault) if args.vault else resolve(app.config(), cwd, remote).vault


def project_key(remote: str) -> str:
    """A project key from a remote's repository name: lowercase letters, digits, hyphens."""
    name = normalise_git_remote(remote).rsplit("/", 1)[-1]
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:63]


def cmd_project_add(app: App, args: argparse.Namespace) -> int:
    """Create the project for the repository here, identified by its git remote."""
    cwd = Path(args.cwd).resolve()
    remote = detect_git_remote(cwd)
    if remote is None and not args.key:
        app.out("No git remote here: pass --key (and --name) to create a project without one.")
        return 1
    key = args.key or project_key(str(remote))
    name = args.name or (normalise_git_remote(remote).rsplit("/", 1)[-1] if remote else key)
    vault = _vault_here(app, args, cwd, remote)
    client = _client_for(app, vault)
    if client is None:
        return 1
    with client:
        project = client.create_project(vault, key, name, [remote] if remote else [])
    remotes = ", ".join(project["git_remotes"]) or "no remote"
    app.out(f"Project '{project['key']}' created in vault '{vault}' ({remotes}).")
    return 0


def cmd_project_list(app: App, args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve()
    vault = _vault_here(app, args, cwd, detect_git_remote(cwd))
    client = _client_for(app, vault)
    if client is None:
        return 1
    with client:
        projects = client.list_projects(vault)
    app.out(f"{len(projects)} project(s) in vault '{vault}'.")
    for project in projects:
        remotes = ", ".join(project["git_remotes"])
        app.out(f"- {project['key']} ({project['name']})" + (f": {remotes}" if remotes else ""))
    return 0


def _plan_line(plan: importer.SessionPlan) -> str:
    vault = plan.target.vault if plan.target else "?"
    where = f"skip: {plan.skip}" if plan.skip else f"vault {vault}"
    seen = "  (seen before: only new lines)" if plan.seen and not plan.skip else ""
    name = plan.project_dir
    folder = name if len(name) <= FOLDER_WIDTH else "..." + name[3 - FOLDER_WIDTH :]
    return f"{folder:{FOLDER_WIDTH}} {plan.session_id[:8]} {plan.size // 1024:7} KB  {where}{seen}"


def cmd_import(app: App, args: argparse.Namespace) -> int:
    """Plan, and with --send queue, past sessions exactly as the capture hook would."""
    config = app.config()
    projects_dir = Path(args.projects).expanduser() if args.projects else None
    projects_dir = projects_dir or importer.default_projects_dir()
    found = importer.transcripts(projects_dir, args.filter, args.limit)
    if not found:
        app.out(f"No sessions found in {projects_dir} (filter '{args.filter}').")
        return 1
    plans = [importer.plan_session(t, config, app.paths, detect_git_remote) for t in found]
    for plan in plans:
        app.out(_plan_line(plan))
    vaults = Counter(plan.target.vault for plan in plans if plan.target and not plan.skip)
    skipped = sum(1 for plan in plans if plan.skip)
    summary = ", ".join(f"{vault} {count}" for vault, count in sorted(vaults.items())) or "none"
    app.out(f"\n{len(plans)} session(s) in {projects_dir}: {summary}; skipped {skipped}.")
    if not args.send:
        app.out("Dry run: nothing queued. Check the vaults above, then add --send.")
        return 0
    if hooks.hooks_disabled():
        app.out(f"{HOOKS_ENV} is off in this shell: nothing can be captured.")
        return 1
    deps = hooks.HookDeps(config, app.paths, app.tokens, app.client_factory, lambda: None)
    queued = sum(importer.import_session(plan, deps) for plan in plans)
    app.out(f"Queued {queued} chunk(s) for distilling.")
    if args.no_flush:
        app.out("Run `fallinbrain flush` to distill and send them.")
        return 0
    _work_queue(app, quiet=False)
    return 0


def _describe(memory: dict[str, Any]) -> str:
    lines = [f"[{memory['kind']}] {memory['title']}", memory["body"]]
    if memory.get("tags"):
        lines.append("Tags: " + ", ".join(memory["tags"]))
    if memory.get("project"):
        lines.append(f"Project: {memory['project']}")
    if memory.get("supersedes"):
        lines.append(f"Replaces: {memory['supersedes']}")
    return "\n".join(lines)


def cmd_review(app: App, args: argparse.Namespace) -> int:
    """Walk the memories waiting for review: accept, forget or skip each one."""
    config = app.config()
    server = config.require_server()
    token = app.tokens.get(server, args.vault)
    if token is None:
        app.out(f"No token for vault '{args.vault}'. Run `fallinbrain login` first.")
        return 1
    with app.client_factory(server, token) as client:
        pending = client.pending(args.vault)
        app.out(f"{len(pending)} memories waiting for review in '{args.vault}'.")
        for memory in pending:
            app.out("\n" + _describe(memory))
            if args.list:
                continue
            answer = app.ask("[a]ccept, [f]orget, [s]kip, [q]uit? ").strip().lower()[:1]
            if answer == "q":
                break
            if answer == "a":
                client.accept(args.vault, memory["id"])
                app.out("Accepted.")
            elif answer == "f":
                client.forget(args.vault, memory["id"])
                app.out("Forgotten.")
    return 0


def cmd_hook(app: App, args: argparse.Namespace) -> int:
    """Run one hook. Always exits 0: a broken hook must never block the assistant."""
    try:
        payload: Any = json.loads(sys.stdin.read() or "{}")
        config = app.config()
        deps = hooks.HookDeps(
            config,
            app.paths,
            app.tokens,
            app.client_factory,
            update_notice=lambda: _update_notice(app, config.server),
        )
        if args.action == "session-start":
            output = hooks.session_start(payload, deps)
            if output:
                app.out(json.dumps(output))
        else:
            hooks.capture(payload, deps)
    except Exception:  # logged, never raised into the assistant
        log.exception("hook %s failed", args.action)
    return 0


def _update_notice(app: App, server: str | None) -> str | None:
    if not server:
        return None
    record = app.installed()
    if record is None:
        return None
    return updates.notice(record, updates.latest_version(app.paths, server, app.server_version))


def cmd_install_hooks(app: App, args: argparse.Namespace) -> int:
    path = Path(args.settings) if args.settings else install.default_settings_path()
    install.install(path)
    app.out(f"Hooks installed in {path}")
    return 0


def cmd_uninstall_hooks(app: App, args: argparse.Namespace) -> int:
    path = Path(args.settings) if args.settings else install.default_settings_path()
    removed = install.uninstall(path)
    app.out(f"Hooks removed from {path}" if removed else f"No fallinbrain hooks in {path}")
    return 0


def _add_project_and_import(
    sub: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    project = sub.add_parser("project", help="list or create a vault's projects")
    project_sub = project.add_subparsers(dest="project_command", required=True)
    add = project_sub.add_parser("add", help="create the project for the repository here")
    add.add_argument("--cwd", default=".")
    add.add_argument("--vault", help="default: the vault this folder routes to")
    add.add_argument("--key", help="default: the repository name")
    add.add_argument("--name", help="default: the repository name")
    add.set_defaults(handler=cmd_project_add)
    listing = project_sub.add_parser("list", help="list the projects of a vault")
    listing.add_argument("--cwd", default=".")
    listing.add_argument("--vault", help="default: the vault this folder routes to")
    listing.set_defaults(handler=cmd_project_list)

    imports = sub.add_parser(
        "import", help="capture past Claude Code sessions (dry run unless --send)"
    )
    imports.add_argument("--projects", help="transcripts folder (default ~/.claude/projects)")
    imports.add_argument("--filter", default="*", help="glob over the session folder names")
    imports.add_argument("--limit", type=int, default=0, help="only the N most recent sessions")
    imports.add_argument("--send", action="store_true", help="queue them (default: dry run)")
    imports.add_argument("--no-flush", action="store_true", help="queue only; flush later")
    imports.set_defaults(handler=cmd_import)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fallinbrain", description=__doc__)
    parser.add_argument(
        "--version", action="version", version=f"fallinbrain {updates.describe_installed()}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="store a vault token in the OS keychain")
    login.add_argument("--server", help="server URL (needed the first time)")
    login.add_argument("--vault", required=True)
    login.add_argument("--default", action="store_true", help="make it the default vault")
    login.add_argument("--token-stdin", action="store_true", help="read the token from stdin")
    login.set_defaults(handler=cmd_login)

    logout = sub.add_parser("logout", help="remove a vault token")
    logout.add_argument("--vault", required=True)
    logout.set_defaults(handler=cmd_logout)

    for name, handler, text in (
        ("status", cmd_status, "show configuration, routing and queue"),
        ("context", cmd_context, "print the briefing a session here would get"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("--cwd", default=".")
        command.set_defaults(handler=handler)

    review = sub.add_parser("review", help="accept or forget memories waiting for review")
    review.add_argument("--vault", required=True)
    review.add_argument("--list", action="store_true", help="only list them")
    review.set_defaults(handler=cmd_review)

    flush = sub.add_parser("flush", help="distill and send queued captures now")
    flush.add_argument("--quiet", action="store_true")
    flush.set_defaults(handler=cmd_flush)

    _add_project_and_import(sub)

    upgrade = sub.add_parser("upgrade", help="install the release the server runs")
    upgrade.add_argument("--check", action="store_true", help="only say whether one is out")
    upgrade.add_argument("--version", help="install this release instead (X.Y.Z)")
    upgrade.set_defaults(handler=cmd_upgrade)

    hook = sub.add_parser("hook", help="run a Claude Code hook (reads its JSON on stdin)")
    hook.add_argument("action", choices=["session-start", "capture"])
    hook.set_defaults(handler=cmd_hook)

    for name, handler, text in (
        ("install-hooks", cmd_install_hooks, "add the hooks to Claude Code settings"),
        ("uninstall-hooks", cmd_uninstall_hooks, "remove the hooks"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("--settings", help="settings file (default ~/.claude/settings.json)")
        command.set_defaults(handler=handler)
    return parser


def main(argv: Sequence[str] | None = None, app: App | None = None) -> int:
    args = build_parser().parse_args(argv)
    app = app or App(default_paths(), KeyringTokenStore())
    _configure_logging(app.paths)
    handler: Callable[[App, argparse.Namespace], int] = args.handler
    try:
        return handler(app, args)
    except (ConfigError, DistillError, RejectedError, ServerUnavailableError) as error:
        app.out(f"error: {error}")
        return 2
